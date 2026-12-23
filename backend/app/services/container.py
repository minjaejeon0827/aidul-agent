"""애플리케이션 의존성 컨테이너.

lifespan(서버 시작) 시 한 번만 무거운 객체(Kiwi, FAISS 인덱스, LangGraph, DB 풀)를 만들고
모든 요청이 재사용합니다(Part 4 Chapter 10 lifespan 패턴).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.config import Settings
from app.db.mysql import MySQLPool
from app.db.store import DataStore, MemoryStore, MySQLStore
from app.graphs.common import EventBus
from app.guards.factory import GuardFactory
from app.llm.factory import create_llm_provider
from app.openapi_clients.registry import OpenApiRegistry
from app.rag.embeddings import create_embedding_strategy
from app.rag.tokenizer import KoreanTokenizer
from app.services.demo_accounts import DemoAccountProvisioner
from app.services.drawing_service import DrawingService
from app.services.quote_service import QuoteService
from app.services.session_store import SessionStore, create_session_store
from app.tasks.jobs import JobRunner, create_job_runner
from app.voice.service import VoiceService

if TYPE_CHECKING:
    from app.public_data.service import PublicDataService
    from app.services.crawl_scheduler import CrawlScheduler

logger = logging.getLogger(__name__)


@dataclass
class Container:
    """요청 간 공유되는 서비스 묶음."""

    settings: Settings
    store: DataStore
    sessions: SessionStore
    quotes: QuoteService
    drawing: DrawingService
    jobs: JobRunner
    openapi: OpenApiRegistry
    events: EventBus
    voice: VoiceService
    crawler: CrawlScheduler | None = None  # 웹크롤러 자동 수집(lifespan 에서 켜고 끔)
    public_data: PublicDataService | None = None  # 공공 데이터 관문·'참고'(Open API 호출 기록·중복 검사 저장)


def create_store(settings: Settings) -> DataStore:
    """MySQL 사용 설정·연결 가능 여부에 따라 저장소를 고릅니다."""
    if settings.use_mysql:
        try:
            pool = MySQLPool.instance(settings)
            if pool.ping():
                pool.apply_schema()
                logger.info("데이터 저장소: MySQL (%s)", settings.mysql_database)
                return MySQLStore(pool)
        except Exception:
            logger.exception("MySQL 초기화 실패")
        if settings.is_production:
            raise RuntimeError("운영 환경에서 MySQL 연결은 필수입니다.")
        logger.warning("MySQL 미연결 — 메모리 저장소로 실행합니다(개발 전용).")
    return MemoryStore()


async def build_container(settings: Settings) -> Container:
    """모든 서비스를 조립합니다.

    Args:
        settings: 설정.

    Returns:
        Container.
    """
    KoreanTokenizer.instance()  # 예열
    store = create_store(settings)
    # 데모 계정(demo·demo1~3 …): 설정(.env / Secret Manager)을 원본으로 users 표에 맞춤. 실패해도 서버는 뜹니다.
    await asyncio.to_thread(DemoAccountProvisioner(settings).sync, store)
    events = EventBus()

    def _persist_guard_event(event: dict) -> None:
        """가드 이벤트를 비동기로 감사 로그에 저장(이벤트 루프를 막지 않음)."""
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, store.add_guard_event, event)
        except RuntimeError:
            store.add_guard_event(event)

    events.subscribe("guard", _persist_guard_event)
    events.subscribe("guard", lambda e: logger.info("가드 이벤트 graph=%s guard=%s verdict=%s category=%s",
                                                     e.get("graph"), e.get("guard"), e.get("verdict"), e.get("category")))
    llm = create_llm_provider(settings)
    embedder = create_embedding_strategy(settings)
    guards = GuardFactory(settings)
    quotes = QuoteService(settings, store, llm, embedder, guards, events)
    sessions = await create_session_store(settings.redis_url, settings.env)
    drawing = DrawingService(settings, store, sessions, llm, guards, events)
    jobs = create_job_runner(settings, store)
    openapi = OpenApiRegistry(settings)
    public_data = build_public_data(settings, store, openapi, quotes, guards)
    return Container(settings, store, sessions, quotes, drawing, jobs, openapi, events,
                     VoiceService(settings, store, events), public_data=public_data)


def build_public_data(settings: Settings, store: DataStore, openapi: OpenApiRegistry, quotes: QuoteService,
                      guards: GuardFactory) -> PublicDataService | None:
    """공공 데이터 관문·'참고' 서비스(MySQL 이면 호출 기록·항목 저장, 아니면 호출만). 실패해도 서버는 뜹니다."""
    try:
        from app.public_data.gateway import build_gateway
        from app.public_data.service import PublicDataService

        pool = getattr(store, "pool", None) if getattr(store, "backend", "") == "mysql" else None
        gateway = build_gateway(settings, openapi, pool)
        logger.info("공공 데이터 관문: %s", "MySQL 기록·저장" if gateway.persistent else "기록 없이 호출만(메모리 저장소)")
        return PublicDataService(settings, gateway, store, quotes, guards.drawing_hint_chain(),
                                 KoreanTokenizer.instance())
    except Exception:
        logger.exception("공공 데이터 서비스 준비 실패 — '참고'·공공 데이터 탭 없이 실행합니다")
        return None
