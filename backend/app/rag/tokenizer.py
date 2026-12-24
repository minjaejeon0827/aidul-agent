"""한국어 형태소 분석기(Kiwi) 래퍼.

- BM25 희소 검색, 오프라인 해싱 임베딩, 주제 힌트 추출, 크롤링 중복 제거에 공통으로 씁니다.
- Kiwi 는 모델 로딩에 약 1초가 걸리므로 싱글톤으로 한 번만 만듭니다(lifespan 에서 예열).
"""

from __future__ import annotations

import logging
import re
import threading
from functools import lru_cache
from itertools import pairwise

from kiwipiepy import Kiwi

logger = logging.getLogger(__name__)

# 검색에 의미 있는 품사: 일반/고유명사, 동사, 형용사, 어근, 외국어, 한자, 수사, 일반부사
CONTENT_TAGS = {"NNG", "NNP", "VV", "VA", "XR", "SL", "SH", "NR", "MAG", "VV-R", "VA-R", "VV-I", "VA-I"}
_STOP = {"하", "있", "되", "않", "없", "같", "보", "이", "것", "수", "좀", "너무", "그냥", "정말", "진짜"}


class KoreanTokenizer:
    """Kiwi 기반 토크나이저(싱글톤)."""

    _instance: "KoreanTokenizer | None" = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._kiwi = Kiwi()
        self._call_lock = threading.Lock()  # Kiwi 객체를 여러 스레드에서 동시에 쓰지 않도록 보호
        logger.info("Kiwi 형태소 분석기 로드 완료")

    @classmethod
    def instance(cls) -> "KoreanTokenizer":
        """싱글톤 인스턴스를 반환합니다."""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def morphs(self, text: str) -> list[tuple[str, str]]:
        """(형태, 품사) 목록을 반환합니다.

        Args:
            text: 입력 문장.

        Returns:
            형태소 목록. 분석 실패 시 공백 분리 결과로 대체합니다.
        """
        try:
            with self._call_lock:
                return [(t.form, t.tag) for t in self._kiwi.tokenize(text)]
        except Exception:
            logger.exception("형태소 분석 실패 — 공백 분리로 대체")
            return [(w, "UNK") for w in text.split()]

    def content_tokens(self, text: str) -> list[str]:
        """검색용 내용어 토큰(어간 원형 포함)을 반환합니다."""
        tokens: list[str] = []
        for form, tag in self.morphs(text):
            if tag in CONTENT_TAGS and form not in _STOP and len(form) >= 1:
                tokens.append(form.lower())
        return tokens

    def nouns(self, text: str) -> list[str]:
        """명사만 추출합니다(힌트 키워드 추출용)."""
        return [form for form, tag in self.morphs(text) if tag in {"NNG", "NNP"}]


@lru_cache(maxsize=2048)
def cached_content_tokens(text: str) -> tuple[str, ...]:
    """자주 반복되는 문서·질의의 토큰화를 캐시합니다."""
    return tuple(KoreanTokenizer.instance().content_tokens(text))


# ── 이야기 속 한 장면 고르기(E2E 3차 N-03) ────────────────────────
_FIRST_PERSON = {"나", "내", "저", "제", "우리", "저희", "너", "네", "너희"}
_PAST_END = re.compile(r"[았었였했갔왔봤났졌렸꼈겼쳤섰컸떴썼탔됐]다[\s.!?…\"'”’」』)]*$")


def is_story_scene(text: str) -> bool:
    """소설 속 한 장면(누가 무엇을 했다)이라 홀로 읽으면 뜻이 통하지 않는 문장인지.

    예: '영채는 더할 수 없이 기뻐하였다'(등장인물 이름) — 앞 이야기를 모르는 학생에게는 위로가 되지 않습니다.

    두 가지로 봅니다.
        1) 지난 일을 서술하며 끝나고(…하였다·…웃었다) '나·우리·너'가 없는 문장
        2) 사람 이름처럼 쓰인 고유명사가 주어·부르는 말인 문장(순이야, 정희는 …)
    형태소 분석기가 모르는 이름(영채)이 있어 1)을 함께 씁니다. 사람이 승인한 문장에는 쓰지 않습니다(사람 판단이 우선).
    """
    morphs = KoreanTokenizer.instance().morphs(text)
    if _PAST_END.search(text.strip()) and not any(tag == "NP" and form in _FIRST_PERSON for form, tag in morphs):
        return True
    return any(tag == "NNP" and len(form) >= 2 and nxt in {"JKS", "JKV", "JX"}
               for (form, tag), (_, nxt) in pairwise(morphs))
