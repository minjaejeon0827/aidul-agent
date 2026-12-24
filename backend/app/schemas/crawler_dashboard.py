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


class ApiGroup(BaseModel):
    """파이 차트 조각: 검색 API 묶음(OpenAI · 위키미디어 · 도서·저작권 목록 · 공공 연설 Open API·출처 확인)."""

    group: str
    label: str
    total: int
    success: int
    failure: int
    skipped: int
    apis: list[ApiSlice] = Field(description="묶음 안의 API 별 건수(호출 0건인 API 포함)")


class SearchStats(BaseModel):
    """검색 API(OpenAI·MediaWiki·Wikidata·Wikiquote·Gutendex·국립중앙도서관·공유저작물·국회·외교부·출처 확인) 호출 요약."""

    total: int
    success: int
    failure: int
    skipped: int
    xml_converted: int = Field(description="XML 로 받아 JSON 으로 변환한 응답 수")
    by_api: list[ApiSlice]
    groups: list[ApiGroup] = Field(default_factory=list)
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
    groups: list[TrendSeries] = Field(default_factory=list, description="묶음별 월 호출 수(선 그래프)")
    collect_success: list[int]
    collect_failure: list[int]


class BoardCounts(BaseModel):
    """게시판·대기열 현황."""

    collected: int
    queued: int
    failed: int
    works: dict[str, int]
    empty: int = Field(default=0, description="수집 완료 글 중 문장이 0개인 글 수(본문 없음·전부 제외 — E2E 2차 F-05)")


class TypeCount(BaseModel):
    """출처 유형별 페이지·후보 수."""

    type: str
    label: str
    pages: int
    collected: int
    queued: int
    candidates: int


class UsageCount(BaseModel):
    """이용 확인 상태별 페이지·후보 수('확인 필요'는 서비스 사용 금지)."""

    usage: str
    label: str
    servable: bool
    pages: int
    collected: int
    queued: int
    candidates: int


class MatrixCell(BaseModel):
    """출처 유형 × 이용 확인 상태 페이지 수."""

    type: str
    usage: str
    pages: int


class SourceCounts(BaseModel):
    """출처 유형·이용 확인 상태 집계와 도메인 승인 현황."""

    by_type: list[TypeCount]
    by_usage: list[UsageCount]
    matrix: list[MatrixCell]
    servable_candidates: int
    review_candidates: int
    held: int = Field(description="승인 대기 도메인이라 멈춰 둔 출처 수")
    domains: dict[str, int]


class CurationCounts(BaseModel):
    """수집 문장 활용 현황(2026-12-20)."""

    stages: dict[str, int] = Field(default_factory=dict, description="후보 선별 단계별 문장 수(candidate_reviews.stage)")
    pool: int = Field(0, description="지금 '오늘의 문장' 추천 후보로 쓰는 수집 문장 수(QUOTE_POOL 범위 — 기본은 사람 승인만)")
    answered_pages: int = Field(0, description="'오늘의 문장 - AI 답변'으로 쓰인 글 수")
    pending: int = Field(0, description="아직 선별하지 않은 후보 문장 수")


class CrawlerDashboard(BaseModel):
    """웹크롤러 탭 요약."""

    date: str
    timezone: str
    generated_at: str
    periods: list[PeriodStats]
    trend: Trend
    board: BoardCounts
    sources: SourceCounts | None = None
    curation: CurationCounts | None = None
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
    source_type: str = "literature"
    usage_status: str = "public_domain"
    servable: bool = True
    usage_type: list[str] = Field(default_factory=list, description="데이터 활용 코드(「공공 데이터」 게시판과 같은 코드)")
    usage_labels: list[str] = Field(default_factory=list, description="데이터 활용 화면 이름(예: 오늘의 문장 - AI 답변)")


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
    source_type: str = "literature"
    source_type_label: str = "문학 작품"
    usage_status: str = "public_domain"
    usage_label: str = "퍼블릭 도메인"
    servable: bool = True
    collect_mode: str = "full"
    organization: str | None = None
    published_on: str | None = None
    translation: str = "original"
    translation_label: str = "원문"
    primary_score: int | None = None
    domain: str | None = None
    usage_type: list[str] = Field(default_factory=list, description="데이터 활용 코드")
    usage_labels: list[str] = Field(default_factory=list, description="데이터 활용 화면 이름")
    curation: dict[str, Any] = Field(default_factory=dict, description="이 글 문장의 선별 결과(단계별 수·추천 후보 ID)")
