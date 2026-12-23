"""'오늘의 문장' LangGraph.

흐름(조건부 엣지 포함):

    START
      └─ input_guard ──(blocked)──▶ blocked_response ─▶ END
            │ └──────(safety)───▶ safety_response ──▶ END
            ▼ (pass / masked)
      analyze_context ─▶ retrieve ─▶ filter_candidates ──(후보 없음)──▶ no_result ─▶ END
                                            ▼          └─(이번에 본 문장만 맞음)─▶ select_quote(다시 보기)
                                      select_quote ─▶ validate_output ──(위반, 재시도 1회)──▶ select_quote
                                                            │ (통과)                ├─(LLM '맞는 문장 없음')─▶ recent_fallback ─▶ select_quote
                                                            ▼                       └─(재시도 후에도 위반)─▶ no_result
                                                           END

2026-12-20(error.png — '이번에 본 문장' Q025·Q035 뒤 "꼭 맞는 문장을 찾지 못했어요"):
    맞는 문장이 이번에 본 문장뿐이면 결과 없음 대신 가장 오래전에 본 문장을 '다시 보여 줄게요'라고 솔직히 밝히고 보여 줍니다
    (QUOTE_RECENT_FALLBACK, 기본 켬). 위기 신호·주의 맥락 위반 문장은 그대로 빠집니다(안전 규칙은 다시 보기에도 같음).

2026-12-22('고른 이유'를 재미있고 힙하게 — 원문은 그대로):
    analyze_context 가 맥락 신호로 말투(발랄·차분)를 정하고(llm/tone.py), select_quote 는 그 말투로 이유를 쓰며,
    validate_output 이 말투 기준(비속어·웃음 표시·이모지 수·차분의 유행어·원문 비틀기)을 한 번 더 검사합니다.
    위반이면 다시 고르고(1회), 그래도 위반이면 말투 정책의 대체 문장을 씁니다. 표시 문장(원문)은 언제나 저장소 값입니다.
    LLM 호출이 실패해 규칙 엔진으로 넘어가면 guard 이벤트(llm_fallback)를 남겨 원인을 숫자로 볼 수 있게 했습니다(E2E 2차 F-04·F-08 진단).

2026-12-23('발랄'인데도 밋밋함 → 또래 친구 반말·텐션 높은 응원): analyze_context 가 말투와 함께 연출(기 살리기·고민 순삭·내 편·찰떡 픽)도
    정하고, validate_output 이 존댓말·훈계 투·결과 장담까지 검사합니다(llm/tone.py).

검증 노드(필수 요구사항):
    - input_guard      : 웹 입력 정제(nh3) → 프롬프트 인젝션(Kanana/LLM Guard/규칙) → PII(Presidio) → 유해성·위기
    - filter_candidates: 서비스 가능 여부·최근 표시 ID·주의 맥락(caution) 위반 후보 제거
    - validate_output  : 선택 ID 화이트리스트 검증(원문은 저장소에서만), 선정 이유 정책 검증(Guardrails 방식),
                         선정 이유 말투 검증(llm/tone.check_reason_tone)
"""

from __future__ import annotations

import logging
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from app.graphs.common import EventBus, logged_node
from app.guards.base import GuardChain
from app.guards.output_guard import validate_reason, validate_selection
from app.llm.base import LLMProvider, SelectionContext
from app.llm.offline_provider import OfflineProvider
from app.llm.tone import check_reason_tone, choose_angle, choose_tone, hook_of, policy_of
from app.rag.context import CRISIS_RESOURCES, analyze_context
from app.rag.topic_classifier import TopicClassifier
from app.rag.retriever import HybridRetriever
from app.schemas.quotes import MESSAGE_LABELS, Quote

logger = logging.getLogger(__name__)


class QuoteState(TypedDict, total=False):
    """그래프 상태."""

    request_id: str
    raw_summary: str
    summary: str
    recent_ids: list[str]
    topic_tags: list[str] | None
    guard_log: list[dict]
    status: Literal["ok", "no_result", "blocked"]
    route: str
    block_code: str | None
    safety: bool
    signals: dict
    retrieved: list[dict]
    candidates: list[dict]
    filtered_ids: list[str]
    selection: dict
    attempts: int
    quote_id: str | None
    reason: str | None
    matched_topics: list[str]
    matched_messages: list[str]
    engine: str
    trace: list[dict]
    recent_candidates: list[dict]
    fallback: str | None
    tone: str  # '고른 이유' 말투 playful | calm(2026-12-22)
    angle: str  # 말투 안의 연출 pump | clear | ally | pick | comfort(2026-12-23)


class QuoteGraphBuilder:
    """'오늘의 문장' 그래프 빌더(빌더 패턴 + 의존성 주입)."""

    def __init__(self, guard_chain: GuardChain, retriever: HybridRetriever, quotes: dict[str, Quote],
                 llm: LLMProvider, events: EventBus, retrieval_k: int = 20, candidate_k: int = 8,
                 topic_classifier: "TopicClassifier | None" = None, recent_fallback: bool = False,
                 tone_setting: str = "auto") -> None:
        self.recent_fallback = recent_fallback  # 이번에 본 문장만 맞을 때 다시 보여 줄지(2026-12-20)
        self.tone_setting = tone_setting  # QUOTE_REASON_TONE: auto(맥락에 따라 발랄·차분) | calm(늘 차분)
        self.guard_chain = guard_chain
        self.topic_classifier = topic_classifier
        self.retriever = retriever
        self.quotes = quotes
        self.llm = llm
        self.fallback_llm = OfflineProvider()
        self.events = events
        self.retrieval_k = retrieval_k
        self.candidate_k = candidate_k
        self.servable_ids = {qid for qid, q in quotes.items() if q.servable}

    # ── 노드 ────────────────────────────────────────────────────
    async def input_guard(self, state: QuoteState) -> dict:
        """[검증 노드] 입력 가드 체인을 실행합니다."""
        result = await self.guard_chain.run(state["raw_summary"])
        log = [{"guard": r.guard, "verdict": r.verdict, "category": r.category, "ms": r.elapsed_ms}
               for r in result.results]
        for item in log:
            if item["verdict"] != "pass":
                self.events.publish("guard", {"request_id": state["request_id"], "graph": "quote", **item})
        blocking = result.blocking
        if blocking is not None and blocking.verdict == "safety":
            return {"summary": result.text, "guard_log": log, "route": "safety", "safety": True,
                    "block_code": blocking.category}
        if blocking is not None:
            return {"summary": result.text, "guard_log": log, "route": "blocked", "block_code": blocking.category}
        return {"summary": result.text, "guard_log": log, "route": "continue"}

    async def analyze(self, state: QuoteState) -> dict:
        """대화 맥락 신호(주제·원하는 반응·주의 맥락)를 추출합니다(진단 아님)."""
        signals = analyze_context(state["summary"], state.get("topic_tags"))
        if self.topic_classifier and not signals.topic_hints and not signals.out_of_scope and not signals.crisis:
            # 보조 신호: 규칙이 주제를 못 찾았을 때만 int8 분류기의 확신 높은 주제를 더합니다.
            predicted = self.topic_classifier.predict(state["summary"])
            signals.topic_hints = [t for t, _ in predicted]
            if predicted:
                logger.info("주제 분류기 보조 신호 %s", predicted)
        if signals.crisis:
            return {"route": "safety", "safety": True, "block_code": "CRISIS:" + ",".join(signals.crisis),
                    "signals": signals.__dict__}
        tone = choose_tone(signals.topic_hints, signals.modes, signals.caution_flags, signals.crisis, self.tone_setting,
                           text=state["summary"])
        angle = choose_angle(tone, signals.topic_hints, signals.modes, signals.caution_flags)
        return {"signals": {**signals.__dict__, "preferred_messages": signals.preferred_messages,
                            "discouraged_messages": signals.discouraged_messages,
                            "excluded_cautions": sorted(signals.excluded_cautions)}, "route": "continue", "tone": tone,
                "angle": angle}

    async def retrieve(self, state: QuoteState) -> dict:
        """FAISS+BM25 하이브리드 검색."""
        from app.rag.context import ContextSignals

        sig = state["signals"]
        signals = ContextSignals(topic_hints=sig["topic_hints"], modes=sig["modes"],
                                 caution_flags=sig["caution_flags"], crisis=sig["crisis"],
                                 out_of_scope=sig["out_of_scope"])
        hits = self.retriever.retrieve(state["summary"], signals, k=self.retrieval_k)
        return {"retrieved": [h.__dict__ for h in hits]}

    @staticmethod
    def _candidate(quote: Quote, hit: dict) -> dict:
        """LLM 에 보여 줄 후보 1건(원문은 저장소 값 그대로)."""
        return {
            "quote_id": quote.quote_id,
            "text": quote.text,
            "meaning": quote.meaning,
            "messages": [MESSAGE_LABELS[m] for m in quote.message_tags],
            "situations": quote.suitable_situations,
            "caution_note": quote.caution_note,
            "retrieval_score": round(hit["score"], 5),
            "dense": round(hit["dense"], 4),
            "topic_codes": quote.topic_tags,
            "message_codes": quote.message_tags,
            "difficulty": quote.difficulty,
        }

    async def filter_candidates(self, state: QuoteState) -> dict:
        """[검증 노드] 서비스 불가·최근 표시·주의 맥락 위반 후보를 제거합니다.

        최근 표시 문장 중 안전 규칙을 통과한 것은 따로 모아 둡니다(``recent_candidates`` — 가장 오래전에 본 것부터 3개).
        맞는 문장이 그것뿐일 때만 다시 보여 줍니다(QUOTE_RECENT_FALLBACK).
        """
        recent_order = list(state.get("recent_ids") or [])  # 화면은 최근 본 것이 앞(최신 → 오래된 순)
        recent = set(recent_order)
        excluded = set(state["signals"]["excluded_cautions"])
        candidates: list[dict] = []
        again: list[dict] = []
        filtered_ids: list[str] = []
        for hit in state["retrieved"]:
            quote = self.quotes.get(hit["quote_id"])
            if quote is None or not quote.servable:
                continue
            if excluded & set(quote.caution_tags):
                continue
            if quote.quote_id in recent:
                again.append(self._candidate(quote, hit))
                continue
            filtered_ids.append(quote.quote_id)
            if len(candidates) >= self.candidate_k:
                continue
            candidates.append(self._candidate(quote, hit))
        rank = {qid: n for n, qid in enumerate(recent_order)}
        again = sorted(again, key=lambda c: -rank.get(c["quote_id"], 0))[:3]  # 가장 오래전에 본 것부터
        if not candidates and again and self.recent_fallback:
            logger.info("맞는 후보가 이번에 본 문장뿐 — 다시 보기 후보 %s", [c["quote_id"] for c in again])
            return {"candidates": again, "filtered_ids": [c["quote_id"] for c in again], "recent_candidates": [],
                    "fallback": "recent", "route": "select"}
        return {"candidates": candidates, "filtered_ids": filtered_ids, "recent_candidates": again,
                "fallback": None, "route": "select" if candidates else "no_result"}

    async def recent_fallback_node(self, state: QuoteState) -> dict:
        """LLM 이 '새 후보 중 맞는 문장 없음'이라 했을 때 이번에 본 문장 중에서 다시 고르게 합니다(한 번만)."""
        again = state.get("recent_candidates") or []
        logger.info("새 후보에 맞는 문장 없음 — 이번에 본 문장 %s 중에서 다시 골라요", [c["quote_id"] for c in again])
        return {"candidates": again, "filtered_ids": [c["quote_id"] for c in again], "recent_candidates": [],
                "fallback": "recent", "attempts": 0}

    async def select(self, state: QuoteState) -> dict:
        """LLM(gpt-6-luna) 또는 규칙 엔진으로 후보 중 하나를 고릅니다. 재시도 시 결정적 엔진 사용."""
        attempts = state.get("attempts", 0)
        provider = self.llm if attempts == 0 else self.fallback_llm
        sig = state["signals"]
        ctx = SelectionContext(
            summary=state["summary"], topics=sig["topic_hints"], modes=sig["modes"], cautions=sig["caution_flags"],
            preferred_messages=sig["preferred_messages"], discouraged_messages=sig["discouraged_messages"],
            candidates=state["candidates"], out_of_scope=sig["out_of_scope"], tone=state.get("tone", "calm"),
            angle=state.get("angle", "comfort"),
        )
        try:
            selection = await provider.select_quote(ctx)
            payload: dict[str, Any] = selection.model_dump()
        except Exception as exc:
            logger.warning("문구 선택 실패 — 규칙 엔진으로 대체 attempts=%s", attempts)
            # 대체가 몇 번·왜 일어나는지 숫자로 보이게(오류 종류만 — 메시지·입력 없음)
            self.events.publish("guard", {"request_id": state["request_id"], "graph": "quote", "guard": "llm_fallback",
                                          "verdict": "fallback", "category": type(exc).__name__[:40]})
            payload = (await self.fallback_llm.select_quote(ctx)).model_dump()
            provider = self.fallback_llm
        return {"selection": payload, "attempts": attempts + 1, "engine": provider.name}

    async def validate_output(self, state: QuoteState) -> dict:
        """[검증 노드] 선택 ID·선정 이유를 검증합니다. AI 는 ID 만 고르고 문장은 저장소 원문을 씁니다."""
        selection = state["selection"]
        candidate_ids = [c["quote_id"] for c in state["candidates"]]
        sel_report = validate_selection(selection.get("selected_quote_id"), candidate_ids, self.servable_ids)
        if not sel_report.ok:
            self.events.publish("guard", {"request_id": state["request_id"], "graph": "quote", "guard": "output_selection",
                                          "verdict": "blocked", "category": ",".join(sel_report.violations)})
            return {"route": "retry" if state.get("attempts", 0) < 2 else "no_result"}
        quote_id = selection.get("selected_quote_id")
        if quote_id is None:
            if self.recent_fallback and state.get("recent_candidates") and not state.get("fallback"):
                return {"route": "fallback"}
            return {"route": "no_result"}
        quote = self.quotes[quote_id]
        tone = policy_of(state.get("tone"))
        reason_report = validate_reason(selection.get("reason", ""), quote.text)
        tone_report = check_reason_tone(reason_report.sanitized, tone.name, quote.text) if reason_report.ok else None
        if not reason_report.ok or (tone_report is not None and not tone_report.ok):
            guard, violations = (("output_reason", reason_report.violations) if not reason_report.ok
                                 else ("output_tone", tone_report.violations if tone_report else []))
            self.events.publish("guard", {"request_id": state["request_id"], "graph": "quote", "guard": guard,
                                          "verdict": "blocked", "category": ",".join(violations)})
            if state.get("attempts", 0) < 2:
                return {"route": "retry"}
            # 다시 골라도 위반 → 말투 정책의 대체 문장(원문 인용 없이 라벨·뜻풀이만)
            reason = tone.reason_for(quote.quote_id, quote.meaning, angle=state.get("angle", "comfort"),
                                     hook=hook_of(state["summary"], state["signals"]["topic_hints"]))
        else:
            reason = tone_report.sanitized if tone_report is not None else reason_report.sanitized
        if state.get("fallback") == "recent":
            reason = f"아까 본 문장인데, 지금 얘기에도 잘 맞아서 다시 가져왔어. {reason}"
        cand = next(c for c in state["candidates"] if c["quote_id"] == quote_id)
        sig = state["signals"]
        return {
            "route": "done", "status": "ok", "quote_id": quote_id, "reason": reason,
            "matched_topics": [t for t in cand["topic_codes"] if t in sig["topic_hints"]],
            "matched_messages": [m for m in cand["message_codes"] if m in sig["preferred_messages"]]
            or selection.get("used_message_tags", [])[:2],
        }

    async def blocked_response(self, state: QuoteState) -> dict:
        """차단 응답."""
        return {"status": "blocked", "quote_id": None,
                "reason": "요청을 처리할 수 없어요. 고민이나 대화 내용을 그대로 적어 주세요."}

    async def safety_response(self, state: QuoteState) -> dict:
        """위기 신호: 인용문 추천 대신 도움 연결(결과 없음 + 안내)."""
        self.events.publish("guard", {"request_id": state["request_id"], "graph": "quote", "guard": "crisis",
                                      "verdict": "safety", "category": state.get("block_code")})
        return {"status": "no_result", "quote_id": None, "safety": True,
                "reason": "지금은 글귀보다 믿을 수 있는 사람과 이야기하는 게 더 중요해요."}

    async def no_result(self, state: QuoteState) -> dict:
        """적합한 후보 없음."""
        return {"status": "no_result", "quote_id": None,
                "reason": "지금 이야기에 꼭 맞는 문장을 찾지 못했어요. 조금 더 이야기해 줄래요?"}

    # ── 라우터 ──────────────────────────────────────────────────
    @staticmethod
    def _route(state: QuoteState) -> str:
        return state.get("route", "continue")

    def build(self):  # type: ignore[no-untyped-def]
        """그래프를 컴파일합니다."""
        g = StateGraph(QuoteState)
        g.add_node("input_guard", logged_node("quote.input_guard")(self.input_guard))
        g.add_node("analyze_context", logged_node("quote.analyze_context")(self.analyze))
        g.add_node("retrieve", logged_node("quote.retrieve")(self.retrieve))
        g.add_node("filter_candidates", logged_node("quote.filter_candidates")(self.filter_candidates))
        g.add_node("select_quote", logged_node("quote.select_quote")(self.select))
        g.add_node("validate_output", logged_node("quote.validate_output")(self.validate_output))
        g.add_node("blocked_response", logged_node("quote.blocked")(self.blocked_response))
        g.add_node("safety_response", logged_node("quote.safety")(self.safety_response))
        g.add_node("no_result", logged_node("quote.no_result")(self.no_result))
        g.add_node("recent_fallback", logged_node("quote.recent_fallback")(self.recent_fallback_node))

        g.add_edge(START, "input_guard")
        g.add_conditional_edges("input_guard", self._route,
                                {"blocked": "blocked_response", "safety": "safety_response", "continue": "analyze_context"})
        g.add_conditional_edges("analyze_context", self._route, {"safety": "safety_response", "continue": "retrieve"})
        g.add_edge("retrieve", "filter_candidates")
        g.add_conditional_edges("filter_candidates", self._route, {"select": "select_quote", "no_result": "no_result"})
        g.add_edge("select_quote", "validate_output")
        g.add_conditional_edges("validate_output", self._route,
                                {"retry": "select_quote", "no_result": "no_result", "done": END,
                                 "fallback": "recent_fallback"})
        g.add_edge("recent_fallback", "select_quote")
        for terminal in ("blocked_response", "safety_response", "no_result"):
            g.add_edge(terminal, END)
        return g.compile()


SAFETY_RESOURCES = CRISIS_RESOURCES
