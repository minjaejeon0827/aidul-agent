"""「웹크롤러」 탭(데이터 수집 조회) 응답 스키마.

비밀값(키·비밀번호·접속 정보)은 어떤 필드에도 넣지 않습니다. 링크는 https 주소만 내보냅니다.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ApiSlice(BaseModel):
    """파이 차트 조각: 검색 API 하나의 호출 수."""

    api: str
    label: str
    total: int
    success: int
    failure: int
    skipped: int


class ReasonCount(BaseModel):
    """실패(또는 건너뜀) 사유 하나."""

    reason: str
    label: str
    count: int


class SearchStats(BaseModel):
    """검색 API(OpenAI·MediaWiki·Wikidata·Gutendex) 호출 요약."""

    total: int
    success: int
    failure: int
    skipped: int
    xml_converted: int = Field(description="XML 로 받아 JSON 으로 변환한 응답 수")
    by_api: list[ApiSlice]
    reasons: list[ReasonCount]
    skipped_reasons: list[ReasonCount]


class CollectStats(BaseModel):
    """페이지 수집(httpx·BS4 / Selenium) 결과 요약."""

    total: int
    success: int
    failure: int
    reasons: list[ReasonCount]


class PeriodStats(BaseModel):
    """DAY·MONTH·YEAR 한 기간."""

    key: str = Field(description="day | month | year")
    label: str
    start: str
    end: str
    search: SearchStats
    collect: CollectStats


class TrendSeries(BaseModel):
    """선 그래프 한 줄(API 별 월 호출 수)."""

    api: str
    label: str
    values: list[int]


class Trend(BaseModel):
    """최근 12개월 추이."""

    months: list[str]
    labels: list[str]
    apis: list[TrendSeries]
    collect_success: list[int]
    collect_failure: list[int]


class BoardCounts(BaseModel):
    """게시판·대기열 현황."""

    collected: int
    queued: int
    failed: int
    works: dict[str, int]


class CrawlerDashboard(BaseModel):
    """웹크롤러 탭 요약."""

    date: str
    timezone: str
    generated_at: str
    periods: list[PeriodStats]
    trend: Trend
    board: BoardCounts
    labels: dict[str, dict[str, str]]


class PostSummary(BaseModel):
    """게시판 한 줄(수집 완료 페이지)."""

    id: int
    source_id: str
    title: str
    author: str
    work: str
    language: str
    origin: str
    api: str
    url: str | None
    candidates: int
    saved: int | None
    body_chars: int | None
    collected_at: str | None


class PostPage(BaseModel):
    """게시판 한 쪽."""

    items: list[PostSummary]
    total: int
    page: int
    size: int


class Link(BaseModel):
    """근거 링크."""

    label: str
    url: str


class Sentence(BaseModel):
    """이 페이지에서 뽑은 문장 후보."""

    text: str
    status: str
    reason: str | None = None


class PostDetail(BaseModel):
    """게시글 상세(사이드 드로어)."""

    id: int
    source_id: str
    title: str
    author: str
    work: str
    language: str
    origin: str
    api: str
    api_label: str
    url: str | None
    rights: str | None
    mode: str
    candidates: int
    saved: int | None
    body: str = Field(description="수집기가 BS4 로 뽑은 본문(최대 CRAWL_DISCOVERY_TEXT_MAX_CHARS 자)")
    body_chars: int | None
    body_truncated: bool
    attempts: int
    queued_at: str | None
    collected_at: str | None
    author_death_year: int | None
    verified_by: str | None
    work_origin: str | None
    evidence: dict[str, Any]
    links: list[Link]
    sentences: list[Sentence]
