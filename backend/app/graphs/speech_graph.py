"""낭독 글 LangGraph — 화면 글을 소리로 읽기 전에 한 번 더 확인하는 검증 노드(2026-12-23).

흐름:

    START ─▶ prepare_speech ─▶ validate_speech ──(통과)──▶ END(ok)
                                     └────────(위반)──▶ reject_speech ─▶ END(rejected)

- prepare_speech : 인용문(저장 원문)을 읽을 글에서 뺍니다. 낭독 대상은 '이 문장을 고른 이유'뿐이라는 요구를 여기서 지킵니다.
                   이모지·물결표를 지우고 도움 전화번호를 한 글자씩 읽게 바꿉니다(voice/text.speakable).
- validate_speech: 주소(URL)·비밀값·개인정보·원문 남음·길이를 검사합니다. 위반이면 소리 없이 글만 보여 줍니다
                   (화면 글은 이미 각 기능 그래프의 validate 노드를 통과한 글 — 여기는 '소리' 전용 두 번째 문).

디자인 패턴: 빌더(Builder) — 기존 QuoteGraphBuilder·DrawingGraphBuilder 와 같은 조립 방식.
"""

from __future__ import annotations

import logging
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from app.core.logging_config import mask_pii_text
from app.graphs.common import EventBus, logged_node
from app.guards.output_guard import SECRET_RE, URL_RE
from app.voice.text import letters, speakable

logger = logging.getLogger(__name__)

QUOTE_RUN = 12  # 원문이 이만큼 이어서 남아 있으면 인용문을 읽는 것으로 봄


class SpeechState(TypedDict, total=False):
    """그래프 상태."""

    request_id: str
    feature: Literal["quote", "drawing"]
    text: str
    quote_text: str
    speech: str
    violations: list[str]
    status: Literal["ok", "rejected"]
    route: str
    trace: list[dict]


def drop_quote(text: str, quote_text: str) -> str:
    """이유 글에 저장 원문(전체 또는 한 줄)이 들어 있으면 '이 문장'으로 바꿉니다."""
    out = text or ""
    for part in [quote_text, *(quote_text or "").splitlines()]:
        part = part.strip()
        if len(letters(part)) >= 6 and part in out:
            for wrapped in (f"'{part}'", f"\"{part}\"", f"‘{part}’", f"“{part}”", f"「{part}」", part):
                out = out.replace(wrapped, "이 문장")
    return out


class SpeechGraphBuilder:
    """낭독 글 그래프 빌더."""

    def __init__(self, events: EventBus) -> None:
        self.events = events

    async def prepare_speech(self, state: SpeechState) -> dict:
        """읽을 글을 만듭니다(인용문 제외 → 읽기 좋게)."""
        return {"speech": speakable(drop_quote(state["text"], state.get("quote_text", "")))}

    async def validate_speech(self, state: SpeechState) -> dict:
        """[검증 노드] 소리로 내보내도 되는 글인지 확인합니다."""
        speech = state["speech"]
        violations: list[str] = []
        if not letters(speech):
            violations.append("EMPTY")
        raw = state["text"]  # 주소·비밀값·전화번호는 읽기 좋게 바꾸기 전 글에서 찾음(번호를 한글로 풀면 놓침)
        if URL_RE.search(raw):
            violations.append("URL")
        if SECRET_RE.search(raw):
            violations.append("SECRET")
        if mask_pii_text(raw) != raw:
            violations.append("PII")
        quote, body = letters(state.get("quote_text", "")), letters(speech)
        if len(quote) >= QUOTE_RUN and any(quote[i:i + QUOTE_RUN] in body for i in range(len(quote) - QUOTE_RUN + 1)):
            violations.append("QUOTE_IN_SPEECH")
        return {"violations": violations, "route": "reject" if violations else "done",
                "status": "rejected" if violations else "ok"}

    async def reject_speech(self, state: SpeechState) -> dict:
        """읽지 않기로 함 — 이유 코드만 감사 로그에 남깁니다(글 없음)."""
        self.events.publish("guard", {"request_id": state.get("request_id", ""), "graph": "speech", "guard": "output_speech",
                                      "verdict": "blocked", "category": ",".join(state["violations"])[:40]})
        return {"speech": ""}

    def build(self):  # type: ignore[no-untyped-def]
        """그래프를 컴파일합니다."""
        g = StateGraph(SpeechState)
        g.add_node("prepare_speech", logged_node("speech.prepare")(self.prepare_speech))
        g.add_node("validate_speech", logged_node("speech.validate")(self.validate_speech))
        g.add_node("reject_speech", logged_node("speech.reject")(self.reject_speech))
        g.add_edge(START, "prepare_speech")
        g.add_edge("prepare_speech", "validate_speech")
        g.add_conditional_edges("validate_speech", lambda s: s["route"], {"done": END, "reject": "reject_speech"})
        g.add_edge("reject_speech", END)
        return g.compile()
