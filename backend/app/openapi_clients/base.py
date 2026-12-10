"""공공 Open API 클라이언트 기반 클래스.

디자인 패턴:
    - 템플릿 메서드(Template Method): ``fetch`` 가 [파라미터 검증 → 요청 구성 → 호출 → 형식 판별 →
      XML→JSON 변환 → 정규화] 순서를 고정하고, 각 API 는 ``build_request``·``normalize`` 만 구현합니다.
    - 어댑터(Adapter): 서로 다른 응답 형식(XML/JSON, odcloud/data.go.kr/KOSIS/커리어넷)을
      ``OpenApiResult`` 하나로 맞춥니다.
    - 프록시(Proxy): ``TTLCache`` 가 같은 요청 결과를 일정 시간 재사용해 호출 한도·지연을 줄입니다.

보안:
    - SSRF 방지: 사용자가 URL 을 넘길 수 없고, 허용 호스트 화이트리스트만 호출합니다(리다이렉트 미추종).
    - 파라미터 화이트리스트·정규식 검증(인젝션 방지), 응답 크기 제한, 타임아웃.
    - 인증키는 로그·응답에 남기지 않습니다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.errors import ServiceError
from app.openapi_clients.xml_json import (
    AUTH_ERROR_CODES,
    GATEWAY_ERROR_HINTS,
    XmlConversionError,
    classify_result,
    extract_items,
    gateway_error,
    looks_like_html,
    result_header,
    xml_to_json,
)

logger = logging.getLogger(__name__)

ALLOWED_HOSTS = {"kosis.kr", "apis.data.go.kr", "api.odcloud.kr", "www.career.go.kr", "open.easylaw.go.kr",
                 "www.nl.go.kr", "open.assembly.go.kr"}
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
SAFE_VALUE = re.compile(r"^[0-9A-Za-z가-힣ㄱ-ㅎ\s_\-.,·()*]{1,60}$")

# 결과 종류 → (오류 코드, 고치는 방법). 'nodata' 는 오류가 아니라 0건입니다.
RESULT_ERRORS: dict[str, tuple[str, str]] = {
    "auth": ("UPSTREAM_AUTH", "인증키 값과 이 API 활용신청(승인) 여부를 확인하세요."),
    "param": ("UPSTREAM_PARAM", "요청변수(필수 항목·값 형식)를 확인하세요."),
    "quota": ("UPSTREAM_QUOTA", "호출 한도를 넘었어요. 잠시 뒤 다시 호출하세요."),
    "error": ("UPSTREAM_ERROR", "기관 서버가 오류를 돌려줬어요. 잠시 뒤 다시 호출하세요."),
}


@dataclass
class OpenApiResult:
    """정규화된 결과."""

    source: str
    title: str
    items: list[dict]
    total: int | None
    raw_format: str
    license_note: str
    fetched_at: float = field(default_factory=time.time)
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        """직렬화."""
        return self.__dict__.copy()


class TTLCache:
    """간단한 메모리 TTL 캐시(캐싱 프록시)."""

    def __init__(self, ttl_s: int = 3600, max_items: int = 256) -> None:
        self.ttl_s = ttl_s
        self.max_items = max_items
        self._data: dict[str, tuple[float, OpenApiResult]] = {}

    def get(self, key: str) -> OpenApiResult | None:
        item = self._data.get(key)
        if not item or item[0] < time.monotonic():
            self._data.pop(key, None)
            return None
        return item[1]

    def set(self, key: str, value: OpenApiResult) -> None:
        if len(self._data) >= self.max_items:
            self._data.pop(next(iter(self._data)))
        self._data[key] = (time.monotonic() + self.ttl_s, value)


class OpenApiClient(ABC):
    """Open API 클라이언트 추상 클래스.

    하위 클래스 속성:
        source: 내부 식별자.
        title: 표시 이름.
        allowed_params: 허용 파라미터와 검증 정규식.
        license_note: 이용 조건 요약(OPEN_API 검토 문서 기준).
    """

    source: str = ""
    title: str = ""
    allowed_params: dict[str, re.Pattern[str]] = {}
    license_note: str = ""
    accept: str = "application/json, application/xml;q=0.9"

    def __init__(self, api_key: str, timeout_s: float, cache: TTLCache, operations: dict[str, str],
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.cache = cache
        self.operations = operations
        self._transport = transport  # 테스트에서 MockTransport 주입

    def validate_params(self, params: dict[str, Any]) -> dict[str, str]:
        """파라미터 화이트리스트·형식 검증."""
        clean: dict[str, str] = {}
        for key, value in params.items():
            if value in (None, ""):
                continue
            if key not in self.allowed_params:
                raise ServiceError(422, "PARAM_NOT_ALLOWED", f"허용되지 않은 파라미터: {key}")
            text = str(value).strip()
            if not self.allowed_params[key].match(text):
                raise ServiceError(422, "PARAM_INVALID", f"파라미터 형식 오류: {key}")
            clean[key] = text
        return clean

    def operation(self, name: str) -> str:
        """설정된 상세기능(operation) 경로를 반환합니다. 미설정(None)이면 503."""
        op = self.operations.get(name)
        if op is None:
            raise ServiceError(503, "OP_NOT_CONFIGURED", f"{self.title} 상세기능 경로를 설정하세요(OPENAPI_OPERATIONS.{name}).")
        if op and not re.match(r"^[A-Za-z0-9_.-]{1,80}$", op):
            raise ServiceError(500, "OP_INVALID", "operation 설정 형식 오류")
        return op

    @abstractmethod
    def build_request(self, params: dict[str, str]) -> tuple[str, dict[str, str]]:
        """(URL, 쿼리 파라미터)를 만듭니다. URL 은 반드시 허용 호스트여야 합니다."""

    def build_headers(self) -> dict[str, str]:
        """추가 요청 헤더(헤더로 인증키를 받는 API 용). 기본은 없음."""
        return {}

    def normalize(self, data: dict[str, Any]) -> tuple[list[dict], int | None]:
        """기본 정규화(data.go.kr 표준 응답: response/header/body/items/item)."""
        items, total, _ = extract_items(data)
        code, message = result_header(data)
        if self.raise_for_result(code, message):
            return [], 0
        return items, total

    def raise_for_result(self, code: Any, message: Any, kind: str | None = None) -> bool:
        """제공기관 결과코드를 판별합니다.

        Args:
            code: 결과코드.
            message: 기관 메시지.
            kind: 기관 문서에 정해진 종류(있으면 우선). 없으면 ``classify_result`` 로 판별.

        Returns:
            True = '데이터 없음'(0건, 오류 아님), False = 정상.

        Raises:
            ServiceError: 인증(UPSTREAM_AUTH)·요청변수(UPSTREAM_PARAM)·한도(UPSTREAM_QUOTA)·그 밖(UPSTREAM_ERROR).
        """
        kind = kind or classify_result(code, message)
        if kind == "ok":
            return False
        if kind == "nodata":
            return True
        err_code, fix = RESULT_ERRORS[kind]
        msg = self._clean(message)
        shown = f"{msg}({code})" if msg and code not in (None, "") else (msg or f"결과코드 {code}")
        raise ServiceError(502, err_code, f"{self.title}: {shown}. {fix}")

    def _clean(self, text: Any, limit: int = 120) -> str:
        """기관 메시지를 화면에 보여 줄 수 있게 다듬습니다(제어문자·꺾쇠 제거, 키 가림, 길이 제한)."""
        return self._mask(re.sub(r"[<>\x00-\x1f]", " ", str(text or ""))).strip()[:limit]

    def _mask(self, text: str) -> str:
        """응답·오류 문구에 인증키가 섞여 나오지 않게 가립니다."""
        if self.api_key and len(self.api_key) >= 6:
            text = text.replace(self.api_key, "***")
        return text

    def _upstream_reason(self, response: httpx.Response) -> str:
        """오류 응답 본문에서 짧은 사유를 뽑습니다(키 가림, 120자 제한)."""
        try:
            body = response.content.lstrip()[:4000]
            if not body or looks_like_html(body):
                return ""
            if body.startswith(b"<"):
                data = xml_to_json(body)
                gw = gateway_error(data)
                if gw:
                    return f"{gw[1] or 'GATEWAY_ERROR'}({gw[0]}) {GATEWAY_ERROR_HINTS.get(gw[0], '')}".strip()
                code, msg = result_header(data)
                return self._clean(f"{msg}({code})" if msg else "")
            try:
                data = json.loads(body.decode("utf-8", "ignore"))
            except ValueError:
                # 'Unauthorized' 같은 4xx 평문만 보여 줍니다. 5xx 평문에는 기관 내부 정보(스택 등)가 섞일 수 있어 숨깁니다.
                return self._clean(body.decode("utf-8", "ignore"), 80) if response.status_code < 500 else ""
            if isinstance(data, dict):
                for key in ("msg", "message", "errMsg", "resultMsg", "ERROR_REASON", "error", "returnAuthMsg"):
                    if data.get(key):
                        return self._clean(data[key])
                code, msg = result_header(data)
                return self._clean(msg)
            return ""
        except Exception:  # noqa: BLE001 — 사유 추출 실패는 무시(상태 코드만 안내)
            return ""

    def _http_error(self, response: httpx.Response) -> ServiceError:
        """HTTP 상태 코드를 오류 종류로 바꿉니다. 401·403 은 인증 오류로 봅니다."""
        status = response.status_code
        reason = self._upstream_reason(response)
        kind = classify_result(None, reason) if reason else "error"
        if status in (401, 403) or kind == "auth":
            code, fix = "UPSTREAM_AUTH", "인증키가 거부됐어요. 키 값과 활용신청 승인 여부를 확인하세요."
        elif status == 429 or kind == "quota":
            code, fix = "UPSTREAM_QUOTA", "호출 한도를 넘었어요. 잠시 뒤 다시 호출하세요."
        elif status == 400 or kind == "param":
            code, fix = "UPSTREAM_PARAM", "요청변수(필수 항목·값 형식)를 확인하세요."
        elif 300 <= status < 400:
            code, fix = "UPSTREAM_HTTP", "다른 주소로 옮기라는 응답이에요. 호출 주소가 바뀌었거나 인증이 거부됐을 수 있어요."
        elif status == 404:
            code, fix = "UPSTREAM_HTTP", "호출 주소(상세기능 경로)를 찾을 수 없어요."
        else:
            code, fix = "UPSTREAM_HTTP", "기관 서버 오류예요. 잠시 뒤 다시 호출하세요."
        detail = f" — {reason}" if reason else ""
        return ServiceError(502, code, f"{self.title} HTTP {status}{detail}. {fix}")

    async def fetch(self, params: dict[str, Any], use_cache: bool = True) -> OpenApiResult:
        """템플릿 메서드: 검증 → 요청 → 파싱 → XML→JSON → 정규화.

        Args:
            params: 화이트리스트 검증 전 파라미터.
            use_cache: False 면 캐시를 건너뛰고 실제로 호출합니다(연동 점검용). 성공 결과는 캐시에 다시 넣습니다.

        Raises:
            ServiceError: 키 미설정(503), 파라미터 오류(422), 상류 오류(502), 시간 초과(504).
        """
        clean = self.validate_params(params)
        cache_key = hashlib.sha256(f"{self.source}|{json.dumps(clean, sort_keys=True)}".encode()).hexdigest()
        cached = self.cache.get(cache_key) if use_cache else None
        if cached is not None:
            return OpenApiResult(**{**cached.to_dict(), "cached": True})
        if not self.api_key:
            raise ServiceError(503, "API_KEY_MISSING", f"{self.title} 인증키가 설정되지 않았습니다.")
        url, query = self.build_request(clean)
        host = urlparse(url).hostname or ""
        if host not in ALLOWED_HOSTS or not url.startswith("https://"):
            raise ServiceError(500, "HOST_NOT_ALLOWED", "허용되지 않은 호출 대상입니다.")
        try:
            async with httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=False,
                                         transport=self._transport) as client:
                response = await client.get(url, params=query, headers={"Accept": self.accept, **self.build_headers()})
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise ServiceError(502, "UPSTREAM_TOO_LARGE", "응답이 너무 큽니다.")
            if response.status_code >= 300:
                raise self._http_error(response)
            body = response.content.lstrip()
            if looks_like_html(body):
                raise ServiceError(502, "UPSTREAM_FORMAT", f"{self.title}: JSON·XML 대신 웹페이지(HTML)가 왔어요. "
                                                           "호출 주소가 바뀌었거나 인증키가 거부됐을 수 있어요.")
            if body.startswith(b"<"):
                data, fmt = xml_to_json(body), "xml"  # XML TO JSON 필수 변환
            else:
                try:
                    data, fmt = json.loads(body.decode(response.encoding or "utf-8", "replace")), "json"
                except ValueError as exc:
                    snippet = self._clean(body.decode("utf-8", "ignore"), 80)
                    kind = classify_result(None, snippet)
                    err = "UPSTREAM_AUTH" if kind == "auth" else "UPSTREAM_FORMAT"
                    raise ServiceError(502, err, f"{self.title}: JSON·XML 이 아닌 응답이에요 — {snippet}") from exc
            if isinstance(data, list):
                data = {"data": data}
            gw = gateway_error(data)  # 인증키·활용신청 오류는 HTTP 200 + 별도 XML 형식으로 오는 경우가 많음
            if gw:
                code = ("UPSTREAM_AUTH" if gw[0] in AUTH_ERROR_CODES else "UPSTREAM_QUOTA" if gw[0] in {"22", "23"}
                        else "UPSTREAM_PARAM" if gw[0] in {"10", "11"} else "UPSTREAM_ERROR")
                raise ServiceError(502, code, f"{self.title}: {gw[1] or 'GATEWAY_ERROR'}({gw[0]}) "
                                              f"{GATEWAY_ERROR_HINTS.get(gw[0], '')}".strip())
            items, total = self.normalize(data)
            result = OpenApiResult(self.source, self.title, items, total, fmt, self.license_note)
            self.cache.set(cache_key, result)
            logger.info("Open API 호출 성공 source=%s items=%d format=%s", self.source, len(items), fmt)
            return result
        except ServiceError:
            raise
        except XmlConversionError as exc:
            raise ServiceError(502, "UPSTREAM_XML", str(exc)) from exc
        except httpx.TimeoutException as exc:
            raise ServiceError(504, "UPSTREAM_TIMEOUT", f"{self.title} 응답 시간 초과") from exc
        except httpx.ProxyError as exc:
            logger.warning("Open API 프록시 차단 source=%s", self.source)
            raise ServiceError(502, "UPSTREAM_FAILED", f"{self.title} 호출 실패 — 프록시가 연결을 막았어요.") from exc
        except httpx.ConnectError as exc:
            # 예외 문자열에는 주소(키 포함)가 들어갈 수 있어 메시지에 넣지 않고 원인 종류만 알려 줍니다.
            tls = "CERTIFICATE_VERIFY_FAILED" in str(exc)
            logger.warning("Open API 연결 실패 source=%s tls=%s", self.source, tls)
            reason = "TLS 인증서를 확인하지 못했어요." if tls else "기관 서버에 연결하지 못했어요."
            raise ServiceError(502, "UPSTREAM_FAILED", f"{self.title} 호출 실패 — {reason}") from exc
        except Exception as exc:
            logger.exception("Open API 호출 실패 source=%s", self.source)
            raise ServiceError(502, "UPSTREAM_FAILED", f"{self.title} 호출 실패") from exc
        finally:
            logger.debug("Open API 호출 종료 source=%s", self.source)
