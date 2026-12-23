"""낭독 이용권(speech ticket) — 서버가 검증한 AI 글만 소리로 바꿔 줍니다.

왜 글을 그대로 받지 않나:
    - 화면이 보낸 글을 그대로 읽어 주면 로그인한 누구나 아무 글이나 읽히는 공짜 TTS 가 됩니다(비용·악용).
    - '인용문은 읽지 않는다', '검증 노드를 통과한 글만 읽는다'를 화면이 아니라 서버가 보장해야 합니다.
왜 ID 로 찾지 않나:
    - 그림 놀이는 끝나는 순간 대화를 지웁니다(개인정보). 마지막 인사를 읽으려면 ID 로는 찾을 수 없습니다.
그래서 응답에 짧은 서명 토큰(JWT, HS256)을 함께 주고, 낭독 요청은 그 토큰만 받습니다. 서버 여러 대(Cloud Run)에서도
저장소 없이 확인됩니다. 로그인 토큰과 섞이지 않게 발급자(iss)를 다르게 둡니다.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt

from app.core.config import Settings
from app.core.errors import ServiceError

logger = logging.getLogger(__name__)

Feature = Literal["quote", "drawing"]
ISSUER = "aidul-speech"  # 로그인 토큰 발급자(aidul-agent)와 다름 → 서로 대신 쓸 수 없음


@dataclass(frozen=True)
class SpeechTicket:
    """이용권 내용."""

    text: str
    feature: Feature


def owner_tag(subject: str) -> str:
    """이용권 주인 표시(아이디 원문은 넣지 않음)."""
    return hashlib.sha256(f"speech-owner:{subject}".encode()).hexdigest()[:16]


def issue(text: str, feature: Feature, subject: str, settings: Settings) -> str:
    """이용권을 만듭니다(유효 시간 VOICE_TICKET_TTL_S, 기본 30분 — 그림 세션과 같음)."""
    now = datetime.now(UTC)
    payload = {"iss": ISSUER, "sub": owner_tag(subject), "f": feature, "t": text, "iat": int(now.timestamp()),
               "exp": int((now + timedelta(seconds=settings.voice_ticket_ttl_s)).timestamp())}
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=settings.jwt_algorithm)


def redeem(ticket: str, subject: str, settings: Settings) -> SpeechTicket:
    """이용권을 확인합니다.

    Raises:
        ServiceError: 만료(410)·위조나 남의 이용권(403).
    """
    try:
        claims = jwt.decode(ticket, settings.jwt_secret.get_secret_value(), algorithms=[settings.jwt_algorithm],
                            issuer=ISSUER, options={"require": ["exp", "sub", "iat"]})
        if claims["sub"] != owner_tag(subject) or claims.get("f") not in ("quote", "drawing") or not claims.get("t"):
            raise jwt.InvalidTokenError("이용권 주인·내용 불일치")
        return SpeechTicket(text=str(claims["t"]), feature=claims["f"])
    except jwt.ExpiredSignatureError as exc:
        raise ServiceError(410, "SPEECH_EXPIRED", "읽어 줄 수 있는 시간이 지났어요. 화면의 글을 봐 주세요.") from exc
    except jwt.PyJWTError as exc:
        logger.warning("낭독 이용권 거절 %s", type(exc).__name__)
        raise ServiceError(403, "SPEECH_TICKET", "이 글은 소리로 읽어 줄 수 없어요.") from exc
    finally:
        logger.debug("낭독 이용권 확인 끝")
