"""아이들 에이전트 FastAPI 애플리케이션 진입점.

실행:
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2

미들웨어 순서(바깥 → 안쪽):
    RequestContext → TrustedHost → CORS → BodySizeLimit → SecurityHeaders → SlowAPI → 라우터
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from slowapi.middleware import SlowAPIMiddleware

from app.core.config import Settings, get_settings
from app.core.errors import register_exception_handlers
from app.core.logging_config import setup_logging
from app.core.middleware import BodySizeLimitMiddleware, RequestContextMiddleware, SecurityHeadersMiddleware
from app.core.rate_limit import limiter
from app.routers import auth, crawler_dashboard, drawing, health, integrations, jobs, openapi_proxy, public_data, quotes, voice
from app.services.container import build_container

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """서버 시작 시 무거운 리소스를 한 번만 만들고, 종료 시 정리합니다.

    웹크롤러 자동 수집 스케줄러도 여기서 켜고(서버가 뜨면 개발자 명령 없이 동작) 종료 때 먼저 멈춥니다.
    """
    settings: Settings = app.state.settings
    scheduler = None
    try:
        app.state.container = await build_container(settings)
        logger.info("아이들 에이전트 준비 완료 llm=%s store=%s", app.state.container.quotes.llm.name,
                    app.state.container.store.backend)
        try:
            from app.services.crawl_scheduler import create_crawl_scheduler

            scheduler = create_crawl_scheduler(settings, app.state.container.store)
            app.state.container.crawler = scheduler
            await scheduler.start()
        except Exception:  # noqa: BLE001 — 수집 스케줄러 문제로 웹 서비스가 못 뜨면 안 됨
            logger.exception("웹크롤러 자동 수집 시작 실패 — 웹 서비스는 그대로 실행합니다")
        yield
    finally:
        if scheduler is not None:
            try:
                await scheduler.stop()  # 돌던 수집기는 모은 결과를 저장하고 브라우저를 닫은 뒤 끝남
            except Exception:
                logger.exception("웹크롤러 자동 수집 종료 실패")
        try:
            from app.db.mysql import MySQLPool

            MySQLPool.reset()
        except Exception:
            logger.exception("종료 정리 실패")
        logger.info("아이들 에이전트 종료")


def create_app(settings: Settings | None = None) -> FastAPI:
    """앱 팩토리.

    Args:
        settings: 테스트에서 주입할 설정(없으면 환경변수).

    Returns:
        FastAPI 인스턴스.
    """
    settings = settings or get_settings()
    setup_logging(settings.log_level, settings.log_json)
    docs = not settings.is_production  # 운영에서는 Swagger/ReDoc 비활성화
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="청소년 상황 맞춤 문구 추천(오늘의 문장)과 아이 그림 맞히기 놀이(무슨 그림일까?) API",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.limiter = limiter

    # 미들웨어는 나중에 추가한 것이 바깥쪽입니다.
    app.add_middleware(SlowAPIMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, is_production=settings.is_production)
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes,
                       path_limits={"/api/v1/drawing/sessions": settings.drawing_max_bytes + 64 * 1024})
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "Authorization", "X-API-Key", "X-Request-ID"],
        max_age=600,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts_list)
    app.add_middleware(RequestContextMiddleware)

    register_exception_handlers(app)
    for module in (health, auth, quotes, drawing, jobs, openapi_proxy, integrations, crawler_dashboard, public_data,
                   voice):
        app.include_router(module.router)

    _mount_frontend(app, settings)
    return app


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    """빌드된 React SPA(frontend/dist → backend/static)를 같은 출처로 서빙합니다."""
    index = settings.static_dir / "index.html"
    if not index.is_file():
        logger.info("정적 프론트엔드 없음(개발 모드: Vite dev 서버 사용)")
        return
    assets = settings.static_dir / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")
    samples = settings.static_dir / "samples"
    if samples.is_dir():
        app.mount("/samples", StaticFiles(directory=samples), name="samples")

    @app.get("/", include_in_schema=False)
    async def spa_index() -> FileResponse:
        return FileResponse(index)


app = create_app()
