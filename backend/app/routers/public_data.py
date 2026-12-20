"""공공 데이터 라우터 — 「공공 데이터」 탭(운영) + 화면 '참고'(사용자).

운영(「연동 상태」·「웹크롤러」와 같은 권한, MySQL 필수):
    GET  /api/v1/public-data/dashboard?date=YYYY-MM-DD      DAY·MONTH·YEAR 원그래프, 12개월 선그래프, 저장·상한 현황
    GET  /api/v1/public-data/items?page=&size=&q=&group=&source=   저장된 항목 게시판
    GET  /api/v1/public-data/items/{id}                     항목 원본(사이드 서랍)
사용자(로그인):
    GET  /api/v1/public-data/references/recommendation/{rec_id}   오늘의 문장 '참고'
    POST /api/v1/public-data/references/drawing                   무슨 그림일까? '참고'(단어는 저장·외부 전송 안 함)
    GET  /api/v1/public-data/youth-centers?region=서울            지역 청소년상담복지센터

경로를 /api/v1/openapi 아래에 두지 않은 까닭: 기존 프록시 ``/api/v1/openapi/{source}``(소스 이름 패턴)와 겹치지 않게.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status

from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.core.security import CurrentPrincipal, can_check_integrations
from app.public_data import catalog
from app.public_data.dashboard import PublicDataDashboard
from app.routers.deps import get_container
from app.schemas.public_data import (
    DrawingReferenceRequest,
    ItemDetail,
    ItemPage,
    ReferenceList,
    YouthCenterList,
)
from app.schemas.public_data import PublicDataDashboard as DashboardOut
from app.services.container import Container

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/public-data", tags=["public-data"])
Dep = Annotated[Container, Depends(get_container)]
EARLIEST = date(2020, 1, 1)
Group = Literal["youth", "life", "books", "speech"]
UsageType = Literal["quote_answer", "quote_pool", "quote_reference", "drawing_reference", "crawler_discovery",
                    "integration", "proxy", "agent", "warmup"]


def _dashboard(principal: CurrentPrincipal, c: Container) -> PublicDataDashboard:
    """권한·저장소 확인 후 집계기."""
    if not can_check_integrations(principal, c.settings):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "공공 데이터 수집 조회는 운영 계정만 볼 수 있어요.")
    if c.store.backend != "mysql":
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "공공 데이터 수집 기록은 MySQL 에 있어요(USE_MYSQL=true 로 서버를 켜 주세요).")
    from app.services.crawl_scheduler import resolve_timezone

    configured = {s: bool(cl.api_key) for s, cl in c.openapi.clients.items()}
    limits = c.public_data.gateway.limits if c.public_data else None
    return PublicDataDashboard(c.store.pool, resolve_timezone(c.settings.crawl_timezone),  # type: ignore[attr-defined]
                               configured, limits)


def _service(c: Container):  # type: ignore[no-untyped-def]
    """'참고' 서비스(없으면 503)."""
    if c.public_data is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "공공 데이터 '참고'가 아직 준비되지 않았어요.")
    return c.public_data


@router.get("/dashboard", response_model=DashboardOut, summary="공공 데이터 수집 통계(DAY·MONTH·YEAR·최근 12개월)")
@limiter.limit(get_settings().rate_limit_public_data)
async def dashboard(
    request: Request,
    principal: CurrentPrincipal,
    c: Dep,
    on: Annotated[date | None, Query(alias="date", description="조회 날짜(기본: 오늘, CRAWL_TIMEZONE 기준)")] = None,
) -> DashboardOut:
    """원그래프·선그래프·저장 현황·오늘 상한."""
    board = _dashboard(principal, c)
    day = on or board.today()
    if not EARLIEST <= day <= board.today():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            f"조회 날짜는 {EARLIEST.isoformat()}부터 오늘까지 고를 수 있어요.")
    return DashboardOut.model_validate(await asyncio.to_thread(board.summary, day))


@router.get("/items", response_model=ItemPage, summary="저장된 공공 데이터 게시판")
@limiter.limit(get_settings().rate_limit_public_data)
async def items(
    request: Request,
    principal: CurrentPrincipal,
    c: Dep,
    page: Annotated[int, Query(ge=1, le=10_000)] = 1,
    size: Annotated[int, Query(ge=5, le=50)] = 15,
    q: Annotated[str | None, Query(max_length=60, description="제목 검색")] = None,
    group: Annotated[Group | None, Query(description="API 묶음")] = None,
    source: Annotated[str | None, Query(pattern=r"^[a-z0-9_]{3,30}$", description="API 종류")] = None,
    usage_type: Annotated[UsageType | None, Query(description="데이터 활용(2026-12-20, 「웹크롤러」 게시판과 같은 코드)")] = None,
) -> ItemPage:
    """최근 처음 받은 순."""
    board = _dashboard(principal, c)
    if source and source not in catalog.SOURCES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "알 수 없는 Open API 종류예요.")
    return ItemPage.model_validate(await asyncio.to_thread(board.items, page, size, q, group, source, usage_type))


@router.get("/items/{item_id}", response_model=ItemDetail, summary="저장된 항목 원본")
@limiter.limit(get_settings().rate_limit_public_data)
async def item(request: Request, principal: CurrentPrincipal, c: Dep,
               item_id: Annotated[int, Path(ge=1, le=2**63 - 1)]) -> ItemDetail:
    """원본 필드·출처·이용 조건."""
    board = _dashboard(principal, c)
    found = await asyncio.to_thread(board.item, item_id)
    if not found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "항목을 찾을 수 없어요.")
    return ItemDetail.model_validate(found)


@router.get("/references/recommendation/{recommendation_id}", response_model=ReferenceList,
            summary="오늘의 문장 '참고'(공공 데이터)")
@limiter.limit(get_settings().rate_limit_references)
async def recommendation_references(
    request: Request, principal: CurrentPrincipal, c: Dep,
    recommendation_id: str = Path(pattern=r"^rec_[a-f0-9]{16}$"),
) -> ReferenceList:
    """저장된 추천을 다시 읽어 '참고' 카드(추천 결과는 바꾸지 않음)."""
    return ReferenceList.model_validate(await _service(c).for_recommendation(recommendation_id))


@router.post("/references/drawing", response_model=ReferenceList, summary="무슨 그림일까? '참고'(공공 데이터)")
@limiter.limit(get_settings().rate_limit_references)
async def drawing_references(request: Request, body: DrawingReferenceRequest, principal: CurrentPrincipal,
                             c: Dep) -> ReferenceList:
    """정답·추측 단어 → 서버에 저장된 주니어 직업 목록과 비교(단어는 외부로 보내지 않음)."""
    return ReferenceList.model_validate(await _service(c).for_drawing(body.words))


@router.get("/youth-centers", response_model=YouthCenterList, summary="지역 청소년상담복지센터(공공 데이터)")
@limiter.limit(get_settings().rate_limit_references)
async def youth_centers(request: Request, principal: CurrentPrincipal, c: Dep,
                        region: Annotated[str, Query(min_length=2, max_length=4)]) -> YouthCenterList:
    """고른 시·도의 센터 목록."""
    return YouthCenterList.model_validate(await _service(c).youth_centers(region))
