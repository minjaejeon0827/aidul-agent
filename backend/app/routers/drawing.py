"""'무슨 그림일까?' 라우터 — 대화형 놀이.

    POST   /api/v1/drawing/sessions                      그림 업로드 → 첫 추측("와, 뭘 그린 걸까? …")
    POST   /api/v1/drawing/sessions/{id}/feedback        맞았어 · 아니야(→ 힌트 부탁) · 힌트 · 힌트 없이 다시(retry)
    POST   /api/v1/drawing/sessions/{id}/reveal          정답 알려 주기 → 그림 속 단서와 이어 주기 + 마무리 질문
    POST   /api/v1/drawing/sessions/{id}/reflect         마무리 질문 대답(또는 skip) → 반응 + "다음에 또 그려줘…"
    POST   /api/v1/drawing/sessions/{id}/end             그만하기(마무리 말)
    DELETE /api/v1/drawing/sessions/{id}                 세션·그림 삭제

세션은 만든 사람(로그인 계정·서비스 키)만 이어 갈 수 있습니다(남의 세션 → 404). 응답의 ``allowed_actions`` 가
지금 누를 수 있는 버튼입니다(화면·MCP 가 같은 규칙을 씀).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Path, Request, UploadFile

from app.core.config import get_settings
from app.core.errors import ServiceError
from app.core.rate_limit import limiter
from app.core.security import CurrentPrincipal, Principal
from app.routers.deps import current_request_id, get_container
from app.schemas.drawing import (
    DrawingSessionResponse,
    FeedbackRequest,
    ReflectRequest,
    RevealRequest,
)
from app.services.container import Container

router = APIRouter(prefix="/api/v1/drawing", tags=["drawing"])
Dep = Annotated[Container, Depends(get_container)]
SessionId = Annotated[str, Path(pattern=r"^drw_[a-f0-9]{16}$")]
ALLOWED_CT = {"image/jpeg", "image/png", "image/jpg"}


@router.post("/sessions", response_model=DrawingSessionResponse, status_code=201, summary="그림 업로드·첫 추측")
@limiter.limit(get_settings().rate_limit_drawing)
async def start(request: Request, principal: CurrentPrincipal, c: Dep,
                image: Annotated[UploadFile, File(description="JPG 또는 PNG, 12MB 이하(휴대폰 원본 가능)")],
                consent_dialogue: Annotated[bool, Form(description="보호자 동의: 대화 글자를 서비스 개선에 써도 됨"
                                                                   "(개인정보 가림, 그림은 저장 안 함)")] = False,
                ) -> DrawingSessionResponse:
    """그림을 올리면 새 세션(이전 기록 초기화)을 만들고 첫 추측을 돌려줍니다. 그림·파일명은 저장하지 않습니다."""
    if (image.content_type or "").lower() not in ALLOWED_CT:
        raise ServiceError(415, "UNSUPPORTED_TYPE", "JPG 또는 PNG 그림만 올릴 수 있어요.")
    data = await image.read(c.settings.drawing_max_bytes + 1)
    await image.close()
    return await _with_speech(await c.drawing.start(data, current_request_id(), owner=principal.subject,
                                                    consent=consent_dialogue), principal, c)


async def _with_speech(res: DrawingSessionResponse, principal: Principal, c: Container) -> DrawingSessionResponse:
    """아이의 마지막 말 뒤에 AI 가 한 말 전부의 낭독 이용권을 붙입니다(웹 화면 사용자만).

    놀이가 끝나면 서버 대화를 바로 지우므로(개인정보) 나중에 찾아 읽을 수 없어 응답과 함께 줍니다.
    """
    if principal.kind == "user":
        lines: list[str] = []
        for turn in res.turns:
            lines = [] if turn.speaker == "child" else [*lines, turn.text]
        res.speech_ticket = await c.voice.ticket(" ".join(lines) or res.message, "drawing", principal.subject,
                                                 current_request_id())
    return res


@router.post("/sessions/{session_id}/feedback", response_model=DrawingSessionResponse,
             summary="맞았어 / 아니야 / 힌트 / 힌트 없이 다시")
@limiter.limit(get_settings().rate_limit_drawing)
async def feedback(request: Request, session_id: SessionId, body: FeedbackRequest, principal: CurrentPrincipal,
                   c: Dep) -> DrawingSessionResponse:
    """'아니야'면 바로 다시 찍지 않고 힌트를 부탁합니다. 힌트(또는 retry)를 받으면 다시 추측합니다(최대 3번)."""
    return await _with_speech(await c.drawing.feedback(session_id, body.feedback, body.hint_text, current_request_id(),
                                                       owner=principal.subject), principal, c)


@router.post("/sessions/{session_id}/reveal", response_model=DrawingSessionResponse, summary="정답 알려 주기")
@limiter.limit(get_settings().rate_limit_drawing)
async def reveal(request: Request, session_id: SessionId, body: RevealRequest, principal: CurrentPrincipal,
                 c: Dep) -> DrawingSessionResponse:
    """아이가 말한 대상·장면·상상 이야기를 그대로 정답으로 받고, 그림 속 단서와 이어 준 뒤 마무리 질문을 합니다."""
    return await _with_speech(await c.drawing.reveal(session_id, body.answer_text, current_request_id(),
                                                     owner=principal.subject), principal, c)


@router.post("/sessions/{session_id}/reflect", response_model=DrawingSessionResponse, summary="마무리 질문 대답")
@limiter.limit(get_settings().rate_limit_drawing)
async def reflect(request: Request, session_id: SessionId, body: ReflectRequest, principal: CurrentPrincipal,
                  c: Dep) -> DrawingSessionResponse:
    """'마음에 드는 부분'·'그릴 때 기분' 대답에 짧게 반응하고 "다음에 또 그려줘. 내가 맞춰볼게!"로 마무리합니다."""
    return await _with_speech(await c.drawing.reflect(session_id, body.answer_text, body.skip, current_request_id(),
                                                      owner=principal.subject), principal, c)


@router.post("/sessions/{session_id}/end", response_model=DrawingSessionResponse, summary="그만하기")
async def end(session_id: SessionId, principal: CurrentPrincipal, c: Dep) -> DrawingSessionResponse:
    """놀이를 마무리 말과 함께 끝내고 그림을 즉시 지웁니다."""
    return await _with_speech(await c.drawing.end(session_id, current_request_id(), owner=principal.subject), principal, c)


@router.delete("/sessions/{session_id}", status_code=204, summary="세션 삭제(초기화)")
async def delete(session_id: SessionId, principal: CurrentPrincipal, c: Dep) -> None:
    """세션과 그림을 지웁니다."""
    await c.drawing.delete(session_id, owner=principal.subject)
