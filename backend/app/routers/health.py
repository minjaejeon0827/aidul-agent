"""헬스체크 라우터(인증 없음, 민감 정보 미노출).

주소가 두 개인 이유(2026-12-18 오후):
    - ``/healthz``: 컨테이너 안·내 PC·Docker Compose(이미지 HEALTHCHECK, compose.sh, Vite 프록시)에서 쓰던 주소. 그대로 둡니다.
    - ``/health``: GCP Cloud Run 공개 주소(…run.app)에서 쓰는 주소. Cloud Run 은 'z 로 끝나는 주소' 일부를 예약해 두어
      ``/healthz`` 요청은 Google 프런트엔드가 404 로 답하고 컨테이너에 닿지 않습니다(Cloud Run 공식 문서 '알려진 문제 —
      예약된 URL 경로'). 그래서 배포 스크립트(deploy.sh egress·status·deploy, verify_login.py)는 ``/health`` 로 확인합니다.
      두 주소는 같은 함수라 응답이 똑같습니다.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends

from app.routers.deps import get_container
from app.schemas.common import HealthResponse
from app.services.container import Container

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="헬스체크(GCP Cloud Run 공개 주소용)")
@router.get("/healthz", response_model=HealthResponse, summary="헬스체크")
async def healthz(c: Annotated[Container, Depends(get_container)]) -> HealthResponse:
    """상태값과 배포 확인에 꼭 필요한 저장소 종류만 공개합니다.

    E2E 2차(2026-12-22): 로그인 없이 열리는 주소가 모델 이름·추천 문구 수·작업 실행기까지 보여 줬음 →
    llm_engine·quotes_servable·job_runner 는 뺐습니다(로그인한 운영자는 「연동 상태」 탭에서 봄).
    store·session_store 는 남깁니다: deploy/gcp/deploy.sh 의 service_health 가 'mysql·redis 로 켜졌는지'를
    이 두 값으로 확인합니다(빼면 배포 확인이 실패해 egress 되돌리기가 일어남 — 2026-12-18 장애와 같은 모양).

    Args:
        c: 앱 컨테이너(저장소·세션).

    Returns:
        HealthResponse: status(ok|degraded)·버전·저장소 종류 2개(비밀값·주소 없음).
    """
    db_ok = True
    try:
        if c.store.backend == "mysql":
            db_ok = await c.store.arun("counts") is not None
    except Exception:
        logger.exception("헬스체크: DB 확인 중 오류")  # 원래 동작(오류 응답)은 그대로 — 기록만 더함
        raise
    finally:
        logger.debug("헬스체크 store=%s db_ok=%s", c.store.backend, db_ok)
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        version=c.settings.app_version,
        components={"store": c.store.backend, "session_store": c.sessions.backend},
    )
