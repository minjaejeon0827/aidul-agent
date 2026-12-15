"""인증 라우터 — OAuth2 Password 흐름으로 JWT 발급.

회원가입은 MVP 범위 밖(제안서 '범위: 회원가입 제외')이므로 운영자가 설정한 계정(데모 계정 demo·demo1~3 …)만 로그인합니다.
데모 계정은 설정(.env / GCP Secret Manager)을 원본으로 서버가 켜질 때 맞춰집니다(``app/services/demo_accounts.py``).
반복 로그인 실패 시 계정을 일시 잠급니다(시큐어코딩 가이드 "반복된 인증시도 제한 기능 부재" 대응)
+ SlowAPI 로 IP 당 분당 5회 제한.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm

from app.core.config import get_settings
from app.core.rate_limit import client_ip, limiter
from app.core.security import (
    CurrentPrincipal,
    can_check_integrations,
    create_access_token,
    hash_password,
    verify_password,
)
from app.db.store import utcnow
from app.routers.deps import get_container
from app.schemas.common import TokenResponse
from app.services.container import Container
from app.services.demo_accounts import DEMO_ROLE, demo_login_expired, display_name

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

# 존재하지 않는 계정에도 같은 시간 비용을 쓰기 위한 더미 해시(사용자 열거 공격 완화)
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-account")


@router.post("/token", response_model=TokenResponse, summary="로그인(JWT 발급)")
@limiter.limit(get_settings().rate_limit_login)
async def login(request: Request, form: Annotated[OAuth2PasswordRequestForm, Depends()],
                container: Annotated[Container, Depends(get_container)]) -> TokenResponse:
    """아이디·비밀번호를 검증하고 액세스 토큰을 발급합니다.

    검사 순서: 잠김(423) → 비밀번호·사용 여부(401, 실패 횟수 +1) → 데모 계정 사용 기한(403) → 토큰 발급.
    기한 안내는 비밀번호가 맞은 사람에게만 보여 줘 계정 존재 여부가 새지 않게 합니다.
    """
    settings = container.settings
    username = form.username.strip()[:40]
    result = "error"
    try:
        user = await container.store.arun("get_user", username)
        locked_until = user.get("locked_until") if user else None
        if isinstance(locked_until, str):
            locked_until = datetime.fromisoformat(locked_until)
        if locked_until and locked_until > utcnow():
            result = "locked"
            raise HTTPException(status.HTTP_423_LOCKED, "로그인 시도가 너무 많아 잠시 잠겼어요. 잠시 후 다시 시도해 주세요.")
        ok = verify_password(form.password, user["password_hash"] if user else _DUMMY_HASH)
        if not user or not ok or not user.get("is_active", 1):
            result = "unknown_user" if not user else ("inactive" if ok else "bad_password")
            if user:
                await container.store.arun("record_login", username, False, settings.login_max_failures,
                                           settings.login_lock_minutes)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "아이디 또는 비밀번호가 올바르지 않습니다.",
                                {"WWW-Authenticate": "Bearer"})
        if user.get("role") == DEMO_ROLE and demo_login_expired(settings):
            result = "demo_expired"
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                "데모 계정 사용 기간이 끝났어요. 담당자에게 기간 연장을 요청해 주세요.")
        await container.store.arun("record_login", username, True, settings.login_max_failures, settings.login_lock_minutes)
        token = create_access_token(username, settings)
        result = "ok"
        return TokenResponse(access_token=token, expires_in=settings.jwt_expire_minutes * 60)
    finally:
        # 비밀번호는 남기지 않음. 데모 아이디(운영자가 정한 이름)는 그대로, 그 밖은 가림. IP 는 해시 앞 8자만.
        level = logging.INFO if result == "ok" else logging.WARNING
        logger.log(level, "로그인 결과=%s user=%s ip#=%s", result, display_name(username, settings),
                   hashlib.sha256(client_ip(request).encode()).hexdigest()[:8])


@router.get("/me", summary="현재 호출자 확인")
async def me(principal: CurrentPrincipal, container: Annotated[Container, Depends(get_container)]) -> dict:
    """토큰·API 키로 인증된 주체 정보와, 화면에서 보여 줄 수 있는 기능."""
    return {"subject": principal.subject, "kind": principal.kind, "scopes": list(principal.scopes),
            "can_check_integrations": can_check_integrations(principal, container.settings)}
