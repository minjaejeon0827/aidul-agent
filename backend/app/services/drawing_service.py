"""'무슨 그림일까?' 서비스 — 퍼사드(Facade) + 중재자(Mediator).

상태 기계(규칙)·대화 그래프(말 만들기)·세션 저장소(그림 TTL 보관)·대화 기록기(통계)를 이 클래스가 이어 줍니다.
라우터·MCP 는 ``start`` 와 ``act``(행동 하나) 두 가지만 알면 됩니다.

한 요청의 순서(act):
    1 세션 잠금(같은 세션 동시 요청 → 409)            시큐어코딩: 경쟁조건(TOCTOU)
    2 세션 읽기 + 소유자 확인(남의 세션 → 404)        시큐어코딩: 부적절한 인가
    3 상태 기계: 지금 할 수 있는 행동인지 → 할 일(Intent)
    4 대화 그래프: 아이 말 검사(가드) → 추측 / 정답 연결 / 마무리 반응 → 출력 검증
       - 막힌 말이면 상태를 되돌림(기회 안 씀), 걱정되는 말이면 어른 안내 후 마무리
    5 정답을 이었으면 그림을 바로 지움(마무리 대화에는 그림이 필요 없음)
    6 세션 저장(끝났으면 삭제) · 진행 메타 · 대화 기록(동의한 세션만 글자)
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from PIL import Image

from app.core.config import Settings
from app.core.errors import ServiceError
from app.db.store import DataStore
from app.graphs.common import EventBus
from app.graphs.drawing_graph import DrawingGraphBuilder
from app.guards.factory import GuardFactory
from app.guards.image_guard import ImageValidationError, validate_and_clean
from app.llm.base import LLMProvider
from app.llm.bounded import BoundedProvider
from app.llm.vision_features import extract_features
from app.schemas.drawing import DialogueTurn, DrawingSessionResponse, GuessTurn
from app.services.drawing_phrases import (
    BLOCKED_REPLY,
    END_REPLY,
    FIRST_OPENER,
    HINT_ACK,
    QUESTIONS,
    RETRY_OPENER,
    SAFETY_REPLY,
    SKIP_REPLY,
    with_closing,
)
from app.services.drawing_recorder import DrawingTurnRecorder
from app.services.drawing_state import (
    GameContext,
    Intent,
    InvalidAction,
    allowed_actions,
    state_of,
)
from app.services.session_store import SessionBusy, SessionStore

logger = logging.getLogger(__name__)

BUTTON_WORDS = {"correct": "맞았어!", "wrong": "아니야", "retry": "힌트 없이 다시 맞혀 봐", "skip": "다음에 말할래",
                "end": "그만하기"}
TEXT_ACTIONS = ("hint", "reveal", "reflect")
TRANSCRIPT_MAX = 24


INTERJECTION = re.compile(r"^(아~|아!|와~|와,|와!|우와~|우와!|음~)\s*")


def _drop_repeated_interjection(opener: str, guess: str) -> str:
    """여는 말과 추측 문장이 같은 감탄사로 시작하면 추측 쪽을 뗍니다.

    E2E 2차 F-12: 힌트 반응(ack "아~ 숲에서 놀았구나!") 뒤에 추측도 "아~ …"로 시작해 "아~"가 두 번 붙었음.
    """
    head = INTERJECTION.match(guess or "")
    if head and (opener or "").startswith(head.group(1)[:1]) and INTERJECTION.match(opener or ""):
        return guess[head.end():]
    return guess


def owner_key(subject: str) -> str:
    """세션 소유자 해시(아이디 원문은 세션에도 두지 않음)."""
    return hashlib.sha256(f"drawing-owner:{subject}".encode()).hexdigest()[:16]


class DrawingService:
    """그림 놀이 퍼사드."""

    def __init__(self, settings: Settings, store: DataStore, sessions: SessionStore, llm: LLMProvider,
                 guards: GuardFactory, events: EventBus) -> None:
        """설정·저장소·세션 저장소·LLM(동시 호출 제한 프록시로 감쌈)·가드·이벤트."""
        self.settings = settings
        self.store = store
        self.sessions = sessions
        self.llm = BoundedProvider(llm, getattr(settings, "drawing_llm_concurrency", 8),
                                   getattr(settings, "drawing_llm_wait_s", 3.0))
        self.hint_chain = guards.drawing_hint_chain()
        self.graph = DrawingGraphBuilder(self.hint_chain, self.llm, events).build()
        self.recorder = DrawingTurnRecorder(store, getattr(settings, "drawing_turn_retention_days", 180))
        kinds = [q.strip() for q in str(getattr(settings, "drawing_reflection_questions", "favorite,feeling")).split(",")]
        self.question_types = [q for q in kinds if q in QUESTIONS] or ["favorite"]
        self.lock_ttl = float(settings.openai_timeout_s) * 3 + 10

    @property
    def engine_info(self) -> dict[str, str]:
        """엔진 정보."""
        return {"llm": self.llm.name, "session_store": self.sessions.backend}

    # ── 시작 ────────────────────────────────────────────────────
    async def start(self, data: bytes, request_id: str, owner: str = "", consent: bool = False) -> DrawingSessionResponse:
        """새 그림으로 놀이를 시작합니다(이전 기록과 무관 — 초기화). 파일명은 받지도 쓰지도 않습니다.

        Raises:
            ServiceError: 그림 검증 실패(400).
        """
        started = time.perf_counter()
        try:
            clean = validate_and_clean(data, self.settings.drawing_max_bytes, self.settings.drawing_max_side,
                                       self.settings.drawing_llm_side)
        except ImageValidationError as exc:
            raise ServiceError(400, "INVALID_IMAGE", str(exc)) from exc
        session_id = "drw_" + uuid.uuid4().hex[:16]
        ctx = GameContext(session_id=session_id, owner=owner_key(owner) if owner else "",
                          max_rounds=self.settings.drawing_max_guesses, consent=bool(consent),
                          question_type=self.question_types[int(session_id[-1], 16) % len(self.question_types)])
        features = extract_features(clean.image)
        out = await self._invoke(ctx, "guess", request_id, image_png=clean.jpeg_bytes, features=features)
        self._apply_guess(ctx, out, features, opener=FIRST_OPENER)
        rows = [self.recorder.build_turn(ctx, "ai", "guess", ctx.message, engine=out.get("engine"),
                                         latency_ms=_ms(started))]
        ctx.transcript.append({"speaker": "ai", "kind": "guess", "text": ctx.message})
        try:
            await self.sessions.save(ctx.session_id, ctx.to_dict(), clean.jpeg_bytes, self.settings.drawing_session_ttl_s)
        except Exception as exc:
            logger.exception("그림 세션 저장 실패")
            raise ServiceError(503, "SESSION_STORE_DOWN", "지금은 놀이를 시작할 수 없어요. 잠시 뒤에 다시 해 줘.") from exc
        await self._save_meta(ctx)
        await self.recorder.save_summary(ctx, engine=out.get("engine"), closed=False,
                                         started_at=datetime.now(timezone.utc))
        await self.recorder.save_turns(rows)
        logger.info("그림 놀이 시작 session=%s exif_rotated=%s consent=%s", ctx.session_id, clean.exif_rotated, ctx.consent)
        return self._response(ctx, started, out.get("engine"))

    # ── 행동 하나 ────────────────────────────────────────────────
    async def act(self, session_id: str, action: str, text: str | None, request_id: str,
                  owner: str = "") -> DrawingSessionResponse:
        """아이의 행동 하나를 처리합니다(correct·wrong·hint·retry·reveal·reflect·skip·end).

        Raises:
            ServiceError: 세션 없음(404)·처리 중(409)·지금 할 수 없는 행동(409)·글이 필요한 행동에 글 없음(422).
        """
        started = time.perf_counter()
        body = (text or "").strip()
        if action in TEXT_ACTIONS and not body:
            raise ServiceError(422, "TEXT_REQUIRED", "한 마디만 적어 줘.")
        async with self._locked(session_id):
            ctx, image = await self._load(session_id, owner)
            snapshot = ctx.to_dict()
            try:
                transition = state_of(ctx).handle(ctx, action)
            except InvalidAction as exc:
                raise ServiceError(409, "ACTION_NOT_ALLOWED", "지금은 그 버튼을 누를 수 없어요. 화면을 새로 고쳐 줘.") from exc

            graph_intent = {Intent.GUESS: "guess", Intent.CONNECT: "connect", Intent.REFLECT: "reflect"}.get(transition.intent)
            if graph_intent is None and body:
                graph_intent = "check"  # 쓰이지 않는 글도 위기 신호는 꼭 확인
            out: dict[str, Any] = {}
            if graph_intent:
                if graph_intent in ("guess", "connect") and image is None:
                    raise ServiceError(404, "SESSION_EXPIRED", "놀이 시간이 끝났어요. 그림을 다시 올려 줘.")
                out = await self._invoke(ctx, graph_intent, request_id, image_png=image, child_text=body or None,
                                         correct=(action == "correct"))
            verdict = out.get("verdict", "pass")
            child_display = out.get("clean_text") or BUTTON_WORDS.get(action, body)
            rows: list[dict] = []

            if verdict == "blocked":
                ctx = GameContext.from_dict(snapshot)  # 막힌 말로는 기회를 쓰지 않음
                ctx.message = BLOCKED_REPLY
                rows.append(self.recorder.build_turn(ctx, "child", action, "", verdict="blocked"))
                rows.append(self.recorder.build_turn(ctx, "ai", "blocked", ctx.message))
                ctx.transcript.append({"speaker": "ai", "kind": "blocked", "text": ctx.message})
                await self._persist(ctx, finished=False)
                await self.recorder.save_turns(rows)
                return self._response(ctx, started, None)

            rows.append(self.recorder.build_turn(ctx, "child", action, child_display if action in TEXT_ACTIONS else "",
                                                 verdict=verdict))
            ctx.transcript.append({"speaker": "child", "kind": action, "text": child_display})
            finished = transition.finished
            if verdict == "safety":
                ctx.status, ctx.outcome, ctx.question = "closed", "safety", None
                ctx.message = SAFETY_REPLY
                finished = True
                kind = "safety"
            elif transition.intent is Intent.GUESS:
                opener = (out.get("ack") or HINT_ACK) if action == "hint" else RETRY_OPENER
                self._apply_guess(ctx, out, None, opener=opener, hint_used=action == "hint")
                kind = "guess"
            elif transition.intent is Intent.CONNECT:
                ctx.answer = out.get("answer") or ctx.answer
                ctx.answer_phrase = out.get("answer_phrase") or ctx.answer
                ctx.elements = list(out.get("elements") or [])
                ctx.message = out.get("message") or ""
                ctx.question = QUESTIONS[ctx.question_type]
                await self._drop_image(ctx)
                kind = "connect"
            elif transition.intent is Intent.REFLECT:
                ctx.message = with_closing(out.get("message") or "")
                ctx.question = None
                kind = "closing"
            elif transition.intent is Intent.CLOSE:
                ctx.message = with_closing(SKIP_REPLY if action == "skip" else END_REPLY)
                ctx.question = None
                kind = "closing"
            else:
                kind = "ask_hint" if ctx.status == "awaiting_hint" else "ask_reveal"

            engine = out.get("engine")
            rows.append(self.recorder.build_turn(ctx, "ai", kind, ctx.message, engine=engine, latency_ms=_ms(started)))
            ctx.transcript.append({"speaker": "ai", "kind": kind, "text": ctx.message})
            if ctx.question and transition.intent is Intent.CONNECT:
                rows.append(self.recorder.build_turn(ctx, "ai", "question", ctx.question))
                ctx.transcript.append({"speaker": "ai", "kind": "question", "text": ctx.question})
            await self._persist(ctx, finished=finished)
            await self.recorder.save_turns(rows)
            if finished or transition.intent is Intent.CONNECT:
                await self.recorder.save_summary(ctx, engine=engine, closed=finished)
            return self._response(ctx, started, engine)

    # 옛 API(라우터·MCP 호환) — 모두 act 로
    async def feedback(self, session_id: str, feedback: str, hint_text: str | None, request_id: str,
                       owner: str = "") -> DrawingSessionResponse:
        """맞았어/아니야/힌트/힌트 없이 다시."""
        return await self.act(session_id, feedback, hint_text if feedback == "hint" else None, request_id, owner)

    async def reveal(self, session_id: str, answer: str, request_id: str, owner: str = "") -> DrawingSessionResponse:
        """정답 알려 주기(대상·장면·상상 이야기 모두 그대로 받아들임)."""
        return await self.act(session_id, "reveal", answer, request_id, owner)

    async def reflect(self, session_id: str, answer: str | None, skip: bool, request_id: str,
                      owner: str = "") -> DrawingSessionResponse:
        """마무리 질문 대답(또는 다음에 말할래)."""
        if skip or not (answer or "").strip():
            return await self.act(session_id, "skip", None, request_id, owner)
        return await self.act(session_id, "reflect", answer, request_id, owner)

    async def end(self, session_id: str, request_id: str = "", owner: str = "") -> DrawingSessionResponse:
        """그만하기(마무리 말과 함께 닫고 그림을 지움)."""
        return await self.act(session_id, "end", None, request_id, owner)

    async def delete(self, session_id: str, owner: str = "") -> None:
        """세션·이미지 삭제(새 그림 업로드 전 초기화용). 남의 세션이면 조용히 무시."""
        try:
            state, _ = await self.sessions.load(session_id)
            if state and state.get("owner") and owner and state["owner"] != owner_key(owner):
                return
        except Exception:
            logger.warning("세션 확인 실패 — 삭제는 진행", exc_info=True)
        await self.sessions.delete(session_id)

    # ── 내부 ────────────────────────────────────────────────────
    @asynccontextmanager
    async def _locked(self, session_id: str):  # type: ignore[no-untyped-def]
        """세션 잠금(이미 처리 중이면 409)."""
        try:
            async with self.sessions.lock(session_id, self.lock_ttl):
                yield
        except SessionBusy as exc:
            raise ServiceError(409, "SESSION_BUSY", "아직 생각하고 있어! 조금만 기다려 줘.") from exc

    async def _invoke(self, ctx: GameContext, intent: str, request_id: str, *, image_png: bytes | None,
                      features: Any = None, child_text: str | None = None, correct: bool = False) -> dict[str, Any]:
        """대화 그래프 한 차례."""
        if intent in ("guess", "connect") and features is None and image_png:
            try:
                features = extract_features(Image.open(io.BytesIO(image_png)).convert("RGB"))
            except Exception:
                logger.warning("그림 단서 추출 실패 — 단서 없이 진행", exc_info=True)
        state = await self.graph.ainvoke({
            "request_id": request_id, "session_id": ctx.session_id, "intent": intent, "round": ctx.round,
            "max_rounds": ctx.max_rounds, "image_png": image_png, "features": features,
            "observations": list(ctx.observations), "previous_guesses": [g["guess"] for g in ctx.guesses],
            "previous_subjects": [g.get("subject", "") for g in ctx.guesses if g.get("subject")],
            "hints": list(ctx.hints), "child_text": child_text, "correct": correct,
            "answer": ctx.answer or "", "answer_phrase": ctx.answer_phrase or "",
            "clues": [c for g in ctx.guesses for c in g.get("clues", [])][:6],
            "question_type": ctx.question_type, "question": ctx.question or "", "attempts": 0, "trace": [],
        })
        return dict(state)

    def _apply_guess(self, ctx: GameContext, out: dict[str, Any], features: Any, *, opener: str,
                     hint_used: bool = False) -> None:
        """추측 결과를 컨텍스트에 반영하고 AI 말을 만듭니다(첫 추측: '와, 뭘 그린 걸까?…')."""
        guess = out.get("guess") or "어떤 이야기를 그린 걸까? 힌트를 하나 더 줄래?"
        if out.get("hints") is not None and hint_used:
            ctx.hints = list(out["hints"])
        if not ctx.observations:
            ctx.observations = list(out.get("new_observations") or (features.clues[:4] if features else []))[:6]
        ctx.guesses.append({"round": ctx.round, "guess": guess, "subject": out.get("subject", ""),
                            "clues": list(out.get("clues", []))[:3], "hint_used": hint_used})
        ctx.message = f"{opener} {_drop_repeated_interjection(opener, guess)}".strip()

    async def _load(self, session_id: str, owner: str) -> tuple[GameContext, bytes | None]:
        """세션 읽기 + 소유자 확인(남의 세션은 '없음'과 같게 404)."""
        if not session_id.startswith("drw_") or len(session_id) != 20:
            raise ServiceError(400, "BAD_SESSION", "세션 형식이 올바르지 않아요.")
        state, image = await self.sessions.load(session_id)
        if state is None:
            raise ServiceError(404, "SESSION_EXPIRED", "놀이 시간이 끝났어요. 그림을 다시 올려 줘.")
        ctx = GameContext.from_dict(state)
        if ctx.owner and owner and ctx.owner != owner_key(owner):
            logger.warning("다른 사용자의 그림 세션 접근 시도 session=%s", session_id)
            raise ServiceError(404, "SESSION_EXPIRED", "놀이 시간이 끝났어요. 그림을 다시 올려 줘.")
        return ctx, image

    async def _drop_image(self, ctx: GameContext) -> None:
        """정답을 이은 뒤 그림을 바로 지웁니다(실패해도 TTL 로 지워짐)."""
        try:
            await self.sessions.drop_image(ctx.session_id)
            ctx.image_deleted = True
        except Exception:
            logger.exception("그림 즉시 삭제 실패 — TTL 로 지워짐")

    async def _persist(self, ctx: GameContext, finished: bool) -> None:
        ctx.transcript = ctx.transcript[-TRANSCRIPT_MAX:]
        if finished:
            await self.sessions.delete(ctx.session_id)  # 끝나면 대화 상태·그림 모두 즉시 삭제
            ctx.image_deleted = True
        else:
            await self.sessions.save(ctx.session_id, ctx.to_dict(), None, self.settings.drawing_session_ttl_s)
        await self._save_meta(ctx, finished)

    async def _save_meta(self, ctx: GameContext, finished: bool = False) -> None:
        """이미지·힌트 원문 없이 진행 메타데이터만 저장합니다."""
        try:
            await self.store.arun("upsert_drawing_session", {
                "session_id": ctx.session_id, "status": ctx.status, "guesses_used": len(ctx.guesses),
                "used_hint": bool(ctx.hints), "outcome": ctx.outcome if finished else None,
                "ended_at": datetime.now(timezone.utc).replace(tzinfo=None) if finished else None,
            })
        except Exception:
            logger.exception("그림 세션 메타 저장 실패(놀이는 계속)")

    def _response(self, ctx: GameContext, started: float, engine: str | None) -> DrawingSessionResponse:
        actions = allowed_actions(ctx)
        return DrawingSessionResponse(
            session_id=ctx.session_id, status=ctx.status if ctx.status in (  # type: ignore[arg-type]
                "guessing", "awaiting_hint", "awaiting_reveal", "reflecting") else "closed",
            outcome=ctx.outcome, round=ctx.round, max_rounds=ctx.max_rounds, message=ctx.message,  # type: ignore[arg-type]
            question=ctx.question, guesses=[GuessTurn(**g) for g in ctx.guesses],
            turns=[DialogueTurn(**t) for t in ctx.transcript[-TRANSCRIPT_MAX:]],
            answer=ctx.answer_phrase, elements=ctx.elements, allowed_actions=actions,  # type: ignore[arg-type]
            can_hint="hint" in actions, engine={**self.engine_info, "llm": engine or self.llm.name},
            image_stored=False, image_deleted=ctx.image_deleted, latency_ms=_ms(started),
        )


def _ms(started: float) -> int:
    """걸린 시간(ms)."""
    return int((time.perf_counter() - started) * 1000)
