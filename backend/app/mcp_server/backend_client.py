"""아이들 에이전트 백엔드 REST API 비동기 클라이언트(MCP 서버 전용).

- 디자인 패턴: Proxy(원격 API 대리) + Facade(여러 엔드포인트를 단순한 메서드로 묶음)
- 보안: 서비스 API 키는 헤더로만 전달하고 로그에 남기지 않습니다.
- 안정성: 5xx·네트워크 오류는 지수 백오프로 재시도, 4xx 는 즉시 사용자 친화 오류로 변환합니다.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import httpx

from app.mcp_server.config import MCPSettings

logger = logging.getLogger(__name__)


class BackendError(Exception):
    """백엔드 호출 실패를 MCP 도구 오류로 바꾸기 위한 예외."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class AidulApiClient:
    """백엔드 API 프록시."""

    def __init__(self, settings: MCPSettings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        """설정과(테스트용) 전송 계층을 받아 클라이언트를 준비합니다."""
        self.settings = settings
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """지연 생성한 httpx 클라이언트를 반환합니다."""
        try:
            if self._client is None or self._client.is_closed:
                headers = {"User-Agent": "aidul-mcp/1.0", "Accept": "application/json"}
                key = self.settings.api_key.get_secret_value()
                if key:
                    headers["X-API-Key"] = key
                self._client = httpx.AsyncClient(
                    base_url=self.settings.api_base_url, headers=headers,
                    timeout=httpx.Timeout(self.settings.timeout_seconds), transport=self._transport,
                    follow_redirects=False,
                )
            return self._client
        except Exception:
            logger.exception("httpx 클라이언트 생성 실패")
            raise

    async def aclose(self) -> None:
        """연결을 닫습니다."""
        try:
            if self._client is not None:
                await self._client.aclose()
        except Exception:
            logger.warning("httpx 클라이언트 종료 중 오류", exc_info=True)
        finally:
            self._client = None

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        """재시도·오류 변환을 포함한 공통 요청 메서드."""
        request_id = f"mcp-{uuid.uuid4().hex[:12]}"
        headers = {"X-Request-ID": request_id, **kwargs.pop("headers", {})}
        attempts = self.settings.max_retries + 1
        last_exc: Exception | None = None
        try:
            for attempt in range(1, attempts + 1):
                try:
                    resp = await self._get_client().request(method, path, headers=headers, **kwargs)
                    if resp.status_code == 204:
                        return {}
                    if resp.status_code >= 500 and attempt < attempts:
                        logger.warning("백엔드 %s → %s, 재시도 %s/%s", path, resp.status_code, attempt, attempts)
                        await asyncio.sleep(0.3 * (2 ** (attempt - 1)))
                        continue
                    if resp.status_code >= 400:
                        raise self._to_error(resp)
                    return resp.json()
                except (httpx.TransportError, httpx.TimeoutException) as exc:
                    last_exc = exc
                    logger.warning("백엔드 연결 실패(%s) %s/%s: %s", path, attempt, attempts, type(exc).__name__)
                    if attempt < attempts:
                        await asyncio.sleep(0.3 * (2 ** (attempt - 1)))
            raise BackendError(503, "BACKEND_UNAVAILABLE", "아이들 에이전트 서버에 연결할 수 없어요.") from last_exc
        finally:
            logger.info("MCP→백엔드 %s %s request_id=%s", method, path, request_id)

    @staticmethod
    def _to_error(resp: httpx.Response) -> BackendError:
        """백엔드 오류 본문을 BackendError 로 변환합니다(내부 정보는 노출하지 않음)."""
        try:
            body = resp.json()
            err = body.get("error", body) if isinstance(body, dict) else {}
            code = str(err.get("code", f"HTTP_{resp.status_code}"))
            message = str(err.get("message") or err.get("detail") or "요청을 처리할 수 없어요.")
        except Exception:
            code, message = f"HTTP_{resp.status_code}", "요청을 처리할 수 없어요."
        if resp.status_code in (401, 403):
            message = "MCP 서버의 API 키가 없거나 올바르지 않아요(AIDUL_MCP_API_KEY 또는 AIDUL_MCP_API_KEY 확인)."
        elif resp.status_code == 429:
            message = "요청이 너무 많아요. 잠시 후 다시 시도해 주세요."
        return BackendError(resp.status_code, code, message[:300])

    # ── 오늘의 문장 ────────────────────────────────────────────
    async def recommend(self, payload: dict[str, Any]) -> dict[str, Any]:
        """상황 맞춤 문구를 추천받습니다."""
        return await self.request("POST", "/api/v1/quotes/recommend", json=payload)

    async def get_recommendation(self, recommendation_id: str) -> dict[str, Any]:
        """저장된 추천을 재추천 없이 조회합니다."""
        return await self.request("GET", f"/api/v1/recommendations/{recommendation_id}")

    async def create_report(self, recommendation_id: str) -> dict[str, Any]:
        """추천 결과를 리포트에 연결합니다."""
        return await self.request("POST", f"/api/v1/recommendations/{recommendation_id}/report")

    async def get_quote(self, quote_id: str) -> dict[str, Any]:
        """문구 단건을 조회합니다."""
        return await self.request("GET", f"/api/v1/quotes/{quote_id}")

    async def search_quotes(self, keyword: str | None, topic: str | None, limit: int) -> dict[str, Any]:
        """등록 문구를 검색합니다."""
        params = {k: v for k, v in {"keyword": keyword, "topic": topic, "limit": limit}.items() if v is not None}
        return await self.request("GET", "/api/v1/quotes", params=params)

    # ── 무슨 그림일까 ──────────────────────────────────────────
    async def drawing_start(self, filename: str, data: bytes, mime_type: str) -> dict[str, Any]:
        """그림을 올려 첫 추측을 받습니다(원본은 서버에 저장되지 않음)."""
        return await self.request("POST", "/api/v1/drawing/sessions", files={"image": (filename, data, mime_type)})

    async def drawing_feedback(self, session_id: str, feedback: str, hint_text: str | None) -> dict[str, Any]:
        """맞았어/아니야/힌트/힌트 없이 다시 피드백을 보냅니다."""
        body: dict[str, Any] = {"feedback": feedback}
        if hint_text:
            body["hint_text"] = hint_text
        return await self.request("POST", f"/api/v1/drawing/sessions/{session_id}/feedback", json=body)

    async def drawing_reveal(self, session_id: str, answer_text: str) -> dict[str, Any]:
        """아이가 정답을 알려 줍니다."""
        return await self.request("POST", f"/api/v1/drawing/sessions/{session_id}/reveal",
                                  json={"answer_text": answer_text})

    async def drawing_reflect(self, session_id: str, answer_text: str | None, skip: bool) -> dict[str, Any]:
        """마무리 질문 대답(또는 다음에 말할래)."""
        return await self.request("POST", f"/api/v1/drawing/sessions/{session_id}/reflect",
                                  json={"answer_text": answer_text, "skip": skip})

    async def drawing_end(self, session_id: str) -> dict[str, Any]:
        """놀이를 끝냅니다."""
        return await self.request("POST", f"/api/v1/drawing/sessions/{session_id}/end")

    # ── 공공 Open API ─────────────────────────────────────────
    async def openapi_sources(self) -> dict[str, Any]:
        """연동 Open API 목록을 조회합니다."""
        return await self.request("GET", "/api/v1/openapi/sources")

    async def openapi_fetch(self, source: str, params: dict[str, str]) -> dict[str, Any]:
        """Open API 를 조회합니다(XML 응답은 백엔드가 JSON 으로 변환)."""
        return await self.request("GET", f"/api/v1/openapi/{source}", params=params)

    async def health(self) -> dict[str, Any]:
        """백엔드 상태를 확인합니다."""
        return await self.request("GET", "/healthz")
