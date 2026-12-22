"""'이 문장을 고른 이유' 말투(발랄·차분) — 2026-12-22.

확인하는 것:
    - 말투는 코드가 맥락 신호로 정한다(빨간 박스 '못생겼다고 놀렸어' = 차분, '시작이 망설여짐' = 발랄).
    - 어느 말투든 화면 문장(원문)은 저장 원문 그대로다(제안서 §1 — 원문을 고쳐 쓰지 않음).
    - 출력 가드가 말투 기준(비속어·웃음 표시·이모지 수·차분의 유행어·원문 비틀기)을 지키게 한다.
    - LLM 이 기준을 어기면 다시 고르고, 그래도 어기면 말투 정책의 대체 문장을 쓴다.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.graphs.common import EventBus
from app.graphs.quote_graph import QuoteGraphBuilder
from app.llm.base import SELECT_SYSTEM, LLMProvider, SelectionContext, select_prompt
from app.llm.tone import CALM, PLAYFUL, check_reason_tone, choose_tone, rewrites_quote
from app.rag.context import analyze_context
from app.schemas.quotes import LLMSelection

ROOT = Path(__file__).resolve().parents[1]
STORED = {q["quote_id"]: q["text"] for q in json.loads((ROOT / "data/quotes/quotes.json").read_text(encoding="utf-8"))}
RED_BOX = "친구가 나보고 못생겼다고 놀렸어."
START = "수행평가가 세 개나 겹쳐서 어디서부터 해야 할지 몰라 며칠째 미루고 있다고 함. 작게라도 시작할 방법을 원함."


def _tone(text: str, setting: str = "auto") -> str:
    s = analyze_context(text)
    return choose_tone(s.topic_hints, s.modes, s.caution_flags, s.crisis, setting)


# ── 말투 결정(코드) ─────────────────────────────────────────────
def test_heavy_contexts_get_the_calm_tone():
    assert _tone(RED_BOX) == "calm"  # 놀림(BULLYING)·외모(SELF) — 웃기게 말하면 '상처의 축소'
    assert _tone("요즘 공부가 너무 힘든데 조언은 듣고 싶지 않고 그냥 위로받고 싶다고 함.") == "calm"
    assert _tone("키우던 강아지가 무지개다리를 건너서 너무 슬프다고 함.") == "calm"
    assert _tone("기말고사를 정말 열심히 준비했는데 성적이 기대만큼 안 나와서 실망했다고 함.") == "calm"


def test_light_contexts_get_the_playful_tone_and_the_switch_turns_it_off():
    assert _tone(START) == "playful"
    assert _tone(START, setting="calm") == "calm"  # QUOTE_REASON_TONE=calm — 다시 빌드하지 않고 끄기
    assert choose_tone(["STUDY"], [], [], crisis=["SELF_HARM"]) == "calm"


# ── 출력 검사 ──────────────────────────────────────────────────
def test_calm_reason_rejects_emoji_slang_and_laughing():
    assert check_reason_tone("외모로 놀림을 받으면 속상할 수 있어요. 이 문장이 위로가 되면 좋겠어요.", "calm").ok
    assert "EMOJI" in check_reason_tone("속상했겠어요 🙂 이 문장이 힘이 되길.", "calm").violations
    assert "SLANG" in check_reason_tone("오늘부터 갓생 시작이에요.", "calm").violations
    assert "LAUGH" in check_reason_tone("놀린 친구가 웃기네요 ㅋㅋ", "calm").violations
    soft = check_reason_tone("정말 속상했겠어요! 이 문장이 위로가 되길 바라요.", "calm")
    assert soft.ok and "!" not in soft.sanitized  # 느낌표는 고쳐서 통과(soft)


def test_playful_reason_allows_one_emoji_but_not_profanity_or_two_emojis():
    assert check_reason_tone("시작 버튼이 무거운 날엔 한 칸만 가 봐요 🙂", "playful").ok
    assert "EMOJI" in check_reason_tone("레벨업 가즈아 🔥🔥", "playful").violations
    assert "PROFANITY" in check_reason_tone("존나 힘들죠? 그래도 한 걸음!", "playful").violations


def test_rewriting_the_original_quote_inside_the_reason_is_caught():
    quote = "마음으로 보아야 잘 보여. 가장 중요한 것은 눈에 보이지 않아."
    assert rewrites_quote("가장 중요한 것은 눈에 보이지 않는 법이죠, 외모 말고요.", quote)
    assert not rewrites_quote("겉모습보다 마음이 중요하다는 뜻이에요.", quote)
    assert not rewrites_quote(f"원문 그대로: {quote}", quote)  # 그대로 옮긴 건 비틀기가 아님(따옴표 인용은 다른 가드)


def test_policy_templates_pass_their_own_checks_and_use_the_right_particle():
    for key in ("Q001", "Q060", "Q038", "Q999"):
        text = PLAYFUL.reason_for(key, "학업", "작은 시작", "큰일도 한 걸음부터라는 말.")
        assert check_reason_tone(text, "playful").ok and "'작은 시작'예요" not in text
        assert check_reason_tone(CALM.reason_for(key, "학업", "위로", "뜻풀이."), "calm").ok
    assert CALM.reason_for("Q1", "학업", "노력 인정", "뜻.") == "학업 고민에 '노력 인정'의 마음을 전하는 문장이에요. 뜻."


def test_prompt_carries_the_tone_and_forbids_rewriting_the_quote():
    assert "tone" in select_prompt.input_variables
    assert "발랄" in SELECT_SYSTEM and "차분" in SELECT_SYSTEM and "원문을 바꾸거나 패러디하지 마" in SELECT_SYSTEM


# ── API: 원문은 그대로, 이유만 말투가 다름 ───────────────────────────
def test_red_box_input_is_calm_and_keeps_the_stored_original(client, api_headers):
    body = client.post("/api/v1/quotes/recommend", json={"summary": RED_BOX, "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == "ok" and body["reason_tone"] == "calm"
    assert body["quote"]["text"] == STORED[body["quote"]["quote_id"]]
    assert check_reason_tone(body["reason"], "calm").ok


def test_light_input_is_playful_and_keeps_the_stored_original(client, api_headers):
    body = client.post("/api/v1/quotes/recommend", json={"summary": START, "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == "ok" and body["reason_tone"] == "playful"
    assert body["quote"]["text"] == STORED[body["quote"]["quote_id"]]
    assert check_reason_tone(body["reason"], "playful").ok


# ── 그래프: 기준을 어긴 이유는 다시 고르고, 그래도 어기면 대체 문장 ─────────────
class SlangLLM(LLMProvider):
    """후보 첫 번째를 고르지만 이유에 유행어·웃음·이모지를 섞는 가짜 LLM."""

    name = "slang-llm"

    def __init__(self) -> None:
        self.tones: list[str] = []

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:
        self.tones.append(ctx.tone)
        return LLMSelection(selected_quote_id=ctx.candidates[0]["quote_id"], reason="ㅋㅋ 갓생 가보자고 🔥🔥")

    async def guess_drawing(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def connect_answer(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def reflect_reply(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError


def test_reason_breaking_the_tone_rules_is_retried_then_replaced(client):
    service = client.app.state.container.quotes
    snap = service._snap
    events = EventBus()
    seen: list[dict] = []
    events.subscribe("guard", seen.append)
    llm = SlangLLM()
    graph = QuoteGraphBuilder(service._guards.quote_input_chain(), snap.retriever, snap.quotes, llm, events,
                              tone_setting="auto").build()
    state = asyncio.run(graph.ainvoke({"request_id": "t", "raw_summary": RED_BOX, "recent_ids": [],
                                       "topic_tags": None, "attempts": 0, "trace": []}))
    assert llm.tones == ["calm"]  # LLM 에 차분 말투가 전달됨
    assert state["status"] == "ok" and state["engine"] == "offline-rules"  # 위반 → 결정적 규칙 엔진으로 다시
    assert check_reason_tone(state["reason"], "calm").ok and "ㅋ" not in state["reason"]
    assert any(e["guard"] == "output_tone" and "LAUGH" in e["category"] for e in seen)
