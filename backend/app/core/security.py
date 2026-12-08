"""인증·인가 모듈 (API 키 + JWT + Argon2 비밀번호 해시).

두 가지 호출자를 구분합니다.

1. 서비스 간 호출(향후 챗봇·MCP 서버): ``X-API-Key`` 헤더
   - Part 4 Chapter 8: 헤더가 없으면 401, 값이 틀리면 403.
   - 키 비교는 ``hmac.compare_digest`` 로 타이밍 공격을 막습니다.
2. 웹 시연 화면 사용자: OAuth2 Password + Bearer JWT (PyJWT)
   - 비밀번호는 Passlib + Argon2 로 단방향 해시합니다(솔트 자동 포함).

FastAPI Users 를 쓰지 않은 이유:
    DB 어댑터가 SQLAlchemy(사용 금지) 또는 Beanie/MongoDB(No-SQL, 사용 금지) 기반이라
    프로젝트 제약과 충돌합니다. 같은 모범 사례(JWT 만료·Argon2·잠금)를 직접 구현했습니다.
"""

from __future__ import annotations

import hmac
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from passlib.context import CryptContext

from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

_pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="서비스 간 호출용 API 키")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token", auto_error=False)


@dataclass(frozen=True)
class Principal:
    """인증된 호출자 정보.

    Attributes:
        subject: 사용자명 또는 API 클라이언트 식별자.
        kind: ``user`` (JWT) 또는 ``service`` (API 키).
        scopes: 허용 범위.
    """

    subject: str
    kind: Literal["user", "service"]
    scopes: tuple[str, ...] = field(default_factory=tuple)


def hash_password(plain: str) -> str:
    """비밀번호를 Argon2id 로 해시합니다.

    Args:
        plain: 평문 비밀번호.

    Returns:
        솔트가 포함된 해시 문자열.
    """
    return _pwd_context.hash(plain)


def verify_password(plain: str, hashed: str) -> bool:
    """비밀번호를 검증합니다. 해시 형식 오류도 실패로 처리합니다(fail-closed).

    Args:
        plain: 평문 비밀번호.
        hashed: 저장된 해시.

    Returns:
        일치 여부.
    """
    try:
        return _pwd_context.verify(plain, hashed)
    except Exception:
        logger.warning("비밀번호 해시 검증 중 오류 — 실패로 처리")
        return False


def create_access_token(subject: str, settings: Settings, scopes: tuple[str, ...] = ("web",)) -> str:
    """JWT 액세스 토큰을 발급합니다.

    Args:
        subject: 토큰 주체(사용자명).
        settings: 설정.
        scopes: 권한 범위.

    Returns:
        서명된 JWT 문자열.

    Raises:
        RuntimeError: JWT_SECRET 이 설정되지 않은 경우.
    """
    secret = settings.jwt_secret.get_secret_value()
    if not secret:
        raise RuntimeError("JWT_SECRET 이 설정되지 않았습니다.")
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "scopes": list(scopes),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.jwt_expire_minutes)).timestamp()),
        "jti": uuid.uuid4().hex,
        "iss": "aidul-agent",
    }
    return jwt.encode(payload, secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> dict:
    """JWT 를 검증·해독합니다. 알고리즘을 고정해 ``alg=none`` 공격을 막습니다.

    Args:
        token: JWT 문자열.
        settings: 설정.

    Returns:
        클레임 딕셔너리.

    Raises:
        HTTPException: 만료·위조된 토큰(401).
    """
    try:
        return jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub", "iat"]},
            issuer="aidul-agent",
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "토큰이 만료되었습니다.", {"WWW-Authenticate": "Bearer"}) from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "유효하지 않은 토큰입니다.", {"WWW-Authenticate": "Bearer"}) from exc


def _match_api_key(candidate: str, valid_keys: set[str]) -> bool:
    """상수 시간 비교로 API 키 일치 여부를 확인합니다."""
    matched = False
    for key in valid_keys:
        if hmac.compare_digest(candidate.encode(), key.encode()):
            matched = True
    return matched


async def require_principal(
    request: Request,
    api_key: Annotated[str | None, Depends(api_key_header)],
    token: Annotated[str | None, Depends(oauth2_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Principal:
    """API 키 또는 JWT 중 하나로 인증된 호출자를 요구하는 의존성.

    Args:
        request: 현재 요청 (rate limit 키 계산에 principal 저장).
        api_key: ``X-API-Key`` 헤더 값.
        token: ``Authorization: Bearer`` 토큰.
        settings: 설정.

    Returns:
        Principal: 인증된 호출자.

    Raises:
        HTTPException: 401(자격 증명 없음) / 403(잘못된 API 키).
    """
    try:
        if api_key is not None:
            if not _match_api_key(api_key, settings.api_keys_set):
                logger.warning("잘못된 API 키로 접근 시도 ip=%s", request.client.host if request.client else "-")
                raise HTTPException(status.HTTP_403_FORBIDDEN, "유효하지 않은 API 키입니다.")
            principal = Principal(subject="service-client", kind="service", scopes=("service",))
        elif token:
            claims = decode_access_token(token, settings)
            principal = Principal(subject=str(claims["sub"]), kind="user", scopes=tuple(claims.get("scopes", [])))
        else:
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "X-API-Key 헤더 또는 Bearer 토큰이 필요합니다.",
                {"WWW-Authenticate": "Bearer"},
            )
        request.state.principal = principal
        return principal
    finally:
        # 인증 결과와 무관하게 감사 추적용 최소 정보만 남깁니다(키 값은 기록하지 않음).
        logger.debug("인증 검사 완료 path=%s", request.url.path)


CurrentPrincipal = Annotated[Principal, Depends(require_principal)]


def can_check_integrations(principal: Principal, settings: Settings) -> bool:
    """「연동 상태」 점검 권한.

    - 서비스 API 키(운영 도구·MCP)는 항상 허용합니다.
    - 개발·테스트 환경에서는 로그인한 모든 계정에 허용합니다(로컬 점검 편의).
    - 운영 환경에서는 ``OPS_USERNAMES`` 에 적힌 계정만 허용합니다(인프라 정보 최소 노출).

    Args:
        principal: 인증된 호출자.
        settings: 앱 설정.

    Returns:
        허용 여부.
    """
    if principal.kind == "service":
        return True
    if not settings.is_production:
        return True
    return principal.subject in settings.ops_usernames_set
