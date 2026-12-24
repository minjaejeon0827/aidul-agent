"""하이브리드 검색기: FAISS(밀집) + BM25(희소, Kiwi) + 태그 가중치 → RRF 결합.

검색 원칙(PROJECT):
    - 주제 태그는 '가중치'로만 쓰고 검색 범위를 한 주제로 제한하지 않습니다.
    - 같은 주제라도 사용자가 원하는 반응(메시지)에 따라 다른 문구가 위로 오도록 합니다.

디자인 패턴:
    - 빌더(Builder): ``QuoteIndexBuilder`` 가 임베딩 → FAISS → BM25 를 단계적으로 조립합니다.
    - 플라이웨이트(Flyweight): 문구 객체는 저장소에 한 번만 두고 검색 결과는 ID 로만 공유합니다.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass, field

import numpy as np
from rank_bm25 import BM25Okapi

from app.core.config import Settings
from app.rag.context import ContextSignals
from app.rag.embeddings import EmbeddingStrategy
from app.rag.tokenizer import cached_content_tokens
from app.rag.vector_store import FaissVectorStore
from app.schemas.quotes import MESSAGE_LABELS, TOPIC_LABELS, Quote

logger = logging.getLogger(__name__)

RRF_K = 60


@dataclass
class ScoredQuote:
    """검색 점수가 붙은 후보."""

    quote_id: str
    score: float
    dense: float = 0.0
    sparse_rank: int | None = None
    dense_rank: int | None = None
    matched_topics: list[str] = field(default_factory=list)
    matched_messages: list[str] = field(default_factory=list)


class HybridRetriever:
    """밀집+희소 하이브리드 검색기."""

    def __init__(self, quotes: dict[str, Quote], store: FaissVectorStore, embedder: EmbeddingStrategy) -> None:
        self.quotes = quotes
        self.store = store
        self.embedder = embedder
        self._bm25_ids = list(store.ids)
        corpus = [list(cached_content_tokens(quotes[qid].search_document())) or ["_"] for qid in self._bm25_ids]
        self._bm25 = BM25Okapi(corpus)

    @staticmethod
    def build_query(summary: str, signals: ContextSignals) -> str:
        """질의 확장: 요약 + 감지된 주제·메시지 라벨을 덧붙입니다."""
        extra = [TOPIC_LABELS[t] for t in signals.topic_hints if t in TOPIC_LABELS]
        extra += [MESSAGE_LABELS[m] for m in signals.preferred_messages if m in MESSAGE_LABELS]
        return summary if not extra else f"{summary}\n{' '.join(extra)}"

    async def aretrieve(self, summary: str, signals: ContextSignals, k: int = 20) -> list[ScoredQuote]:
        """웹 요청용 검색: 외부 임베딩 API 를 기다리는 동안 다른 사용자의 요청이 멈추지 않게 합니다(E2E 3차 N-07).

        예전에는 임베딩 응답을 기다리는 0.3~1초 동안 서버의 이벤트 루프가 통째로 멈춰, 동시에 쓰는 사람이 많을수록
        모두 느려졌습니다. 기다리는 일만 스레드로 보내고, 짧은 계산(FAISS·BM25)은 그대로 둡니다.
        """
        vector = None
        if self.embedder.remote:
            vector = await asyncio.to_thread(self.embedder.embed_query, self.build_query(summary, signals))
        return self.retrieve(summary, signals, k, query_vector=vector)

    def retrieve(self, summary: str, signals: ContextSignals, k: int = 20,
                 query_vector: np.ndarray | None = None) -> list[ScoredQuote]:
        """후보 문구를 점수 순으로 반환합니다.

        Args:
            summary: 마스킹된 요약.
            signals: 맥락 신호.
            k: 반환 개수.
            query_vector: 미리 구한 질의 벡터(없으면 여기서 임베딩).

        Returns:
            점수 내림차순 ScoredQuote 목록.
        """
        try:
            query = self.build_query(summary, signals)
            vector = self.embedder.embed_query(query) if query_vector is None else query_vector
            dense_hits = self.store.search(vector, k=max(k, 30))
            tokens = list(cached_content_tokens(query)) or ["_"]
            bm25_scores = self._bm25.get_scores(tokens)
            sparse_order = sorted(range(len(self._bm25_ids)), key=lambda i: bm25_scores[i], reverse=True)[: max(k, 30)]

            fused: dict[str, ScoredQuote] = {}
            for rank, (qid, sim) in enumerate(dense_hits, start=1):
                item = fused.setdefault(qid, ScoredQuote(qid, 0.0))
                item.score += 1.0 / (RRF_K + rank)
                item.dense, item.dense_rank = sim, rank
            for rank, i in enumerate(sparse_order, start=1):
                if bm25_scores[i] <= 0:
                    continue
                qid = self._bm25_ids[i]
                item = fused.setdefault(qid, ScoredQuote(qid, 0.0))
                item.score += 1.0 / (RRF_K + rank)
                item.sparse_rank = rank

            preferred = signals.preferred_messages
            for item in fused.values():
                quote = self.quotes[item.quote_id]
                item.matched_topics = [t for t in quote.topic_tags if t in signals.topic_hints]
                item.matched_messages = [m for m in quote.message_tags if m in preferred]
                item.score += 0.004 * len(item.matched_topics) + 0.006 * len(item.matched_messages)
            ranked = sorted(fused.values(), key=lambda s: s.score, reverse=True)
            return ranked[:k]
        except Exception:
            logger.exception("하이브리드 검색 실패")
            raise


class QuoteIndexBuilder:
    """검색 인덱스 빌더(Builder 패턴)."""

    def __init__(self, settings: Settings, embedder: EmbeddingStrategy) -> None:
        self.settings = settings
        self.embedder = embedder
        self._quotes: dict[str, Quote] = {}
        self._store: FaissVectorStore | None = None

    def with_quotes(self, quotes: list[Quote]) -> "QuoteIndexBuilder":
        """서비스 가능한(servable) 문구만 인덱스 대상으로 받습니다."""
        self._quotes = {q.quote_id: q for q in quotes if q.servable}
        return self

    def load_or_embed(self, previous: "HybridRetriever | None" = None) -> "QuoteIndexBuilder":
        """저장된 인덱스가 유효하면 재사용하고, 아니면 새로 임베딩합니다.

        Args:
            previous: 지금 쓰는 검색기(2026-12-20). 주면 검색 문서가 같은 문구의 벡터는 그대로 가져오고
                새로 들어온·바뀐 문구만 임베딩합니다(수집 문장 묶음이 바뀔 때 전체를 다시 임베딩하지 않음).
        """
        index_dir = self.settings.index_dir / self.embedder.name.replace("/", "_")
        ids = sorted(self._quotes)
        docs = [self._quotes[i].search_document() for i in ids]
        content_hash = hashlib.sha256("\u241e".join(f"{i}:{d}" for i, d in zip(ids, docs)).encode()).hexdigest()
        store = FaissVectorStore.load(index_dir, self.embedder.name, content_hash)
        if store is not None and set(store.ids) == set(self._quotes):
            logger.info("기존 FAISS 인덱스 재사용 (%d건)", len(store.ids))
            self._store = store
            return self
        vectors = self._embed_reusing(ids, docs, previous)
        store = FaissVectorStore(vectors.shape[1])
        store.add(ids, vectors)
        try:
            store.save(index_dir, self.embedder.name, content_hash)
        except OSError:
            logger.warning("인덱스 저장 실패(읽기 전용 파일시스템일 수 있음) — 메모리 인덱스로 계속")
        self._store = store
        return self

    def _embed_reusing(self, ids: list[str], docs: list[str], previous: "HybridRetriever | None") -> np.ndarray:
        """previous 에 같은 문서가 있으면 그 벡터를 재사용하고 나머지만 임베딩합니다(없으면 전체 임베딩)."""
        try:
            if previous is None or previous.embedder.name != self.embedder.name:
                return self.embedder.embed_documents(docs)
            position = {qid: n for n, qid in enumerate(previous.store.ids)}
            reuse: dict[int, np.ndarray] = {}
            for n, (qid, doc) in enumerate(zip(ids, docs)):
                old = previous.quotes.get(qid)
                if old is not None and qid in position and old.search_document() == doc:
                    reuse[n] = previous.store.index.reconstruct(position[qid])
            fresh = [n for n in range(len(ids)) if n not in reuse]
            out = np.zeros((len(ids), previous.store.dimension), dtype=np.float32)
            if fresh:
                out[fresh] = self.embedder.embed_documents([docs[n] for n in fresh])
            for n, vec in reuse.items():
                out[n] = vec
            logger.info("검색 색인 다시 만들기: 재사용 %d건 · 새로 임베딩 %d건", len(reuse), len(fresh))
            return out
        except Exception:  # 재사용이 안 되면 전체 임베딩(결과는 같음)
            logger.warning("벡터 재사용 실패 — 전체를 다시 임베딩해요", exc_info=True)
            return self.embedder.embed_documents(docs)

    def build(self) -> HybridRetriever:
        """최종 검색기를 반환합니다."""
        if self._store is None:
            raise RuntimeError("load_or_embed() 를 먼저 호출하세요.")
        return HybridRetriever(self._quotes, self._store, self.embedder)
