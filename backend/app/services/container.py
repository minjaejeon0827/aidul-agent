"""애플리케이션 의존성 컨테이너.

lifespan(서버 시작) 시 한 번만 무거운 객체(Kiwi, FAISS 인덱스, LangGraph, DB 풀)를 만들고
모든 요청이 재사용합니다(Part 4 Chapter 10 lifespan 패턴).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.config import Settings
from app.core.security import hash_password
from app.db.mysql import MySQLPool
from app.db.store import DataStore, MemoryStore, MySQLStore
from app.graphs.common import EventBus
from app.guards.factory import GuardFactory
from app.llm.factory import create_llm_provider
from app.openapi_clients.registry import OpenApiRegistry
from app.rag.embeddings import create_embedding_strategy
from app.rag.tokenizer import KoreanTokenizer
from app.services.drawing_service import DrawingService
from app.services.quote_service import QuoteService
from app.services.session_store import SessionStore, create_session_store
from app.tasks.jobs import JobRunner, create_job_runner

if TYPE_CHECKING:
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
    crawler: CrawlScheduler | None = None  # 웹크롤러 자동 수집(lifespan 에서 켜고 끔)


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
    if settings.demo_password.get_secret_value():
        try:
            store.upsert_user(settings.demo_username, hash_password(settings.demo_password.get_secret_value()))
        except Exception:
            logger.exception("데모 계정 준비 실패")
    events = EventBus()

    import asyncio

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
    return Container(settings, store, sessions, quotes, drawing, jobs, openapi, events)
