"""예외 처리기.

시큐어코딩 가이드 "오류 메시지 정보노출"·"부적절한 예외 처리" 대응:
    - 사용자에게는 일반화된 한국어 메시지와 request_id 만 반환합니다.
    - 스택트레이스·경로·SQL 은 서버 로그에만 남깁니다.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.core.logging_config import request_id_var

logger = logging.getLogger(__name__)


class ServiceError(Exception):
    """도메인 계층에서 의도적으로 발생시키는 오류.

    Attributes:
        status_code: HTTP 상태 코드.
        code: 기계가 읽을 오류 코드.
        message: 사용자에게 보여 줄 한국어 메시지.
    """

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def register_exception_handlers(app: FastAPI) -> None:
    """앱에 예외 처리기를 등록합니다.

    Args:
        app: FastAPI 인스턴스.
    """

    @app.exception_handler(ServiceError)
    async def _service_error(_: Request, exc: ServiceError) -> JSONResponse:
        logger.info("서비스 오류 code=%s", exc.code)
        return JSONResponse(
            {"detail": exc.message, "code": exc.code, "request_id": request_id_var.get()},
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        # 입력값 자체는 응답에 되돌려 주지 않습니다(반사형 XSS·개인정보 재노출 방지).
        fields = [".".join(str(p) for p in err.get("loc", [])) for err in exc.errors()]
        logger.info("입력 검증 실패 fields=%s", fields)
        # 너무 긴 글은 이유와 한도를 알려 줌(E2E 3차 N-09) — 사용자가 쓴 글은 여전히 되돌려 주지 않음
        limit = next((int(e["ctx"]["max_length"]) for e in exc.errors()
                      if e.get("type") == "string_too_long" and (e.get("ctx") or {}).get("max_length")), None)
        detail = f"{limit:,}자까지 쓸 수 있어요. 조금 줄여서 다시 보내 주세요." if limit else "입력값이 올바르지 않습니다."
        return JSONResponse(
            {"detail": detail, "fields": fields, "request_id": request_id_var.get()},
            status_code=422,
        )

    @app.exception_handler(RateLimitExceeded)
    async def _rate_limited(_: Request, exc: RateLimitExceeded) -> JSONResponse:
        logger.warning("요청 한도 초과 limit=%s", exc.detail)
        return JSONResponse(
            {"detail": "요청이 너무 많아요. 잠시 후 다시 시도해 주세요.", "request_id": request_id_var.get()},
            status_code=429,
            headers={"Retry-After": "60"},
        )

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            {"detail": exc.detail, "request_id": request_id_var.get()},
            status_code=exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("처리되지 않은 서버 오류: %s", type(exc).__name__)
        return JSONResponse(
            {"detail": "일시적인 오류가 발생했어요. 잠시 후 다시 시도해 주세요.", "request_id": request_id_var.get()},
            status_code=500,
        )
