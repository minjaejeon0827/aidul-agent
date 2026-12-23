"""OpenAI Realtime WebSocket 어댑터 — 연결·보내기·받기와 오류 분류만 맡습니다.

SDK 대신 ``websockets`` 를 바로 쓰는 이유:
    openai 3.61 의 ``openai[realtime]`` 은 ``websockets<17`` 을 요구하는데, 이 프로젝트는 uvicorn[standard] 로 17.x 를
    이미 씁니다. 버전을 낮추면 웹 서버 전체가 영향을 받으므로(범위 밖) 같은 프로토콜을 얇은 어댑터로 직접 씁니다.
    이벤트 모양은 공식 문서(realtime-transcription, realtime-conversations)와 SDK 타입 정의를 따릅니다.

디자인 패턴:
    - 어댑터(Adapter): 외부 프로토콜(이벤트 JSON·HTTP 거절 코드)을 앱의 말(``send``·``recv``·``RealtimeError.code``)로 바꿉니다.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.core.config import Settings

logger = logging.getLogger(__name__)
# websockets 는 DEBUG 에서 요청 헤더(Authorization 의 키)까지 적으므로 LOG_LEVEL=DEBUG 여도 경고부터만 남깁니다
_ws_logger = logging.getLogger("aidul.voice.ws")
_ws_logger.setLevel(logging.WARNING)

PCM_FORMAT = {"type": "audio/pcm", "rate": 24000}
SAMPLE_RATE = 24000
BYTES_PER_SECOND = SAMPLE_RATE * 2  # PCM16 모노
BYTES_PER_MS = BYTES_PER_SECOND // 1000

USER_MESSAGES = {
    "UPSTREAM_AUTH": "음성 기능 설정에 문제가 있어요. 담당자에게 알려 주세요. 지금은 글로 적어 주세요.",
    "UPSTREAM_QUOTA": "지금 음성 기능을 쓰는 사람이 많아요. 잠시 뒤에 다시 하거나 글로 적어 주세요.",
    "UPSTREAM_TIMEOUT": "음성 서버가 늦게 대답해요. 다시 눌러 보거나 글로 적어 주세요.",
    "UPSTREAM_DOWN": "음성 서버에 연결하지 못했어요. 다시 눌러 보거나 글로 적어 주세요.",
}


class RealtimeError(RuntimeError):
    """음성 서버 오류(사용자에게 보여 줄 문장은 :data:`USER_MESSAGES`)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail

    @property
    def message(self) -> str:
        """화면용 문장(내부 정보 없음)."""
        return USER_MESSAGES.get(self.code, USER_MESSAGES["UPSTREAM_DOWN"])


def realtime_url(settings: Settings, query: str) -> str:
    """``OPENAI_BASE_URL`` 을 WebSocket 주소로 바꿉니다(기본 wss://api.openai.com/v1/realtime)."""
    base = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    scheme, _, rest = base.partition("://")
    return f"{'ws' if scheme == 'http' else 'wss'}://{rest}/realtime?{query}"


def error_code(event: dict[str, Any]) -> str:
    """서버 ``error`` 이벤트 → 우리 코드."""
    err = event.get("error") or {}
    text = f"{err.get('type')} {err.get('code')}".lower()
    if "auth" in text or "api_key" in text or "permission" in text:
        return "UPSTREAM_AUTH"
    if "rate_limit" in text or "quota" in text or "insufficient" in text:
        return "UPSTREAM_QUOTA"
    return "UPSTREAM_REJECTED"


class RealtimeSocket:
    """OpenAI Realtime 연결 하나."""

    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws

    @classmethod
    async def open(cls, settings: Settings, query: str, safety_id: str) -> RealtimeSocket:
        """연결하고 ``session.created`` 까지 기다립니다.

        Args:
            settings: 설정(키·기준 주소·제한 시간).
            query: ``intent=transcription`` 또는 ``model=…``.
            safety_id: 사용자 구분용 해시(``OpenAI-Safety-Identifier`` — 아이디 원문은 보내지 않음).

        Raises:
            RealtimeError: 인증·한도·시간 초과·연결 실패.
        """
        ws: ClientConnection | None = None
        try:
            ws = await connect(
                realtime_url(settings, query),
                additional_headers={"Authorization": f"Bearer {settings.openai_api_key.get_secret_value()}",
                                    "OpenAI-Safety-Identifier": safety_id},
                open_timeout=settings.voice_connect_timeout_s, close_timeout=1, max_size=4 * 1024 * 1024,
                ping_interval=20, logger=_ws_logger)
            socket = cls(ws)
            await socket.expect("session.created", settings.voice_connect_timeout_s)
            return socket
        except InvalidStatus as exc:
            status = exc.response.status_code
            code = "UPSTREAM_AUTH" if status in (401, 403) else "UPSTREAM_QUOTA" if status == 429 else "UPSTREAM_DOWN"
            logger.error("음성 서버 연결 거절 status=%s", status)
            raise RealtimeError(code, f"HTTP {status}") from exc
        except TimeoutError as exc:
            logger.error("음성 서버 연결 시간 초과")
            raise RealtimeError("UPSTREAM_TIMEOUT") from exc
        except RealtimeError:
            if ws is not None:
                await ws.close()
            raise
        except Exception as exc:  # DNS·프록시·TLS 등
            logger.exception("음성 서버 연결 실패")
            raise RealtimeError("UPSTREAM_DOWN", type(exc).__name__) from exc

    async def send(self, event: dict[str, Any]) -> None:
        """이벤트를 보냅니다.

        Raises:
            RealtimeError: 연결이 끊긴 경우.
        """
        try:
            await self._ws.send(json.dumps(event, ensure_ascii=False))
        except ConnectionClosed as exc:
            raise RealtimeError("UPSTREAM_DOWN", "closed") from exc

    async def recv(self) -> dict[str, Any]:
        """이벤트 하나를 받습니다.

        Raises:
            RealtimeError: 연결이 끊긴 경우.
        """
        try:
            raw = await self._ws.recv()
            event = json.loads(raw)
            return event if isinstance(event, dict) else {}
        except ConnectionClosed as exc:
            raise RealtimeError("UPSTREAM_DOWN", "closed") from exc
        except ValueError:
            logger.warning("음성 서버가 JSON 이 아닌 메시지를 보냄")
            return {}

    async def expect(self, event_type: str, timeout_s: float) -> dict[str, Any]:
        """원하는 이벤트가 올 때까지 기다립니다(그 전에 ``error`` 면 실패).

        Raises:
            RealtimeError: 오류 이벤트·시간 초과.
        """
        try:
            async with asyncio.timeout(timeout_s):
                while True:
                    event = await self.recv()
                    if event.get("type") == event_type:
                        return event
                    if event.get("type") == "error":
                        err = event.get("error") or {}
                        logger.warning("음성 서버 오류 code=%s param=%s", err.get("code"), err.get("param"))
                        raise RealtimeError(error_code(event), str(err.get("code")))
        except TimeoutError as exc:
            raise RealtimeError("UPSTREAM_TIMEOUT", event_type) from exc

    async def close(self) -> None:
        """연결을 닫습니다(실패해도 무시)."""
        try:
            await self._ws.close()
        except Exception:
            logger.debug("음성 서버 연결 닫기 실패", exc_info=True)
