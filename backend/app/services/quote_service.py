"""'오늘의 문장' 서비스 — 퍼사드(Facade).

라우터·MCP 서버·평가 스크립트는 이 클래스 하나만 호출하면 됩니다.
내부에서 가드 체인, 하이브리드 검색, LangGraph, 저장소를 조립·호출합니다.

핵심 규칙:
    - 같은 대화(conversation_id)와 같은 요약이면 저장된 결과를 재사용합니다(화면을 다시 열 때마다 재추천 금지).
    - 고민 요약은 PII 마스킹 후 저장하며, 원문은 저장하지 않습니다.

2026-12-20 수집 문장 활용:
    - 추천 후보 = quotes.json(65건) + 웹크롤러가 수집하고 사람이 승인한 문장(quotes 표 Q10001~, QUOTE_POOL=reviewed).
    - 묶음은 '스냅숏'(문구 사전·검색기·그래프)으로 들고 있다가, QUOTE_POOL_REFRESH_S 마다 버전만 확인하고
      바뀌었으면 뒤에서 새 스냅숏을 만들어 한 번에 바꿉니다(요청은 그동안 이전 스냅숏으로 — 멈춤 없음).
      바뀐 문장만 임베딩합니다(QuoteIndexBuilder.load_or_embed(previous)).
    - 수집 문장이 답으로 쓰이면 그 글(crawl_page)·같은 주소의 공공데이터 항목에 '오늘의 문장 - AI 답변'을 남기고,
      결과 없음이면 주제·상황 코드만 남겨(학생 글 없음) 다음 작품 찾기가 부족한 주제부터 찾게 합니다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ServiceError
from app.db.store import DataStore
from app.graphs.common import EventBus
from app.graphs.quote_graph import SAFETY_RESOURCES, QuoteGraphBuilder
from app.rag.topic_classifier import load_topic_classifier
from app.guards.factory import GuardFactory
from app.llm.base import LLMProvider
from app.rag.context import SAFETY_REASON
from app.rag.embeddings import EmbeddingStrategy
from app.db.quote_pool import is_crawl_quote
from app.rag.retriever import HybridRetriever, QuoteIndexBuilder
from app.rag.tokenizer import is_story_scene
from app.schemas.quotes import (MESSAGE_LABELS, TOPIC_LABELS, Quote, QuoteOut, RecommendRequest,
                                RecommendResponse, ReportPreview, SafetyNotice)

logger = logging.getLogger(__name__)


def load_quotes(path: Path) -> list[Quote]:
    """JSON 데이터 파일에서 문구를 읽고 스키마 검증합니다.

    Raises:
        ServiceError: 파일이 없거나 형식이 잘못된 경우.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        quotes = [Quote.model_validate(item) for item in raw]
        logger.info("문구 데이터 로드 %d건 (servable=%d)", len(quotes), sum(q.servable for q in quotes))
        return quotes
    except FileNotFoundError as exc:
        raise ServiceError(500, "QUOTES_MISSING", "문구 데이터 파일이 없습니다.") from exc
    except Exception as exc:
        logger.exception("문구 데이터 검증 실패")
        raise ServiceError(500, "QUOTES_INVALID", "문구 데이터 형식이 올바르지 않습니다.") from exc


def to_quote_out(quote: Quote) -> QuoteOut:
    """저장 원문 그대로 응답 모델을 만듭니다(번역 여부를 명시)."""
    source = f"{quote.author}, 「{quote.work_title}」"
    if quote.source_detail:
        source += f" · {quote.source_detail}"
    return QuoteOut(quote_id=quote.quote_id, text=quote.text, author=quote.author, work_title=quote.work_title,
                    source_type=quote.source_type, source=source, source_url=quote.source_url,
                    translator=quote.translator, translation_type=quote.translation_type,
                    original_text=quote.original_text)


def pool_quote(row: dict[str, Any]) -> Quote | None:
    """quotes 표 행(+태그) → Quote. 형식이 맞지 않으면 None(그 문장만 빼고 계속)."""
    try:
        data = {k: row.get(k) for k in Quote.model_fields if k in row}
        data["servable"] = bool(row.get("servable"))
        quote = Quote.model_validate(data)
        return quote if quote.topic_tags and quote.message_tags else None
    except Exception:  # 한 문장의 형식 오류가 묶음 전체를 막지 않게
        logger.warning("수집 문장 형식 오류 — 빼고 계속 quote_id=%s", row.get("quote_id"), exc_info=True)
        return None


@dataclass(frozen=True)
class QuoteSnapshot:
    """추천에 쓰는 한 벌(문구 사전·검색기·그래프) — 통째로 바꿔 끼움(요청 중간에 섞이지 않음)."""

    version: str
    quotes: dict[str, Quote]
    retriever: HybridRetriever
    graph: Any
    page_of: dict[str, int] = field(default_factory=dict)  # 수집 문장 quote_id → 게시판 글 page_id

    @property
    def pool_size(self) -> int:
        """수집 문장 수."""
        return len(self.page_of)


class QuoteService:
    """오늘의 문장 퍼사드."""

    def __init__(self, settings: Settings, store: DataStore, llm: LLMProvider, embedder: EmbeddingStrategy,
                 guards: GuardFactory, events: EventBus) -> None:
        self.settings = settings
        self.store = store
        self.llm = llm
        self.embedder = embedder
        self._guards = guards
        self._events = events
        self._tasks: set[asyncio.Task[Any]] = set()
        self._refresh_task: asyncio.Task[Any] | None = None
        self._next_check = time.monotonic() + max(30, int(settings.quote_pool_refresh_s))
        all_quotes = load_quotes(settings.quotes_path)
        self.base_quotes: dict[str, Quote] = {q.quote_id: q for q in all_quotes}
        try:
            store.sync_quotes(all_quotes)
        except Exception:
            logger.exception("문구 DB 동기화 실패 — 검색은 파일 데이터로 계속")
        self.topic_classifier = load_topic_classifier(settings.topic_classifier_path)
        version, rows = self._read_pool()
        self._snap = self._build_snapshot(version, rows, None)

    # ── 스냅숏(2026-12-20) ──
    @property
    def quotes(self) -> dict[str, Quote]:
        """지금 추천에 쓰는 문구 사전(quotes.json + 수집 문장)."""
        return self._snap.quotes

    @property
    def retriever(self) -> HybridRetriever:
        """지금 검색기."""
        return self._snap.retriever

    @property
    def graph(self) -> Any:
        """지금 LangGraph."""
        return self._snap.graph

    @property
    def pool_info(self) -> dict[str, Any]:
        """수집 문장 묶음 상태(로그·점검용)."""
        return {"mode": self.settings.quote_pool, "version": self._snap.version, "size": self._snap.pool_size}

    def _read_pool(self) -> tuple[str, list[dict]]:
        """(버전, 행) — 꺼져 있거나 읽지 못하면 ('off', [])."""
        mode = self.settings.quote_pool
        if mode == "off":
            return "off", []
        try:
            version = self.store.pool_version(mode)
            return version, (self.store.pool_quotes(mode) if version != "off" else [])
        except Exception:  # 묶음 없이도 추천은 됨
            logger.exception("수집 문장 묶음 읽기 실패 — quotes.json 만 써요")
            return "off", []

    def _build_snapshot(self, version: str, rows: list[dict], previous: QuoteSnapshot | None) -> QuoteSnapshot:
        """문구 사전 → 검색기(바뀐 문장만 임베딩) → 그래프."""
        started = time.perf_counter()
        quotes = dict(self.base_quotes)
        page_of: dict[str, int] = {}
        skipped = 0
        for row in rows:
            quote = pool_quote(row)
            if quote is None or not is_crawl_quote(quote.quote_id) or quote.quote_id in self.base_quotes:
                continue
            if quote.review_status != "human_reviewed" and is_story_scene(quote.text):
                skipped += 1  # 예전에 등록된 소설 속 장면(등장인물 이름 등) — 사람이 승인하면 다시 나감(E2E 3차 N-03)
                continue
            quotes[quote.quote_id] = quote
            if row.get("page_id"):
                page_of[quote.quote_id] = int(row["page_id"])
        retriever = (QuoteIndexBuilder(self.settings, self.embedder).with_quotes(list(quotes.values()))
                     .load_or_embed(previous.retriever if previous else None).build())
        graph = QuoteGraphBuilder(self._guards.quote_input_chain(), retriever, quotes, self.llm, self._events,
                                  self.settings.retrieval_top_k, self.settings.candidate_k,
                                  topic_classifier=self.topic_classifier,
                                  recent_fallback=bool(self.settings.quote_recent_fallback),
                                  tone_setting=str(getattr(self.settings, "quote_reason_tone", "auto"))).build()
        logger.info("추천 스냅숏 준비: 문구 %d건(수집 문장 %d건, 소설 속 장면 %d건 뺌) · 버전 %s · %.0fms",
                    len(quotes), len(page_of), skipped, version,
                    (time.perf_counter() - started) * 1000)
        return QuoteSnapshot(version, quotes, retriever, graph, page_of)

    async def refresh_pool(self, force: bool = False) -> bool:
        """수집 문장 묶음이 바뀌었으면 새 스냅숏으로 바꿉니다. 바꿨으면 True."""
        mode = self.settings.quote_pool
        try:
            if mode == "off":
                return False
            version = await self.store.arun("pool_version", mode)
            if version == self._snap.version and not force:
                return False
            rows = await self.store.arun("pool_quotes", mode) if version != "off" else []
            self._snap = await asyncio.to_thread(self._build_snapshot, version, rows, self._snap)
            return True
        except Exception:  # 실패하면 이전 스냅숏으로 계속
            logger.exception("추천 스냅숏 새로 만들기 실패 — 이전 것으로 계속")
            return False

    def _maybe_refresh(self) -> None:
        """정해진 간격마다 뒤에서 버전 확인(요청을 기다리게 하지 않음)."""
        now = time.monotonic()
        if self.settings.quote_pool == "off" or now < self._next_check:
            return
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._next_check = now + max(30, int(self.settings.quote_pool_refresh_s))
        self._refresh_task = self._background(self.refresh_pool())

    def _background(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """응답을 늦추지 않는 뒤 작업(참조를 잡아 두어 중간에 사라지지 않게)."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _after_answer(self, state: dict, snap: QuoteSnapshot) -> None:
        """답을 낸 뒤 기록(뒤에서): 수집 문장 → 데이터 활용, 결과 없음 → 부족 주제 코드."""
        try:
            quote_id = state.get("quote_id")
            if state.get("status") == "ok" and quote_id in snap.page_of:
                quote = snap.quotes.get(quote_id)
                self._background(self.store.arun("record_answer_usage", snap.page_of[quote_id],
                                                 quote.source_url if quote else None))
            sig = state.get("signals") or {}
            kind = None
            if state.get("status") == "no_result" and not state.get("safety") and sig:
                kind = "llm_none" if state.get("candidates") else "no_candidate"
            elif state.get("status") == "ok" and state.get("fallback") == "recent":
                kind = "exhausted"
            if kind and self.settings.quote_gap_logging:
                self._background(self.store.arun("record_gap", kind, list(sig.get("topic_hints") or []),
                                                 list(sig.get("modes") or []), list(sig.get("caution_flags") or []),
                                                 len(state.get("candidates") or [])))
        except Exception:  # 기록 실패가 응답을 막지 않게
            logger.warning("추천 뒤 기록 실패", exc_info=True)

    @property
    def engine_info(self) -> dict[str, str]:
        """응답에 표시할 엔진 정보."""
        return {"llm": self.llm.name, "embedding": self.embedder.name, "retrieval": "faiss+bm25(kiwi)+rrf"}

    async def recommend(self, req: RecommendRequest, request_id: str) -> RecommendResponse:
        """문구를 추천합니다.

        Args:
            req: 추천 요청.
            request_id: 추적 ID.

        Returns:
            RecommendResponse.
        """
        start = time.perf_counter()
        state: dict = {}
        self._maybe_refresh()
        snap = self._snap  # 이 요청은 끝까지 같은 스냅숏(중간에 바뀌어도 섞이지 않음)
        try:
            masked_for_hash, _ = await self._mask(req.summary)
            summary_hash = hashlib.sha256(masked_for_hash.encode()).hexdigest()
            if req.conversation_id:
                await self.store.arun("ensure_conversation", req.conversation_id)
                if not req.force_new:
                    cached = await self.store.arun("find_recommendation", req.conversation_id, summary_hash)
                    if cached:
                        return self._from_record(cached, request_id, reused=True,
                                                 quote=await self._quote_for(cached.get("quote_id")))
            state = await snap.graph.ainvoke({
                "request_id": request_id, "raw_summary": req.summary, "recent_ids": req.recent_quote_ids,
                "topic_tags": req.topic_tags, "attempts": 0, "trace": [],
            })
            latency = int((time.perf_counter() - start) * 1000)
            rec_id = "rec_" + uuid.uuid4().hex[:16]
            record = {
                "recommendation_id": rec_id, "conversation_id": req.conversation_id, "summary_hash": summary_hash,
                "masked_summary": state.get("summary", masked_for_hash)[:1000], "quote_id": state.get("quote_id"),
                "status": state.get("status", "no_result"), "reason": (state.get("reason") or "")[:300] or None,
                "matched_topics": state.get("matched_topics", []), "matched_messages": state.get("matched_messages", []),
                "engine": state.get("engine", self.llm.name), "latency_ms": latency,
                "safety": bool(state.get("safety")), "block_code": state.get("block_code"),
                # '고른 이유' 말투(2026-12-22) — DB 칸은 늘리지 않음: 응답·메모리 저장소에만(다시 열면 표시 안 함)
                "reason_tone": state.get("tone") if state.get("status") == "ok" else None,
            }
            await self.store.arun("save_recommendation", record)
            self._after_answer(state, snap)
            return self._from_record(record, request_id, quote=snap.quotes.get(record["quote_id"] or ""))
        except ServiceError:
            raise
        except Exception as exc:
            logger.exception("추천 처리 실패")
            raise ServiceError(503, "RECOMMEND_FAILED", "추천을 만들지 못했어요. 잠시 후 다시 시도해 주세요.") from exc
        finally:
            logger.info("추천 처리 status=%s nodes=%d", state.get("status"), len(state.get("trace", [])))

    async def _mask(self, text: str) -> tuple[str, list[str]]:
        """해시·저장용으로 PII 를 먼저 마스킹합니다."""
        from app.guards.input_validation import sanitize_text

        return self._pii.mask(sanitize_text(text))

    @property
    def _pii(self):  # type: ignore[no-untyped-def]
        from app.guards.pii import PIIGuard

        if not hasattr(self, "_pii_guard"):
            self._pii_guard = PIIGuard()
        return self._pii_guard

    async def _quote_for(self, quote_id: str | None) -> Quote | None:
        """지난 기록의 문장 — 지금 묶음에 없으면(사람이 내린 수집 문장 등) 저장소에서 찾습니다."""
        if not quote_id:
            return None
        quote = self.quotes.get(quote_id)
        if quote is not None or not is_crawl_quote(quote_id):
            return quote
        try:
            rows = await self.store.arun("pool_quotes", self.settings.quote_pool, [quote_id])
            return pool_quote(rows[0]) if rows else None
        except Exception:
            logger.warning("지난 추천 문장 조회 실패 quote_id=%s", quote_id, exc_info=True)
            return None

    def _from_record(self, rec: dict, request_id: str, reused: bool = False,
                     quote: Quote | None = None) -> RecommendResponse:
        """저장 레코드를 응답 모델로 변환합니다(카드·리포트가 같은 결과를 재사용)."""
        if quote is None and rec.get("quote_id"):
            quote = self.quotes.get(rec["quote_id"])
        safety = None
        # MySQL 기록에는 위기 표시 칸이 없으므로 이유 글로도 알아봄(같은 대화를 다시 열어도 안내가 빠지지 않게 — 2026-12-24)
        if rec.get("safety") or rec.get("reason") == SAFETY_REASON:
            safety = SafetyNotice(message="혼자 견디지 않아도 돼요. 지금 바로 이야기를 들어 줄 곳이 있어요.",
                                  resources=SAFETY_RESOURCES)
        status = rec["status"]
        return RecommendResponse(
            request_id=request_id, recommendation_id=rec["recommendation_id"], status=status,
            quote=to_quote_out(quote) if quote and status == "ok" else None,
            reason=rec.get("reason"), matched_topics=[TOPIC_LABELS.get(t, t) for t in rec.get("matched_topics", [])],
            matched_messages=[MESSAGE_LABELS.get(m, m) for m in rec.get("matched_messages", [])],
            safety_notice=safety, block_code=rec.get("block_code") if status == "blocked" else None,
            engine={**self.engine_info, "llm": rec.get("engine", self.llm.name)}, reused=reused,
            latency_ms=int(rec.get("latency_ms", 0)),
            reason_tone=rec.get("reason_tone") if rec.get("reason_tone") in ("playful", "calm") and status == "ok" else None,
        )

    async def get_recommendation(self, recommendation_id: str, request_id: str) -> RecommendResponse:
        """저장된 추천을 조회합니다(재추천 없음)."""
        rec = await self.store.arun("get_recommendation", recommendation_id)
        if not rec:
            raise ServiceError(404, "NOT_FOUND", "추천 결과를 찾을 수 없어요.")
        return self._from_record(rec, request_id, reused=True, quote=await self._quote_for(rec.get("quote_id")))

    async def create_report(self, recommendation_id: str, request_id: str) -> ReportPreview:
        """추천 결과를 리포트에 연결합니다(실제 리포트 생성은 후속 작업 — 여기서는 미리보기)."""
        rec = await self.get_recommendation(recommendation_id, request_id)
        if rec.status != "ok":
            raise ServiceError(409, "NO_QUOTE", "추천된 문장이 있는 결과만 리포트에 담을 수 있어요.")
        report_id = "rep_" + uuid.uuid4().hex[:16]
        raw = await self.store.arun("get_recommendation", recommendation_id)
        await self.store.arun("save_report", {"report_id": report_id, "conversation_id": raw.get("conversation_id"),
                                              "recommendation_id": recommendation_id, "title": "오늘의 마음 리포트"})
        return await self.get_report(report_id, request_id)

    async def get_report(self, report_id: str, request_id: str) -> ReportPreview:
        """리포트 미리보기."""
        report = await self.store.arun("get_report", report_id)
        if not report:
            raise ServiceError(404, "NOT_FOUND", "리포트를 찾을 수 없어요.")
        rec = await self.get_recommendation(report["recommendation_id"], request_id)
        return ReportPreview(report_id=report_id, title=report["title"], created_at=str(report["created_at"]),
                             recommendation=rec)

    def get_quote(self, quote_id: str) -> QuoteOut:
        """문구 단건 조회(서비스 가능 문구만)."""
        quote = self.quotes.get(quote_id)
        if not quote or not quote.servable:
            raise ServiceError(404, "NOT_FOUND", "문구를 찾을 수 없어요.")
        return to_quote_out(quote)

    def search(self, keyword: str | None, topic: str | None, limit: int = 10) -> list[dict]:
        """키워드·주제로 문구 목록을 찾습니다(관리·MCP 용, 추천 아님)."""
        out: list[dict] = []
        for quote in self.quotes.values():
            if not quote.servable:
                continue
            if topic and topic not in quote.topic_tags:
                continue
            if keyword and keyword not in quote.text and keyword not in quote.meaning:
                continue
            out.append({"quote_id": quote.quote_id, "text": quote.text, "author": quote.author,
                        "work_title": quote.work_title, "topics": [TOPIC_LABELS[t] for t in quote.topic_tags],
                        "messages": [MESSAGE_LABELS[m] for m in quote.message_tags]})
            if len(out) >= limit:
                break
        return out
