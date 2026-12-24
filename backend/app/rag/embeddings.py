"""임베딩 전략(Strategy) 모듈.

- ``OpenAIEmbeddingStrategy``: text-embedding-3-large (LangChain ``OpenAIEmbeddings``).
- ``HashingEmbeddingStrategy``: 네트워크 없이 동작하는 Kiwi 형태소 + 문자 2-gram 특징 해싱 임베딩.
  API 키가 없는 개발·테스트·시연 환경에서 같은 FAISS 파이프라인을 그대로 검증하기 위한 대체 구현입니다.

디자인 패턴:
    - 전략(Strategy): 검색기는 ``EmbeddingStrategy`` 인터페이스만 알고, 구현은 설정으로 교체합니다.
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
from abc import ABC, abstractmethod
from collections import Counter, OrderedDict

import numpy as np

from app.core.config import Settings
from app.rag.tokenizer import cached_content_tokens

logger = logging.getLogger(__name__)


class EmbeddingStrategy(ABC):
    """임베딩 전략 인터페이스."""

    name: str = "base"
    dimension: int = 0
    remote: bool = False  # True 면 외부 API 를 기다림 → 검색기가 별도 스레드에서 불러 다른 요청이 멈추지 않게 함

    @abstractmethod
    def embed_documents(self, texts: list[str]) -> np.ndarray:
        """문서 목록을 (N, D) float32 L2-정규화 행렬로 변환합니다."""

    @abstractmethod
    def embed_query(self, text: str) -> np.ndarray:
        """질의를 (D,) float32 L2-정규화 벡터로 변환합니다."""


def _l2_normalize(matrix: np.ndarray) -> np.ndarray:
    """행 단위 L2 정규화(코사인 유사도 = 내적)."""
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32)


class HashingEmbeddingStrategy(EmbeddingStrategy):
    """형태소 + 문자 2-gram 특징을 해싱해 고정 차원 벡터를 만드는 오프라인 임베딩.

    Attributes:
        dimension: 벡터 차원(기본 1024).
    """

    name = "hashing-kiwi-1024"

    def __init__(self, dimension: int = 1024) -> None:
        self.dimension = dimension

    def _features(self, text: str) -> Counter[str]:
        """텍스트에서 해싱할 특징(형태소 unigram, 형태소 bigram, 문자 2-gram)을 뽑습니다."""
        tokens = list(cached_content_tokens(text))
        feats: Counter[str] = Counter(f"w:{t}" for t in tokens)
        feats.update(f"b:{a}_{b}" for a, b in zip(tokens, tokens[1:]))
        compact = "".join(ch for ch in text if not ch.isspace())
        feats.update(f"c:{compact[i:i + 2]}" for i in range(len(compact) - 1))
        return feats

    def _vector(self, text: str) -> np.ndarray:
        vec = np.zeros(self.dimension, dtype=np.float32)
        for feat, count in self._features(text).items():
            digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            weight = (1.0 + math.log(count)) * (1.6 if feat.startswith("w:") else 1.0)
            vec[idx] += sign * weight
        return vec

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return _l2_normalize(np.vstack([self._vector(t) for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return _l2_normalize(self._vector(text)[None, :])[0]


class OpenAIEmbeddingStrategy(EmbeddingStrategy):
    """OpenAI text-embedding-3-large 임베딩(LangChain 래퍼).

    같은 고민으로 '다른 문장 보기'를 누르면 질의가 같으므로 최근 질의 벡터를 메모리에 잠깐 둡니다(E2E 3차 N-07).
    열쇠는 질의의 해시뿐이라 학생 글은 남지 않습니다.
    """

    remote = True
    QUERY_CACHE = 256

    def __init__(self, settings: Settings) -> None:
        from langchain_openai import OpenAIEmbeddings  # 지연 임포트: 오프라인 환경 기동 속도 확보

        self.name = settings.embedding_model
        self.dimension = settings.embedding_dimensions
        self._client = OpenAIEmbeddings(
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            api_key=settings.openai_api_key.get_secret_value(),
            base_url=settings.openai_base_url,
            request_timeout=settings.openai_timeout_s,
            max_retries=2,
        )
        self._recent: OrderedDict[str, np.ndarray] = OrderedDict()
        self._lock = threading.Lock()  # 여러 요청이 스레드에서 함께 부름

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        try:
            return _l2_normalize(np.asarray(self._client.embed_documents(texts), dtype=np.float32))
        except Exception:
            logger.exception("OpenAI 문서 임베딩 실패")
            raise

    def embed_query(self, text: str) -> np.ndarray:
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with self._lock:
            if key in self._recent:
                self._recent.move_to_end(key)
                return self._recent[key]
        try:
            vector = _l2_normalize(np.asarray([self._client.embed_query(text)], dtype=np.float32))[0]
            with self._lock:
                self._recent[key] = vector
                while len(self._recent) > self.QUERY_CACHE:
                    self._recent.popitem(last=False)
            return vector
        except Exception:
            logger.exception("OpenAI 질의 임베딩 실패")
            raise


def create_embedding_strategy(settings: Settings) -> EmbeddingStrategy:
    """설정에 맞는 임베딩 전략을 만듭니다(팩토리 메서드).

    Args:
        settings: 설정.

    Returns:
        EmbeddingStrategy 구현체.
    """
    if settings.effective_llm_provider == "openai":
        return OpenAIEmbeddingStrategy(settings)
    return HashingEmbeddingStrategy()
