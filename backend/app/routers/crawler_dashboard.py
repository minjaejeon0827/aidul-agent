"""「웹크롤러」 탭(데이터 수집 조회) 라우터 — 읽기 전용.

    GET /api/v1/crawler/dashboard?date=YYYY-MM-DD   DAY·MONTH·YEAR 파이 차트, 최근 12개월 선 그래프, 게시판 현황
    GET /api/v1/crawler/posts?page=&size=&q=&language=&origin=&source_type=&usage=&usage_type=   수집 완료 게시판
        (usage = 이용 확인 상태(권리) · usage_type = 데이터 활용(어디에 쓰였는지, 2026-12-20))
    GET /api/v1/crawler/posts/{id}                  게시글 상세(원문·권리 근거·뽑은 문장)

보안:
    - 인증 필수, 「연동 상태」와 같은 권한(운영은 OPS_USERNAMES 계정·서비스 키만).
    - MySQL 저장소에서만 동작(수집 기록의 원본). 메모리 저장소면 503 과 안내 문구.
    - 응답에는 비밀값을 넣지 않고, 링크는 https 주소만 내보냅니다.
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status

from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.core.security import CurrentPrincipal, can_check_integrations
from app.routers.deps import get_container
from app.schemas.crawler_dashboard import CrawlerDashboard as DashboardOut
from app.schemas.crawler_dashboard import PostDetail, PostPage
from app.services.container import Container
from app.services.crawler_dashboard import CrawlerDashboard

router = APIRouter(prefix="/api/v1/crawler", tags=["crawler"])
EARLIEST = date(2020, 1, 1)


def _dashboard(principal: CurrentPrincipal, c: Container) -> CrawlerDashboard:
    """권한·저장소 확인 후 집계기."""
    if not can_check_integrations(principal, c.settings):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "웹크롤러 수집 조회는 운영 계정만 볼 수 있어요.")
    if c.store.backend != "mysql":
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "웹크롤러 수집 기록은 MySQL 에 있어요(USE_MYSQL=true 로 서버를 켜 주세요).")
    from app.services.crawl_scheduler import resolve_timezone

    return CrawlerDashboard(c.store.pool, resolve_timezone(c.settings.crawl_timezone), c.settings.quote_pool)  # type: ignore[attr-defined]


@router.get("/dashboard", response_model=DashboardOut, summary="웹크롤러 수집 통계(DAY·MONTH·YEAR·최근 12개월)")
@limiter.limit(get_settings().rate_limit_crawler)
async def crawler_dashboard(
    request: Request,
    principal: CurrentPrincipal,
    c: Annotated[Container, Depends(get_container)],
    on: Annotated[date | None, Query(alias="date", description="조회 날짜(기본: 오늘, CRAWL_TIMEZONE 기준)")] = None,
) -> DashboardOut:
    """파이 차트·선 그래프·게시판 현황."""
    board = _dashboard(principal, c)
    day = on or board.today()
    if not EARLIEST <= day <= board.today():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"조회 날짜는 {EARLIEST.isoformat()}부터 오늘까지 고를 수 있어요.")
    return DashboardOut.model_validate(await asyncio.to_thread(board.summary, day))


@router.get("/posts", response_model=PostPage, summary="수집 완료 게시판")
@limiter.limit(get_settings().rate_limit_crawler)
async def crawler_posts(
    request: Request,
    principal: CurrentPrincipal,
    c: Annotated[Container, Depends(get_container)],
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=5, le=50)] = 15,
    q: Annotated[str | None, Query(max_length=60, description="제목·작가·작품 검색")] = None,
    language: Annotated[Literal["ko", "en", "zh"] | None, Query()] = None,
    origin: Annotated[Literal["discovered", "curated"] | None, Query()] = None,
    source_type: Annotated[Literal["literature", "speech", "interview", "publisher_intro", "institution_record"] | None,
                           Query(description="출처 유형")] = None,
    usage: Annotated[Literal["public_domain", "licensed", "political_speech", "needs_review"] | None,
                     Query(description="이용 확인 상태")] = None,
    usage_type: Annotated[Literal["quote_answer", "quote_pool", "quote_reference"] | None,
                          Query(description="데이터 활용(오늘의 문장 - AI 답변 · 추천 후보 · '참고')")] = None,
) -> PostPage:
    """최근 수집 순 목록."""
    board = _dashboard(principal, c)
    return PostPage.model_validate(await asyncio.to_thread(board.posts, page, size, q or None, language, origin,
                                                            source_type, usage, usage_type))


@router.get("/posts/{post_id}", response_model=PostDetail, summary="게시글 상세(원문)")
@limiter.limit(get_settings().rate_limit_crawler)
async def crawler_post(
    request: Request,
    principal: CurrentPrincipal,
    c: Annotated[Container, Depends(get_container)],
    post_id: Annotated[int, Path(ge=1)],
) -> PostDetail:
    """원문·권리 근거·뽑은 문장."""
    board = _dashboard(principal, c)
    detail = await asyncio.to_thread(board.post, post_id)
    if detail is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "게시글을 찾지 못했어요(아직 수집 전이거나 지워졌어요).")
    return PostDetail.model_validate(detail)
