"""「공공 데이터」 탭과 화면 '참고' 응답 스키마.

비밀값(인증키·비밀번호·접속 정보)과 학생·아이가 쓴 원문은 어떤 필드에도 넣지 않습니다. 링크는 https 주소만 내보냅니다.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, Field


# ── 화면 '참고' ─────────────────────────────────────────────────
class ReferenceItem(BaseModel):
    """참고 카드의 항목 한 줄."""

    title: str
    subtitle: str = ""
    url: str | None = None


class RegionOption(BaseModel):
    """지역 선택지."""

    code: str
    label: str


class Finder(BaseModel):
    """지역을 골라야 하는 카드(청소년상담복지센터)."""

    regions: list[RegionOption]


class ReferenceCard(BaseModel):
    """'참고' 카드 한 장 — Open API 서비스 이름(service)과 기관(provider)은 항상 있음."""

    key: str
    title: str
    description: str
    source: str
    number: int = Field(description="사용자 Open API 목록 번호(1~18)")
    service: str = Field(description="Open API 서비스 이름(화면 '출처'에 그대로 표시)")
    provider: str
    license_note: str = ""
    as_of: str | None = Field(default=None, description="데이터 기준 시각(ISO)")
    stale: bool = Field(default=False, description="기관 장애로 저장된 지난 데이터를 보여 줌")
    items: list[ReferenceItem] = []
    finder: Finder | None = None


class ReferenceList(BaseModel):
    """'참고' 카드 목록(없으면 빈 목록 — 화면은 '참고' 칸을 숨김)."""

    cards: list[ReferenceCard]
    enabled: bool = True


class DrawingReferenceRequest(BaseModel):
    """그림 놀이 '참고' 요청 — 정답·추측 단어(저장·외부 전송하지 않음, 서버 안 목록과만 비교)."""

    words: list[Annotated[str, Field(max_length=100)]] = Field(min_length=1, max_length=6)


class YouthCenterList(BaseModel):
    """고른 지역의 청소년상담복지센터."""

    region: str
    region_label: str
    service: str
    card: ReferenceCard


# ── 대시보드 ────────────────────────────────────────────────────
class SourceStat(BaseModel):
    """API 한 종류의 호출·저장 수."""

    source: str
    number: int
    label: str
    group: str
    total: int
    success: int
    failure: int
    skipped: int
    items: int
    new_items: int
    changed_items: int
    dup_items: int


class GroupStat(BaseModel):
    """원그래프 조각: API 묶음."""

    group: str
    label: str
    total: int
    success: int
    failure: int
    skipped: int
    sources: list[SourceStat]


class ReasonCount(BaseModel):
    """실패(또는 건너뜀) 사유."""

    reason: str
    label: str
    family: str
    count: int


class FamilyCount(BaseModel):
    """실패 사유 묶음."""

    family: str
    label: str
    count: int


class CallerStat(BaseModel):
    """호출 경로별 건수."""

    caller: str
    label: str
    success: int
    failure: int
    skipped: int
    unstored: int = Field(default=0, description="받았지만 저장 대상이 아닌 항목 수(연동 점검 시험 응답·상담글 종류)")


class PeriodStats(BaseModel):
    """DAY·MONTH·YEAR 한 기간."""

    key: str
    label: str
    start: str
    end: str
    total: int
    success: int
    failure: int
    skipped: int
    xml_converted: int
    stale: int
    items: int
    new_items: int
    changed_items: int
    dup_items: int
    unstored_items: int = Field(default=0, description="받은 항목 중 저장 대상이 아니라 저장하지 않은 수(E2E 2차 F-07)")
    sources: list[SourceStat]
    groups: list[GroupStat]
    reasons: list[ReasonCount]
    reason_families: list[FamilyCount]
    skipped_reasons: list[ReasonCount]
    callers: list[CallerStat]


class TrendSeries(BaseModel):
    """선그래프 한 줄."""

    key: str
    label: str
    values: list[int]
    number: int | None = None
    group: str | None = None


class Trend(BaseModel):
    """최근 12개월."""

    months: list[str]
    labels: list[str]
    groups: list[TrendSeries]
    sources: list[TrendSeries]
    success: list[int]
    failure: list[int]
    skipped: list[int]
    new_items: list[int]


class StorageSource(BaseModel):
    """소스별 저장 현황."""

    source: str
    number: int
    label: str
    group: str
    items: int
    changed: int
    changes: int
    seen: int
    last_seen: str | None


class Storage(BaseModel):
    """저장 현황(중복 검사 결과 누적)."""

    items: int
    seen: int
    duplicates_skipped: int
    changed: int
    sources: list[StorageSource]


class QuotaRow(BaseModel):
    """오늘 호출 수와 하루 상한."""

    source: str
    number: int
    label: str
    used: int
    limit: int


class CatalogRow(BaseModel):
    """Open API 18종 목록."""

    source: str
    number: int
    service: str
    provider: str
    group: str
    group_label: str
    usage: str
    daily_limit: int
    configured: bool | None


class Labels(BaseModel):
    """화면 이름표."""

    groups: dict[str, str]
    reasons: dict[str, str]
    families: dict[str, str]
    callers: dict[str, str]
    statuses: dict[str, str]


class PublicDataDashboard(BaseModel):
    """「공공 데이터」 탭 요약."""

    date: str
    timezone: str
    generated_at: str
    periods: list[PeriodStats]
    trend: Trend
    storage: Storage
    quota: list[QuotaRow]
    catalog: list[CatalogRow]
    labels: Labels


class ItemSummary(BaseModel):
    """게시판 한 줄(저장된 항목)."""

    id: int
    source: str
    number: int | None
    service: str
    group: str | None
    dataset: str
    title: str
    subtitle: str | None
    url: str | None
    first_caller: str
    first_seen: str | None
    last_seen: str | None
    seen_count: int
    change_count: int
    # 2026-12-20 공통 칸(「웹크롤러」 게시판과 같은 이름·같은 뜻)
    collected_at: str | None = Field(None, description="수집(처음 받은) 시각 — first_seen 과 같은 값")
    source_type: str | None = Field(None, description="내용 유형(묶음: youth·life·books·speech)")
    usage_type: list[str] = Field(default_factory=list, description="데이터 활용 코드(「웹크롤러」 게시판과 같은 코드)")
    usage_labels: list[str] = Field(default_factory=list, description="데이터 활용 화면 이름(예: 오늘의 문장 - '참고')")


class ItemPage(BaseModel):
    """게시판 한 쪽."""

    items: list[ItemSummary]
    total: int
    page: int
    size: int


class ItemField(BaseModel):
    """원본 필드 한 칸."""

    key: str
    value: str


class ItemDetail(BaseModel):
    """항목 상세(원본)."""

    id: int
    source: str
    number: int | None
    service: str
    provider: str
    group: str | None
    usage: str
    dataset: str
    item_key: str
    title: str
    subtitle: str | None
    url: str | None
    license_note: str
    first_caller: str
    first_caller_label: str
    first_seen: str | None
    last_seen: str | None
    changed_at: str | None
    seen_count: int
    change_count: int
    truncated: bool
    fields: list[ItemField]
    collected_at: str | None = None
    source_type: str | None = None
    usage_type: list[str] = Field(default_factory=list)
    usage_labels: list[str] = Field(default_factory=list)
    usage_detail: list[dict[str, Any]] = Field(default_factory=list, description="용도별 횟수·처음/마지막 사용")
