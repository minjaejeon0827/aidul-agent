"""음성 라우터(2026-12-23).

    GET  /api/v1/voice/info           음성 기능을 쓸 수 있는지
    WS   /api/v1/voice/transcribe     받아쓰기(말하는 동안 글이 이어서 옴)
    POST /api/v1/voice/speech         AI 글 낭독(확인된 소리를 줄 단위 JSON 으로 이어서 보냄)

WebSocket 은 미들웨어(CORS·SlowAPI·본문 크기)가 보지 않으므로 여기서 직접 확인합니다:
    ① 출처(Origin) — 다른 사이트가 로그인한 사용자의 브라우저로 연결하지 못하게(CSWSH)
    ② 로그인 토큰 — 첫 메시지로 받음(5초 안에 오지 않으면 닫음). 주소·쿠키에 넣지 않음
    ③ 속도 제한 — SlowAPI 와 같은 저장소(Redis)를 써서 서버 여러 대가 함께 셈
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket
from fastapi.responses import StreamingResponse
from limits import parse
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app.core.config import Settings, get_settings
from app.core.errors import ServiceError
from app.core.logging_config import request_id_var
from app.core.rate_limit import limiter
from app.core.security import CurrentPrincipal, decode_access_token
from app.routers.deps import get_container
from app.schemas.voice import DictationStart, SpeechRequest, VoiceInfo
from app.services.container import Container
from app.voice.realtime import USER_MESSAGES, RealtimeError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/voice", tags=["voice"])
Dep = Annotated[Container, Depends(get_container)]
START_TIMEOUT_S = 5.0
MESSAGES = {**USER_MESSAGES, "BAD_AUDIO": "소리 형식이 올바르지 않아요. 화면을 새로 고쳐 주세요."}


@router.get("/info", response_model=VoiceInfo, summary="음성 기능 사용 가능 여부")
async def info(principal: CurrentPrincipal, c: Dep) -> VoiceInfo:
    """받아쓰기·음성 모드 버튼이 켜질 수 있는지 알려 줍니다(키 값은 없음)."""
    return VoiceInfo(**c.voice.info())


@router.post("/speech", summary="AI 글 낭독", response_class=StreamingResponse,
             responses={200: {"content": {"application/x-ndjson": {}}, "description": "줄마다 JSON 하나: audio(PCM16 24kHz "
                                                                                      "base64) … 마지막 done 또는 error"}})
@limiter.limit(get_settings().rate_limit_voice_speech)
async def speech(request: Request, body: SpeechRequest, principal: CurrentPrincipal, c: Dep) -> StreamingResponse:
    """추천·그림 놀이 응답에 들어 있던 ``speech_ticket`` 의 글을 읽습니다.

    첫 소리가 준비된 뒤 응답을 시작하므로, 시작 전 문제는 보통 오류(4xx·5xx)로, 읽는 도중 문제는 ``error`` 줄로 옵니다.
    """
    stream = c.voice.speak(body.ticket, principal.subject)
    try:
        first = await anext(stream)
    except StopAsyncIteration as exc:
        raise ServiceError(502, "SPEECH_EMPTY", "소리로 읽지 못했어요. 화면의 글을 봐 주세요.") from exc

    async def lines() -> AsyncIterator[bytes]:
        """소리 조각을 줄 단위 JSON 으로."""
        try:
            yield _line({"type": "audio", "pcm": base64.b64encode(first).decode("ascii")})
            async for chunk in stream:
                yield _line({"type": "audio", "pcm": base64.b64encode(chunk).decode("ascii")})
            yield _line({"type": "done"})
        except ServiceError as exc:
            yield _line({"type": "error", "code": exc.code, "message": exc.message})
        finally:
            await stream.aclose()

    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"X-Accel-Buffering": "no"})  # 중간 프록시가 모아 두지 않게


def _line(body: dict[str, Any]) -> bytes:
    """줄 단위 JSON 한 줄."""
    return (json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8")


def origin_allowed(origin: str | None, host: str | None, settings: Settings) -> bool:
    """같은 주소이거나 CORS 허용 목록에 있는 출처만 받습니다(Origin 이 없으면 브라우저가 아님 — 토큰으로 확인)."""
    if origin is None:
        return True
    return urlsplit(origin).netloc == (host or "") or origin in settings.cors_origins_list


def _within_rate(limit: str, subject: str) -> bool:
    """받아쓰기 시작 횟수 제한(SlowAPI 와 같은 저장소). 저장소 장애면 허용 — 동시 사용·하루 상한이 남아 있음."""
    try:
        return not limiter.enabled or bool(limiter.limiter.hit(parse(limit), "voice-stt", subject))
    except Exception:
        logger.warning("받아쓰기 속도 제한 확인 실패 — 허용", exc_info=True)
        return True


@router.websocket("/transcribe")
async def transcribe(ws: WebSocket) -> None:
    """받아쓰기 연결 하나(메시지 형식은 app/voice/relay.py 머리말)."""
    settings: Settings = ws.app.state.settings
    container = getattr(ws.app.state, "container", None)
    token = request_id_var.set(uuid.uuid4().hex[:16])
    try:
        if container is None or not origin_allowed(ws.headers.get("origin"), ws.headers.get("host"), settings):
            logger.warning("받아쓰기 연결 거절(출처·준비 상태)")
            await ws.close(code=1008)
            return
        await ws.accept()
        try:
            async with asyncio.timeout(START_TIMEOUT_S):
                start = DictationStart.model_validate_json(await ws.receive_text())
            subject = str(decode_access_token(start.token, settings)["sub"])
        except (TimeoutError, ValidationError, KeyError):
            await _fail(ws, "BAD_START", "받아쓰기를 시작하지 못했어요. 다시 눌러 주세요.")
            return
        except HTTPException:
            await _fail(ws, "UNAUTHORIZED", "로그인이 끝났어요. 다시 로그인해 주세요.")
            return
        if not _within_rate(settings.rate_limit_voice_dictation, subject):
            await _fail(ws, "RATE_LIMITED", "요청이 많아요. 잠시 뒤에 다시 눌러 주세요.")
            return
        await container.voice.transcribe(ws.receive, ws.send_json, start.feature, subject)
        await ws.close()
    except ServiceError as exc:
        await _fail(ws, exc.code, exc.message)
    except RealtimeError as exc:
        await _fail(ws, exc.code, MESSAGES.get(exc.code, exc.message))
    except asyncio.CancelledError:  # 같은 계정의 연결이 너무 많아 오래된 것을 닫았거나 서버가 꺼지는 중
        await _fail(ws, "REPLACED", "같은 계정으로 여러 곳에서 받아쓰기를 써서 여기는 멈췄어요. 다시 누르거나 글로 적어 주세요.")
    except WebSocketDisconnect:
        logger.info("받아쓰기 중 브라우저 연결 끊김")
    except Exception as exc:
        if ws.client_state != WebSocketState.CONNECTED:  # 보내는 순간 브라우저가 끊음
            logger.info("받아쓰기 중 브라우저 연결 끊김(%s)", type(exc).__name__)
            return
        logger.exception("받아쓰기 처리 실패")
        await _fail(ws, "INTERNAL", "받아쓰기 중에 문제가 생겼어요. 다시 눌러 주세요.")
    finally:
        request_id_var.reset(token)


async def _fail(ws: WebSocket, code: str, message: str) -> None:
    """화면에 보여 줄 문장과 함께 닫습니다(이미 끊겼으면 무시)."""
    try:
        if ws.application_state == WebSocketState.CONNECTED and ws.client_state == WebSocketState.CONNECTED:
            await ws.send_json({"type": "error", "code": code, "message": message})
            await ws.close(code=1011 if code == "INTERNAL" else 1008)
    except Exception:
        logger.debug("받아쓰기 오류 알림 실패(이미 끊김)", exc_info=True)
