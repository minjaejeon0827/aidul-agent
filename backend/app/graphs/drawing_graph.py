"""'무슨 그림일까?' 대화 LangGraph — 한 번의 AI 차례(추측 · 정답 연결 · 마무리 반응)를 안전하게 만듭니다.

    START ─ guard_input ──(blocked)──▶ input_blocked ─▶ END        [검증 노드] 아이 말: 입력 검증 → 인젝션(Kanana·
             │  └──────(safety)──▶ input_safety ──▶ END                       LLM Guard 어댑터) → PII 가림(Presidio) → 위기
             ▼ (intent 로 갈래 — check 는 검사만 하고 끝)
       ┌─ generate_guess ─▶ validate_guess ──(위반: 고쳐서 1번 더 → 그래도 위반: 규칙 엔진)─▶ END
       ├─ connect_answer ─▶ validate_connection ──(위반: 템플릿)───────────────────────────▶ END
       └─ reflect_answer ─▶ validate_reflection ──(위반: 템플릿)───────────────────────────▶ END

- 진행 규칙(최대 3번, 힌트 요청, 마무리 질문)은 ``services/drawing_state.py`` 상태 패턴이 정하고,
  이 그래프는 '이번 AI 차례의 말을 안전하고 아이 눈높이에 맞게 만드는 일'만 합니다(단일 책임).
- 출력 검증 노드는 ``guards/child_style.py``(짧게·반말·쉬운 낱말·평가/해석 금지·개인정보 없음)와
  추측 전용 검사(그림 단서 언급, 같은 대상 반복 금지)를 씁니다. LLM 이 실패하거나 바쁘면 규칙 엔진이 대신 말합니다.
"""

from __future__ import annotations

import logging
import re
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.graphs.common import EventBus, logged_node
from app.guards.base import GuardChain
from app.guards.child_style import check_child_style
from app.guards.output_guard import validate_guess
from app.llm.base import ConnectContext, GuessContext, LLMProvider, ReflectContext
from app.llm.offline_provider import OfflineProvider
from app.rag.tokenizer import KoreanTokenizer
from app.services.drawing_phrases import (
    BLOCKED_REPLY,
    SAFETY_REPLY,
    connect_message,
    reflect_reply,
    to_noun_phrase,
)

logger = logging.getLogger(__name__)

SAFE_FALLBACK_GUESSES = (
    "어떤 이야기를 그린 걸까? 힌트를 하나 더 줄래?",
    "색이 참 다양하네! 누가 나오는 그림인지 알려 줄래?",
    "궁금해! 어디에서 있었던 일을 그린 거야?",
)
VISUAL_WORDS = re.compile(
    r"(빨간|빨강|파란|파랑|노란|노랑|초록|연두|분홍|보라|주황|갈색|검은|까만|검정|하얀|흰|회색|하늘색|알록달록|무지개"
    r"|동그란|동그라미|네모|세모|뾰족|긴|길쭉|커다란|큰|작은|여러|많|두 |세 |네 |다섯|위에|위쪽|아래|옆|가운데|줄무늬|점)")


class DrawingTurnState(TypedDict, total=False):
    """한 차례 상태."""

    request_id: str
    session_id: str
    intent: str  # guess | connect | reflect | check(아이 말 검사만)
    round: int
    max_rounds: int
    image_png: bytes | None
    features: Any
    observations: list[str]
    previous_guesses: list[str]
    previous_subjects: list[str]
    hints: list[str]
    child_text: str | None  # 힌트 / 정답 / 마무리 대답
    clean_text: str  # 가드를 거친(개인정보 가림) 아이 말
    correct: bool
    answer: str
    question_type: str
    question: str
    answer_phrase: str
    route: str
    guess: str
    subject: str
    clues: list[str]
    ack: str
    new_observations: list[str]
    elements: list[str]
    message: str
    attempts: int
    fix_note: str
    violations: list[str]
    verdict: str
    engine: str
    trace: list[dict]


class DrawingGraphBuilder:
    """그림 놀이 대화 그래프 빌더."""

    def __init__(self, hint_chain: GuardChain, llm: LLMProvider, events: EventBus) -> None:
        """아이 말 가드 체인·LLM(동시 호출 제한 프록시일 수 있음)·이벤트 버스."""
        self.hint_chain = hint_chain
        self.llm = llm
        self.fallback = OfflineProvider()
        self.events = events

    # ── 검증 노드: 아이 말 ──────────────────────────────────────────
    async def guard_input(self, state: DrawingTurnState) -> dict:
        """[검증 노드] 아이·보호자가 쓴 힌트·정답·대답을 검사하고 개인정보를 가립니다."""
        text = (state.get("child_text") or "").strip()
        if not text:
            return {"route": state.get("intent", "guess"), "clean_text": "", "verdict": "pass"}
        try:
            result = await self.hint_chain.run(text)
        except Exception:
            logger.exception("아이 말 검사 실패 — 안전하게 차단")
            return {"route": "blocked", "verdict": "blocked"}
        for r in result.results:
            if r.verdict != "pass":
                self.events.publish("guard", {"request_id": state.get("request_id", ""), "graph": "drawing",
                                              "guard": r.guard, "verdict": r.verdict, "category": r.category})
        blocking = result.blocking
        if blocking is not None:
            return {"route": "safety" if blocking.verdict == "safety" else "blocked", "verdict": blocking.verdict}
        update: dict = {"route": state.get("intent", "guess"), "clean_text": result.text, "verdict": "pass"}
        if state.get("intent") == "guess":
            update["hints"] = [*state.get("hints", []), result.text]
        return update

    async def input_blocked(self, state: DrawingTurnState) -> dict:
        """인젝션 등으로 막힌 말 — 상태를 바꾸지 않고 다시 부탁."""
        return {"message": BLOCKED_REPLY, "guess": "", "verdict": "blocked"}

    async def input_safety(self, state: DrawingTurnState) -> dict:
        """걱정되는 말 — 놀이를 멈추고 믿을 수 있는 어른·1388 안내."""
        return {"message": SAFETY_REPLY, "guess": "", "verdict": "safety"}

    # ── 추측 ─────────────────────────────────────────────────────
    async def generate_guess(self, state: DrawingTurnState) -> dict:
        """비전 LLM(실패·혼잡·두 번 위반이면 규칙 엔진)으로 추측합니다."""
        attempts = state.get("attempts", 0)
        provider = self.llm if attempts < 2 else self.fallback
        ctx = GuessContext(image_png=state.get("image_png") or b"", round=state["round"], max_rounds=state["max_rounds"],
                           previous_guesses=state.get("previous_guesses", []), hints=state.get("hints", []),
                           features=state.get("features"), observations=state.get("observations", []),
                           previous_subjects=state.get("previous_subjects", []), fix_note=state.get("fix_note", ""))
        reason = ""
        try:
            result = await provider.guess_drawing(ctx)
            if provider is self.fallback:
                reason = "RETRY_LIMIT:" + ",".join(state.get("violations") or [])  # LLM 이 두 번 검증에 걸림
        except Exception as exc:
            logger.warning("그림 추측 실패(%s) — 규칙 엔진으로 대체", type(exc).__name__, exc_info=True)
            provider = self.fallback
            reason = "LLM_ERROR:" + type(exc).__name__
            result = await self.fallback.guess_drawing(ctx)
        finally:
            logger.info("그림 추측 차례 round=%s attempts=%s engine=%s", state.get("round"), attempts + 1, provider.name)
        if reason and getattr(self.llm, "name", "") != self.fallback.name:
            # E2E 2차 F-04: 규칙 엔진 문장이 나간 횟수와 이유(검증 위반 코드·오류 종류만 — 아이 말·그림 없음)
            self.events.publish("guard", {"request_id": state.get("request_id", ""), "graph": "drawing",
                                          "guard": "guess_fallback", "verdict": "fallback", "category": reason[:40]})
        return {"guess": result.guess, "subject": result.subject, "clues": result.clues[:4], "ack": result.ack,
                "new_observations": result.observations[:6], "attempts": attempts + 1, "engine": provider.name}

    async def validate(self, state: DrawingTurnState) -> dict:
        """[검증 노드] 평가·해석·반복·길이·개인정보 + 유아 말투 + 그림 단서 언급 + 같은 대상 반복 금지."""
        guess = state.get("guess", "")
        report = validate_guess(guess, state.get("previous_guesses", []))
        style = check_child_style(guess, max_chars=60, max_sentences=2, max_sentence_chars=45)
        violations = list(dict.fromkeys([*report.violations, *style.violations]))
        if state.get("round", 1) == 1 and not (VISUAL_WORDS.search(guess) or any(c and c in guess for c in state.get("clues", []))):
            violations.append("NO_VISUAL_CLUE")
        subject = (state.get("subject") or "").strip()
        last_hint = (state.get("hints") or [""])[-1]
        # 아이가 그 대상을 힌트에서 직접 말했으면(예: "고래는 맞아! 뭐 하고 있게?") 같은 대상을 다시 말해도 반복이 아님
        # — E2E 2차 F-04: 이 검사 때문에 맞는 대상(고래)을 두 번 거절하고 규칙 엔진 문장으로 넘어갔음
        if subject and subject in state.get("previous_subjects", []) and subject not in last_hint:
            violations.append("REPEATED_SUBJECT")
        if not violations:
            return {"route": "done", "guess": report.sanitized, "violations": []}
        self.events.publish("guard", {"request_id": state.get("request_id", ""), "graph": "drawing", "guard": "output_guess",
                                      "verdict": "blocked", "category": ",".join(violations)})
        if state.get("attempts", 0) < 3:
            return {"route": "retry", "violations": violations, "fix_note": ", ".join(violations)}
        fallback = next((g for g in SAFE_FALLBACK_GUESSES if g not in state.get("previous_guesses", [])),
                        SAFE_FALLBACK_GUESSES[0])
        return {"route": "done", "guess": fallback, "subject": "", "violations": violations}

    # ── 정답 연결 ─────────────────────────────────────────────────
    async def connect_answer(self, state: DrawingTurnState) -> dict:
        """아이가 알려 준 정답과 그림 속 단서를 이어 줍니다(비전 LLM → 실패 시 규칙 엔진)."""
        correct = bool(state.get("correct"))
        answer = (state.get("answer") if correct else state.get("clean_text")) or state.get("answer") or ""
        ctx = ConnectContext(image_png=state.get("image_png"), answer=answer, correct=correct,
                             observations=state.get("observations", []), clues=state.get("clues", []))
        try:
            result = await self.llm.connect_answer(ctx)
            engine = self.llm.name
        except Exception as exc:
            logger.warning("정답 연결 실패(%s) — 규칙 엔진으로 대체", type(exc).__name__, exc_info=True)
            result = await self.fallback.connect_answer(ctx)
            engine = self.fallback.name
        phrase = (result.answer_phrase or (answer if correct else to_noun_phrase(answer)) or answer)[:40]
        return {"answer": answer, "answer_phrase": phrase, "elements": [e[:20] for e in result.elements[:3]],
                "message": result.message, "engine": engine}

    async def validate_connection(self, state: DrawingTurnState) -> dict:
        """[검증 노드] 말투·평가/해석 금지 + 아이가 말한 정답 낱말이 들어 있는지 + 단서가 1개 이상인지."""
        message = state.get("message", "")
        style = check_child_style(message, max_chars=130, max_sentences=3, max_sentence_chars=70)
        violations = list(style.violations)
        nouns = [n for n in KoreanTokenizer.instance().nouns(state.get("answer", "")) if len(n) >= 1]
        if nouns and not any(n in message for n in nouns):
            violations.append("ANSWER_NOT_ECHOED")
        if not state.get("elements"):
            violations.append("NO_ELEMENTS")
        if not violations:
            return {"violations": []}
        self.events.publish("guard", {"request_id": state.get("request_id", ""), "graph": "drawing",
                                      "guard": "output_connect", "verdict": "blocked", "category": ",".join(violations)})
        safe_elements = [e for e in state.get("elements", []) if check_child_style(e, max_chars=20).ok]
        if not safe_elements:
            safe_elements = [o for o in [*state.get("observations", []), *state.get("clues", [])] if o][:2]
        return {"message": connect_message(state.get("answer_phrase", ""), safe_elements, correct=bool(state.get("correct"))),
                "elements": safe_elements, "violations": violations}

    # ── 마무리 반응 ───────────────────────────────────────────────
    async def reflect_answer(self, state: DrawingTurnState) -> dict:
        """마무리 질문 대답에 짧게 반응합니다(텍스트만 — 그림은 이미 지움)."""
        ctx = ReflectContext(question_type=state.get("question_type", "favorite"), question=state.get("question", ""),
                             child_text=state.get("clean_text", ""), answer_phrase=state.get("answer_phrase", ""))
        try:
            result = await self.llm.reflect_reply(ctx)
            engine = self.llm.name
        except Exception as exc:
            logger.warning("마무리 반응 실패(%s) — 규칙 엔진으로 대체", type(exc).__name__, exc_info=True)
            result = await self.fallback.reflect_reply(ctx)
            engine = self.fallback.name
        return {"message": result.message, "engine": engine}

    async def validate_reflection(self, state: DrawingTurnState) -> dict:
        """[검증 노드] 말투·평가/해석 금지·마무리 인사 중복 금지."""
        message = state.get("message", "")
        style = check_child_style(message, max_chars=80, max_sentences=2, max_sentence_chars=45)
        violations = list(style.violations)
        if "다음에 또" in message:
            violations.append("CLOSING_DUPLICATED")
        if not violations:
            return {"violations": []}
        self.events.publish("guard", {"request_id": state.get("request_id", ""), "graph": "drawing",
                                      "guard": "output_reflect", "verdict": "blocked", "category": ",".join(violations)})
        return {"message": reflect_reply(state.get("question_type", "favorite"), state.get("clean_text", "")),
                "violations": violations}

    @staticmethod
    def _route(state: DrawingTurnState) -> str:
        return state.get("route", "guess")

    def build(self):  # type: ignore[no-untyped-def]
        """그래프를 컴파일합니다(다른 그래프와 같은 방식 — 노드 래퍼 타입은 LangGraph 오버로드와 맞지 않아 검사 제외)."""
        g = StateGraph(DrawingTurnState)
        g.add_node("guard_input", logged_node("drawing.guard_input")(self.guard_input))
        g.add_node("input_blocked", logged_node("drawing.input_blocked")(self.input_blocked))
        g.add_node("input_safety", logged_node("drawing.input_safety")(self.input_safety))
        g.add_node("generate_guess", logged_node("drawing.generate_guess")(self.generate_guess))
        g.add_node("validate_guess", logged_node("drawing.validate_guess")(self.validate))
        g.add_node("connect_answer", logged_node("drawing.connect_answer")(self.connect_answer))
        g.add_node("validate_connection", logged_node("drawing.validate_connection")(self.validate_connection))
        g.add_node("reflect_answer", logged_node("drawing.reflect_answer")(self.reflect_answer))
        g.add_node("validate_reflection", logged_node("drawing.validate_reflection")(self.validate_reflection))
        g.add_edge(START, "guard_input")
        g.add_conditional_edges("guard_input", self._route, {
            "guess": "generate_guess", "connect": "connect_answer", "reflect": "reflect_answer",
            "check": END, "blocked": "input_blocked", "safety": "input_safety"})
        g.add_edge("generate_guess", "validate_guess")
        g.add_conditional_edges("validate_guess", self._route, {"retry": "generate_guess", "done": END})
        g.add_edge("connect_answer", "validate_connection")
        g.add_edge("validate_connection", END)
        g.add_edge("reflect_answer", "validate_reflection")
        g.add_edge("validate_reflection", END)
        g.add_edge("input_blocked", END)
        g.add_edge("input_safety", END)
        return g.compile()
