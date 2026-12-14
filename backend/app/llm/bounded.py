"""동시 호출 제한 프록시(Proxy + Bulkhead) — 많은 아이가 한꺼번에 놀 때 비전 LLM 호출을 묶어 둡니다.

왜:
    - 그림 한 장 추측은 비전 호출 1번(2~6초)입니다. 사용자가 몰리면 OpenAI 분당 한도·비용이 먼저 터지고,
      한도 초과 오류가 쌓이면 모든 아이가 오래 기다립니다.
    - 프로세스마다 동시 호출 수를 정하고(``DRAWING_LLM_CONCURRENCY``), 자리가 ``DRAWING_LLM_WAIT_S`` 안에
      나지 않으면 기다리지 않고 ``LLMBusy`` 를 던집니다 → 대화 그래프가 오프라인 규칙 엔진으로 바로 대신 말합니다
      (아이는 기다리지 않고, 말 품질만 잠깐 낮아짐). 서버 수 × 동시 수 = 전체 상한이라 계산하기 쉽습니다.

인터페이스는 ``LLMProvider`` 그대로라 그래프·서비스는 이 프록시를 모릅니다.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

from app.llm.base import (
    ConnectContext,
    GuessContext,
    LLMProvider,
    ReflectContext,
    SelectionContext,
)
from app.schemas.drawing import LLMConnection, LLMGuess, LLMReflection
from app.schemas.quotes import LLMSelection

logger = logging.getLogger(__name__)
T = TypeVar("T")


class LLMBusy(RuntimeError):
    """동시 호출 자리가 제때 나지 않음(대신 말하기로 넘어감)."""


class BoundedProvider(LLMProvider):
    """동시 호출 수를 제한하는 LLM 공급자 프록시."""

    def __init__(self, inner: LLMProvider, concurrency: int, wait_s: float) -> None:
        """내부 공급자·동시 호출 수·자리 대기 시간."""
        self.inner = inner
        self.name = inner.name
        self.wait_s = max(0.0, wait_s)
        self._slots = asyncio.Semaphore(max(1, concurrency))
        self.rejected = 0

    async def _bounded(self, call: Callable[[], Awaitable[T]]) -> T:
        """자리를 얻어 호출하고, 끝나면 반드시 자리를 돌려줍니다."""
        try:
            await asyncio.wait_for(self._slots.acquire(), timeout=self.wait_s)
        except TimeoutError as exc:
            self.rejected += 1
            logger.warning("비전 LLM 동시 호출이 가득 참 — 규칙 엔진으로 대신(누적 %d회)", self.rejected)
            raise LLMBusy("LLM busy") from exc
        try:
            return await call()
        finally:
            self._slots.release()

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:
        """(그림 놀이 전용 프록시지만 인터페이스를 맞추려 그대로 위임)."""
        return await self._bounded(lambda: self.inner.select_quote(ctx))

    async def guess_drawing(self, ctx: GuessContext) -> LLMGuess:
        """추측."""
        return await self._bounded(lambda: self.inner.guess_drawing(ctx))

    async def connect_answer(self, ctx: ConnectContext) -> LLMConnection:
        """정답 연결."""
        return await self._bounded(lambda: self.inner.connect_answer(ctx))

    async def reflect_reply(self, ctx: ReflectContext) -> LLMReflection:
        """마무리 반응."""
        return await self._bounded(lambda: self.inner.reflect_reply(ctx))
