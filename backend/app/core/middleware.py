"""HTTP 미들웨어 모음.

- ``RequestContextMiddleware``: request_id 발급·전파, 처리 시간 측정, 접근 로그.
- ``BodySizeLimitMiddleware``: Content-Length 기반 요청 크기 제한(입력 오버플로·DoS 방어).
- ``SecurityHeadersMiddleware``: ``secure`` 라이브러리로 HSTS·CSP·X-Frame-Options 등 일괄 적용.

디자인 패턴:
    - 책임 연쇄(Chain of Responsibility): Starlette 미들웨어 스택 자체가 요청을 다음 처리자에게 넘기는 체인입니다.
"""

from __future__ import annotations

import logging
import re
import time
import uuid

import secure
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.core.logging_config import request_id_var

logger = logging.getLogger("aidul.access")
HOST_RE = re.compile(r"[A-Za-z0-9.-]{1,253}(:\d{1,5})?")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """요청마다 request_id 를 만들고 응답 헤더 ``X-Request-ID`` 로 돌려줍니다."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get("x-request-id", "")
        # 외부 입력 request_id 는 길이·문자 검증 후에만 신뢰(로그 인젝션 방지)
        rid = incoming if incoming.isalnum() and len(incoming) <= 64 else uuid.uuid4().hex[:16]
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = rid
            return response
        except Exception:
            logger.exception("처리되지 않은 예외 path=%s", request.url.path)
            raise
        finally:
            elapsed_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "%s %s -> %s (%.1fms)", request.method, request.url.path, status_code, elapsed_ms
            )
            request_id_var.reset(token)


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Content-Length 가 한도를 넘으면 413 을 반환합니다.

    ``path_limits`` 로 특정 경로(정확히 일치)만 한도를 따로 둘 수 있습니다 — 그림 업로드는 휴대폰 원본 사진을
    받으려고 조금 크게(그 경로만), 나머지 API 는 기존 한도 그대로입니다.
    """

    def __init__(self, app, max_bytes: int, path_limits: dict[str, int] | None = None) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.max_bytes = max_bytes
        self.path_limits = dict(path_limits or {})

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        try:
            length = int(request.headers.get("content-length", "0") or 0)
        except ValueError:
            return JSONResponse({"detail": "잘못된 Content-Length 입니다."}, status_code=400)
        limit = self.path_limits.get(request.url.path, self.max_bytes)
        if length > limit:
            logger.warning("요청 크기 초과 %s bytes", length)
            return JSONResponse({"detail": "요청 크기가 너무 큽니다."}, status_code=413)
        return await call_next(request)


def build_secure_headers(is_production: bool) -> secure.Secure:
    """``secure`` 라이브러리로 보안 헤더 묶음을 만듭니다.

    React SPA 를 같은 출처에서 서빙하므로 CSP 는 'self' 위주로 좁히고,
    그림 미리보기(blob:)와 카드 이미지(data:)만 추가로 허용합니다.

    Args:
        is_production: 운영 환경이면 HSTS 를 켭니다.

    Returns:
        secure.Secure 인스턴스.
    """
    csp = (
        secure.ContentSecurityPolicy()
        .default_src("'self'")
        .script_src("'self'")
        .style_src("'self'")
        .img_src("'self'", "data:", "blob:")
        .connect_src("'self'")
        .font_src("'self'", "data:")
        .object_src("'none'")
        .base_uri("'self'")
        .frame_ancestors("'none'")
        .form_action("'self'")
    )
    kwargs = dict(
        csp=csp,
        xfo=secure.XFrameOptions().deny(),
        xcto=secure.XContentTypeOptions().nosniff(),
        referrer=secure.ReferrerPolicy().strict_origin_when_cross_origin(),
        # 마이크는 우리 화면에서만(2026-12-23 받아쓰기) — 전에는 모두 막혀 있어 브라우저가 권한 창도 띄우지 않았음. 위치·카메라는 그대로 막음
        permissions=secure.PermissionsPolicy().geolocation().microphone("self").camera(),
        coop=secure.CrossOriginOpenerPolicy().same_origin(),
        cache=secure.CacheControl().no_store(),
    )
    if is_production:
        kwargs["hsts"] = secure.StrictTransportSecurity().max_age(63072000).include_subdomains()
    return secure.Secure(**kwargs)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """모든 응답에 보안 헤더를 붙입니다(XSS·클릭재킹·MIME 스니핑 방어)."""

    def __init__(self, app, is_production: bool) -> None:  # type: ignore[no-untyped-def]
        super().__init__(app)
        self.secure_headers = build_secure_headers(is_production)
        self.ws_schemes = ("wss",) if is_production else ("wss", "ws")

    def _allow_own_websocket(self, request: Request, response: Response) -> None:
        """받아쓰기 WebSocket 을 우리 주소에만 허용합니다(2026-12-23).

        일부 브라우저(예전 사파리·파이어폭스)는 connect-src 'self' 를 ws·wss 주소에 적용하지 않아 주소를 직접 적어 줍니다.
        Host 는 바깥 미들웨어(TrustedHost)가 먼저 확인하고, 여기서 글자 모양을 한 번 더 봅니다(헤더 삽입 방지).
        """
        host = request.headers.get("host", "")
        csp = response.headers.get("content-security-policy", "")
        if HOST_RE.fullmatch(host) and "connect-src 'self'" in csp:
            sources = " ".join(f"{scheme}://{host}" for scheme in self.ws_schemes)
            response.headers["Content-Security-Policy"] = csp.replace("connect-src 'self'", f"connect-src 'self' {sources}")

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        try:
            await self.secure_headers.set_headers_async(response)
            self._allow_own_websocket(request, response)
            # 정적 자산은 캐시 허용 (no-store 는 API 응답에만 의미가 있음)
            if request.url.path.startswith("/assets/"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            if "server" in response.headers:
                del response.headers["server"]
        except Exception:
            logger.exception("보안 헤더 적용 실패")
        return response
