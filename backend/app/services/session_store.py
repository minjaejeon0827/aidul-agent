"""그림 놀이 세션 저장소(이미지 비영구 보관).

- Redis 가 있으면 TTL(기본 30분)로 저장 → 여러 Cloud Run 인스턴스에서 같은 세션을 이어갈 수 있습니다.
- Redis 가 없으면 프로세스 메모리 TTL 저장소(단일 인스턴스·개발용).
- 업로드 이미지는 **디스크·DB 에 저장하지 않습니다**(PROJECT: 기본적으로 영구 저장하지 않음).
  세션 종료·새 그림 업로드·TTL 만료 시 즉시 삭제됩니다.

디자인 패턴:
    - 프록시(Proxy): ``SessionStore`` 가 실제 저장소(Redis/메모리) 접근을 대리하며 TTL·직렬화를 책임집니다.

동시성(시큐어코딩 가이드 '경쟁조건: 검사 시점과 사용 시점'):
    - 같은 세션에 두 요청이 겹치면(버튼 두 번 누름·여러 탭) 둘 다 옛 상태를 읽고 추측 횟수가 꼬입니다.
      ``lock()`` 으로 세션마다 한 번에 한 요청만 처리하고, 이미 처리 중이면 기다리지 않고 ``SessionBusy``(409).
    - Redis 는 ``SET NX PX`` + 내 토큰일 때만 지우는 Lua 로 서버 여러 대에서도 안전합니다(잠금은 자동 만료).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)


class SessionBusy(RuntimeError):
    """같은 세션을 다른 요청이 처리 중."""


RELEASE_LUA = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"


class SessionStore(ABC):
    """세션 저장소 인터페이스."""

    backend = "base"

    @abstractmethod
    def lock(self, session_id: str, ttl_s: float) -> Any:
        """세션 잠금(async context manager). 이미 잠겨 있으면 ``SessionBusy``."""

    @abstractmethod
    async def drop_image(self, session_id: str) -> None:
        """이미지만 지웁니다(정답을 이은 뒤 — 대화 상태는 마무리까지 남김)."""

    @abstractmethod
    async def save(self, session_id: str, state: dict, image_png: bytes | None, ttl_s: int) -> None: ...
    @abstractmethod
    async def load(self, session_id: str) -> tuple[dict | None, bytes | None]: ...
    @abstractmethod
    async def delete(self, session_id: str) -> None: ...

    async def ping(self) -> bool:
        """저장소가 지금 응답하는지(메모리 저장소는 항상 True)."""
        return True


class MemorySessionStore(SessionStore):
    """메모리 TTL 저장소."""

    backend = "memory"

    def __init__(self) -> None:
        self._data: dict[str, tuple[float, dict, bytes | None]] = {}
        self._lock = asyncio.Lock()
        self._session_locks: set[str] = set()

    @asynccontextmanager
    async def lock(self, session_id: str, ttl_s: float) -> AsyncIterator[None]:
        """세션 잠금(한 프로세스 안)."""
        if session_id in self._session_locks:
            raise SessionBusy(session_id)
        self._session_locks.add(session_id)
        try:
            yield
        finally:
            self._session_locks.discard(session_id)

    async def drop_image(self, session_id: str) -> None:
        async with self._lock:
            item = self._data.get(session_id)
            if item:
                self._data[session_id] = (item[0], item[1], None)

    async def save(self, session_id: str, state: dict, image_png: bytes | None, ttl_s: int) -> None:
        async with self._lock:
            previous = self._data.get(session_id)
            image = image_png if image_png is not None else (previous[2] if previous else None)
            self._data[session_id] = (time.monotonic() + ttl_s, json.loads(json.dumps(state)), image)
            self._purge_expired()

    async def load(self, session_id: str) -> tuple[dict | None, bytes | None]:
        async with self._lock:
            item = self._data.get(session_id)
            if not item or item[0] < time.monotonic():
                self._data.pop(session_id, None)
                return None, None
            return dict(item[1]), item[2]

    async def delete(self, session_id: str) -> None:
        async with self._lock:
            self._data.pop(session_id, None)

    def _purge_expired(self) -> None:
        now = time.monotonic()
        for key in [k for k, v in self._data.items() if v[0] < now]:
            self._data.pop(key, None)

    def __len__(self) -> int:
        return len(self._data)


class RedisSessionStore(SessionStore):
    """Redis TTL 저장소(redis.asyncio)."""

    backend = "redis"

    def __init__(self, url: str) -> None:
        import redis.asyncio as aioredis

        self._redis: Any = aioredis.from_url(url, socket_connect_timeout=1, socket_timeout=2)

    async def save(self, session_id: str, state: dict, image_png: bytes | None, ttl_s: int) -> None:
        try:
            pipe = self._redis.pipeline()
            pipe.set(f"drawing:{session_id}:state", json.dumps(state, ensure_ascii=False), ex=ttl_s)
            if image_png is not None:
                pipe.set(f"drawing:{session_id}:img", image_png, ex=ttl_s)
            else:
                pipe.expire(f"drawing:{session_id}:img", ttl_s)
            await pipe.execute()
        except Exception:
            logger.exception("Redis 세션 저장 실패")
            raise

    async def load(self, session_id: str) -> tuple[dict | None, bytes | None]:
        try:
            state_raw, image = await self._redis.mget(f"drawing:{session_id}:state", f"drawing:{session_id}:img")
            return (json.loads(state_raw) if state_raw else None), image
        except Exception:
            logger.exception("Redis 세션 조회 실패")
            raise

    async def delete(self, session_id: str) -> None:
        try:
            await self._redis.delete(f"drawing:{session_id}:state", f"drawing:{session_id}:img")
        except Exception:
            logger.exception("Redis 세션 삭제 실패")

    async def drop_image(self, session_id: str) -> None:
        try:
            await self._redis.delete(f"drawing:{session_id}:img")
        except Exception:
            logger.exception("Redis 그림 삭제 실패")
            raise

    @asynccontextmanager
    async def lock(self, session_id: str, ttl_s: float) -> AsyncIterator[None]:
        """세션 잠금(서버 여러 대). 잠금은 ttl_s 뒤 자동으로 풀려 프로세스가 죽어도 남지 않습니다."""
        key, token = f"drawing:{session_id}:lock", secrets.token_hex(8)
        try:
            acquired = await self._redis.set(key, token, nx=True, px=int(ttl_s * 1000))
        except Exception:
            logger.exception("Redis 세션 잠금 실패")
            raise
        if not acquired:
            raise SessionBusy(session_id)
        try:
            yield
        finally:
            try:
                await self._redis.eval(RELEASE_LUA, 1, key, token)
            except Exception:
                logger.warning("Redis 세션 잠금 해제 실패(자동 만료됨)", exc_info=True)

    async def ping(self) -> bool:
        """Redis PING(연동 상태 점검용). 실패는 False 로 돌려줍니다."""
        try:
            return bool(await self._redis.ping())
        except Exception:
            logger.warning("Redis PING 실패")
            return False


async def create_session_store(redis_url: str | None, env: str) -> SessionStore:
    """Redis 연결이 되면 Redis, 아니면 메모리 저장소를 반환합니다."""
    if redis_url and env != "test":
        store = RedisSessionStore(redis_url)
        try:
            await store._redis.ping()
            logger.info("그림 세션 저장소: Redis")
            return store
        except Exception:
            logger.warning("Redis 미연결 — 그림 세션을 메모리에 보관합니다(단일 인스턴스 한정).")
    return MemorySessionStore()
