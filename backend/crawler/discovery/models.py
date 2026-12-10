"""자동 발견 데이터 모델.

- ``SuggestedWork``·``WorkSuggestions``: 1단계 LLM 응답 형식. OpenAI Structured Outputs 에 이 Pydantic 모델을
  그대로 넘겨 JSON 스키마를 강제합니다(필드가 빠지거나 형식이 다르면 SDK 가 거부).
- ``PageSource``: sources.yaml 항목 하나(= 수집할 페이지 하나 = 대시보드 게시글 하나).
  sources.yaml 에는 사용자가 정한 9개 칸만 쓰고, 출처 유형·이용 확인 상태 같은 추가 정보는 MySQL crawl_page_meta 에 둡니다.
- ``WorkOutcome``: 작품(또는 출처) 하나를 확인한 결과(대기열·제외·중복·승인 대기).
- 출처형 자동 발견의 LLM 응답 형식(``SourceLead``)은 crawler/discovery/sources.py 에 있습니다.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

Region = Literal["kr", "en"]


class SuggestedWork(BaseModel):
    """LLM 이 추천한 작품 하나(검증 전 후보)."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="작품명. 대한민국 작품은 한글 원제, 영어권 작품은 영어 원제")
    author: str = Field(description="작가 이름. 대한민국 작가는 한글, 영어권 작가는 영어 표기")
    region: Literal["kr", "en"] = Field(description="kr = 대한민국 작품, en = 영어권 국가 작품")
    author_death_year: int | None = Field(description="작가 사망 연도(모르면 null). 서버가 다시 확인합니다")
    genre: str = Field(description="시, 소설, 수필, 동화 중 하나")
    why_for_teens: str = Field(description="청소년에게 위로·용기가 되는 이유 한 문장")


class WorkSuggestions(BaseModel):
    """LLM 응답 전체."""

    model_config = ConfigDict(extra="forbid")

    works: list[SuggestedWork]


def normalize_name(text: str) -> str:
    """비교용 정규화: NFKC, 소문자, 괄호 속 설명·문장부호·공백 제거."""
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"\(.*?\)|\[.*?\]|『|』|「|」|《|》|〈|〉", " ", text)
    text = re.sub(r"^(the|a|an)\s+", "", text.strip())
    return re.sub(r"[\W_]+", "", text)


def work_key(author: str, title: str) -> str:
    """작품 식별자: SHA1(정규화 작가|정규화 작품). 표기가 조금 달라도 같은 작품을 같은 키로 묶습니다."""
    return hashlib.sha1(f"{normalize_name(author)}|{normalize_name(title)}".encode(), usedforsecurity=False).hexdigest()


def url_hash(url: str) -> str:
    """URL 식별자(끝 / 와 대소문자 차이 무시)."""
    return hashlib.sha1(url.strip().rstrip("/").lower().encode(), usedforsecurity=False).hexdigest()


def meta_key(speaker: str, date: str | None, title: str) -> str:
    """출처 중복 기준(URL 과 함께 씀): SHA1(정규화 말한 사람|날짜|정규화 자료명).

    같은 연설이 다른 주소(대통령실·정책브리핑·국회 회의록)에 실려도 한 번만 모읍니다. 날짜를 모르면 자료명만 봅니다.
    """
    day = re.sub(r"[^0-9]", "", date or "")[:8]
    raw = f"{normalize_name(speaker)}|{day}|{normalize_name(title)}"
    return hashlib.sha1(raw.encode(), usedforsecurity=False).hexdigest()


def host_of(url: str) -> str:
    """URL 의 호스트(소문자, 포트 제외)."""
    from urllib.parse import urlsplit

    return (urlsplit(url).hostname or "").lower()


def make_source_id(region: str, page_title: str) -> str:
    """sources.yaml id: auto_<kr|en>_<페이지 제목 해시 10자>(64자 제한 안, 한글 제목도 안전)."""
    digest = hashlib.sha1(page_title.encode(), usedforsecurity=False).hexdigest()[:10]
    return f"auto_{region}_{digest}"


@dataclass
class PageSource:
    """수집할 페이지 하나(sources.yaml 항목 형식)."""

    id: str
    name: str
    url: str
    language: str
    author: str
    work: str
    rights: str
    mode: str = "static"
    selector: str = "div.mw-parser-output div.poem p, div.mw-parser-output p"
    api: str = "mediawiki"
    # ── 아래는 sources.yaml 에 쓰지 않고 crawl_page_meta 에만 저장하는 추가 정보 ──
    source_type: str = "literature"  # literature | speech | interview | publisher_intro | institution_record
    usage_status: str = "public_domain"  # public_domain | licensed | political_speech | needs_review
    collect_mode: str = "full"  # full | minimal(후보 문장과 짧은 앞뒤 맥락만)
    organization: str = ""  # 기관·출판사
    published_on: str | None = None  # 자료 날짜(YYYY-MM-DD 또는 YYYY)
    translation: str = "original"  # original | own_translation(자체 번역 필요) | published_translation | institution_translation
    primary_score: int | None = None  # 원출처 우선 점수(0~100)
    domain: str = ""
    dedupe: str | None = None  # meta_key(말한 사람|날짜|자료명)

    YAML_FIELDS: ClassVar[tuple[str, ...]] = ("id", "name", "url", "language", "author", "work", "rights", "mode",
                                              "selector")

    def as_yaml_item(self) -> dict[str, Any]:
        """sources.yaml 에 쓰는 항목(사용자가 정한 9개 필드)."""
        data = asdict(self)
        return {k: data[k] for k in self.YAML_FIELDS}

    def meta(self) -> dict[str, Any]:
        """crawl_page_meta 에 저장할 추가 정보."""
        return {"source_type": self.source_type, "usage_status": self.usage_status, "collect_mode": self.collect_mode,
                "organization": self.organization[:120], "published_on": self.published_on,
                "translation": self.translation, "primary_score": self.primary_score,
                "domain": (self.domain or host_of(self.url))[:120], "dedupe_key": self.dedupe}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PageSource:
        """저장해 둔 dict(승인 대기 작품의 evidence.page)에서 되살립니다."""
        names = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class WorkOutcome:
    """작품 하나를 확인한 결과."""

    work: SuggestedWork
    key: str
    status: str  # queued | rejected | duplicate
    reason: str | None = None
    death_year: int | None = None
    verified_by: str | None = None
    rights: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    pages: list[PageSource] = field(default_factory=list)
    origin: str | None = None  # 이 작품을 제안한 전략(openai | seed | openai_search | official_api | retry)
    source_type: str = "literature"
    transient: bool = False  # 확인 API 일시 장애로 판정하지 못함(곧 다시 확인)
