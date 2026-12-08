"""「연동 상태」 점검 라우터.

React 화면의 「연동 상태」 탭에서 버튼 하나로 FastAPI·MySQL·Redis·Celery·공공 Open API 인증키를 점검합니다.

보안:
    - 인증 필수. 운영 환경에서는 서비스 API 키 또는 ``OPS_USERNAMES`` 계정만 허용합니다.
    - Open API 를 실제로 부르므로 속도 제한을 따로 둡니다(기본 분당 6회).
    - 응답에는 비밀값(키·비밀번호·접속 URL)을 넣지 않습니다.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.core.security import CurrentPrincipal, can_check_integrations
from app.routers.deps import get_container
from app.schemas.integrations import IntegrationReport
from app.services.container import Container
from app.services.integration_check import IntegrationChecker

router = APIRouter(prefix="/api/v1/integrations", tags=["integrations"])


@router.get("/status", response_model=IntegrationReport, summary="연동 상태 점검(FastAPI·MySQL·Redis·Celery·MCP Server·Crawler·Open API 키)")
@limiter.limit(get_settings().rate_limit_integrations)
async def integration_status(
    request: Request,
    principal: CurrentPrincipal,
    c: Annotated[Container, Depends(get_container)],
    probe_openapi: Annotated[bool, Query(description="true 면 Open API 를 소스마다 1건씩 실제로 호출(최대 약 10초)")] = True,
) -> IntegrationReport:
    """구성 요소별 상태와 고치는 방법을 돌려줍니다."""
    if not can_check_integrations(principal, c.settings):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "연동 상태는 운영 계정만 볼 수 있어요.")
    return await IntegrationChecker(c).run(probe_openapi)
