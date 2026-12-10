"""검색 API 호출기 — 예의(간격·User-Agent·maxlag)·시간 제한·호출 기록을 한 곳에서 처리합니다(Proxy 패턴).

자동 발견이 부르는 외부 API(MediaWiki Action API·Wikidata·Wikiquote·Gutendex·OpenAI·국립중앙도서관·공유(만료)저작물·
국회·외교부 Open API)와 출처 페이지 확인은 모두 이 호출기를 거칩니다.
그래서 '몇 번 불렀고, 몇 번 성공했고, 왜 실패했는지'가 빠짐없이 ``ApiCall`` 로 남고(대시보드 통계),
위키미디어 API 예절(한 번에 하나씩 차례로, 이름과 연락처가 담긴 User-Agent, maxlag)을 코드 한 곳에서 지킵니다.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

# 이름표는 대시보드와 같은 사전을 씁니다(app/services/crawler_labels.py) — 다시 내보냄
from app.services.crawler_labels import API_LABELS, REASON_LABELS

logger = logging.getLogger("crawler.discovery")

__all__ = ["API_LABELS", "REASON_LABELS", "ApiCall", "ApiPolicy", "PoliteApiClient", "classify_http_error", "is_xml",
           "mask_secrets", "normalize_mediawiki_xml", "parse_body"]


@dataclass
class ApiCall:
    """외부 호출 한 번의 기록(대시보드 crawl_api_calls 1행). 키·본문은 담지 않습니다."""

    api: str
    purpose: str
    status: str  # success | failure | skipped
    reason: str | None = None
    http_status: int | None = None
    duration_ms: int | None = None
    target: str | None = None
    called_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    response_format: str | None = None  # json | xml(XML 로 받아 JSON 으로 변환)


def classify_http_error(exc: BaseException | None = None, status: int | None = None) -> str:
    """예외·HTTP 상태를 실패 사유 코드로 바꿉니다."""
    if status is not None:
        if status == 429:
            return "rate_limited"
        if 400 <= status < 500:
            return "http_4xx"
        if status >= 500:
            return "http_5xx"
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.TransportError):
        return "network"
    if isinstance(exc, json.JSONDecodeError | ValueError):
        return "parse_error"
    return "error"


def is_xml(resp: httpx.Response) -> bool:
    """응답이 XML 인지(Content-Type 또는 첫 글자). HTML 오류 페이지는 XML 로 보지 않습니다."""
    ctype = resp.headers.get("Content-Type", "").lower()
    head = resp.content[:200].lstrip()
    if "html" in ctype or head[:15].lower().startswith(b"<!doctype html") or head[:5].lower().startswith(b"<html"):
        return False
    return "xml" in ctype or head.startswith(b"<")


def parse_body(resp: httpx.Response) -> Any:
    """응답 본문 → JSON(dict). XML 로 오면 JSON 으로 바꿉니다(XML → JSON, 외부 엔티티 차단 defusedxml).

    MediaWiki·Wikidata 는 ``format=json`` 을 보내도 오류 페이지나 중간 프록시가 XML 을 돌려줄 수 있어,
    Content-Type 이나 첫 글자로 XML 을 알아보고 공공 Open API 와 같은 변환기(app/openapi_clients/xml_json.py)를 씁니다.
    """
    if is_xml(resp):
        from app.openapi_clients.xml_json import xml_to_json

        return normalize_mediawiki_xml(xml_to_json(resp.content))
    return resp.json()


# MediaWiki XML 에서 '목록 한 칸'으로 쓰이는 요소 이름(<search><p …/><p …/></search> → "search": [ … ])
XML_LIST_ITEMS = frozenset({"p", "page", "pl", "entity", "rev", "claim", "property"})


def normalize_mediawiki_xml(data: Any) -> Any:
    """xml_to_json 결과를 MediaWiki ``format=json&formatversion=2`` 와 같은 모양으로 맞춥니다.

    - 바깥 ``<api>`` 껍데기를 벗깁니다: ``{"api": {"query": …}}`` → ``{"query": …}``
    - 속성 ``@title`` → ``title``, 값이 빈 속성(``missing=""``)은 JSON 과 같이 ``True``
    - 목록 요소 하나만 담은 컨테이너(``<search><p/>…</search>``)는 리스트로
    그래서 XML 로 받든 JSON 으로 받든 확인 코드(resolvers.py)는 같은 키로 읽습니다.
    """
    if isinstance(data, dict) and set(data) == {"api"}:
        data = data["api"]
    return _normalize(data)


def _normalize(value: Any) -> Any:
    """normalize_mediawiki_xml 의 재귀 본체."""
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    elements = [key for key in value if not key.startswith(("@", "#"))]
    if len(value) == 1 and len(elements) == 1 and elements[0] in XML_LIST_ITEMS:  # 목록 컨테이너
        only = _normalize(value[elements[0]])
        return only if isinstance(only, list) else [only]
    for key, item in value.items():
        if key.startswith("@"):
            out[key[1:]] = True if item == "" else item
        elif key == "#text":
            out["text"] = item
        else:
            out[key] = _normalize(item)
    return out


SECRET_QUERY = re.compile(r"(?i)\b(servicekey|service_key|cert_key|apikey|api_key|key|authkey|crtfc_key)=([^&\s\"']+)")


def mask_secrets(text: str) -> str:
    """URL·로그 문자열 속 인증키 쿼리 값(serviceKey·cert_key·KEY·apiKey …)을 *** 로 가립니다."""
    return SECRET_QUERY.sub(lambda m: f"{m.group(1)}=***", text)


class SecretQueryFilter(logging.Filter):
    """httpx 가 INFO 로 찍는 'HTTP Request: GET https://…?serviceKey=…' 줄에서 인증키를 가립니다.

    공공 Open API(국회·외교부·국립중앙도서관)는 인증키를 쿼리로 받으므로, 이 필터가 없으면 터미널·run.log 에 키가 남습니다.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """메시지와 인자를 가린 뒤 그대로 통과시킵니다."""
        try:
            if record.args:
                record.msg = mask_secrets(record.getMessage())
                record.args = None
            else:
                record.msg = mask_secrets(str(record.msg))
        except Exception:  # noqa: BLE001 — 로그 가리기 실패로 수집을 멈추지 않음
            record.msg = "(로그 메시지 가림)"
            record.args = None
        return True


def install_log_masking() -> None:
    """httpx·httpx2(openai SDK) 로거에 키 가림 필터를 한 번만 붙입니다."""
    for name in ("httpx", "httpx2", "httpcore"):
        target = logging.getLogger(name)
        if not any(isinstance(f, SecretQueryFilter) for f in target.filters):
            target.addFilter(SecretQueryFilter())


install_log_masking()


@dataclass
class ApiPolicy:
    """API 별 호출 정책(시간 제한·재시도·연속 실패 차단)."""

    timeout_s: float | None = None  # None 이면 호출기 기본값
    retries: int = 3  # maxlag·429·503 을 받았을 때 다시 시도하는 최대 횟수(Retry-After 를 지킴)
    breaker_threshold: int = 2  # 시간 초과·네트워크·5xx 가 연속 이만큼 나면 이번 실행 동안 이 API 를 건너뜀


class PoliteApiClient:
    """외부 검색 API 를 예의 바르게 부르고 결과를 기록하는 호출기.

    Args:
        user_agent: 이름과 연락처가 담긴 User-Agent(위키미디어 정책). sources.yaml 의 user_agent 를 씁니다.
        interval_s: 같은 호출기에서 연속 호출 사이 최소 간격(초). 위키미디어는 '차례로 하나씩'이면 안전하다고 안내합니다.
        transport: 테스트·오프라인 재현용 httpx 전송기(fixtures.FixtureTransport).
        policies: API 별 정책(예: gutendex 는 시간 제한 20초·연속 2번 실패하면 건너뜀).
        max_wait_s: Retry-After 를 지키며 쉴 때 한 번에 쉬는 최대 시간(초).

    2026-12-09 실행 로그의 실패 12건을 반영한 동작:
        - Wikidata maxlag(HTTP 200 + {"error":{"code":"maxlag"}}): 예전에는 5초 쉬고 1번만 다시 시도 → 이제 Retry-After 를 지키며
          최대 ``retries`` 번(5·10·20초 …, max_wait_s 까지) 다시 시도합니다.
        - Gutendex 시간 초과: 작품마다 15초씩 기다리던 것을 '연속 2번 실패하면 이번 실행 동안 건너뜀(circuit_open)'으로 바꿔
          나머지 작품은 바로 Wikidata 로 넘어갑니다.
    """

    def __init__(self, user_agent: str, interval_s: float = 1.0, timeout_s: float = 15.0,
                 transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep,
                 policies: dict[str, ApiPolicy] | None = None, max_wait_s: float = 30.0) -> None:
        """호출기를 만듭니다."""
        self.calls: list[ApiCall] = []
        self.interval_s = max(0.0, interval_s)
        self.timeout_s = timeout_s
        self.policies = policies or {}
        self.max_wait_s = max(1.0, max_wait_s)
        self._sleep = sleep
        self._last = 0.0
        self._fails: dict[str, int] = {}
        self._open: set[str] = set()
        self._client = httpx.Client(headers={"User-Agent": user_agent, "Accept": "application/json"},
                                    timeout=timeout_s, follow_redirects=True, transport=transport)

    def close(self) -> None:
        """연결을 닫습니다."""
        self._client.close()

    def policy(self, api: str) -> ApiPolicy:
        """API 정책(없으면 기본값)."""
        return self.policies.get(api) or ApiPolicy()

    def is_open(self, api: str) -> bool:
        """연속 실패로 이번 실행 동안 건너뛰는 API 인지."""
        return api in self._open

    def record(self, call: ApiCall) -> None:
        """호출 기록을 남깁니다(OpenAI 처럼 다른 SDK 로 부른 호출도 여기에 모읍니다)."""
        self.calls.append(call)
        logger.info("API %s/%s %s%s %s", call.api, call.purpose, call.status,
                    f"({call.reason})" if call.reason else "", mask_secrets(call.target or "")[:60])

    def _wait_turn(self) -> None:
        """직전 호출과의 간격을 지킵니다."""
        gap = self.interval_s - (time.monotonic() - self._last)
        if gap > 0:
            self._sleep(gap)

    def _backoff(self, attempt: int, retry_after: str | None) -> float:
        """다시 시도하기 전 쉴 시간: Retry-After(초) 가 있으면 그 값, 없으면 5·10·20초 … (최대 max_wait_s)."""
        base = float(retry_after) if retry_after and retry_after.strip().isdigit() else 5.0 * (2 ** (attempt - 1))
        return min(max(base, 1.0), self.max_wait_s)

    def _note(self, api: str, reason: str | None) -> None:
        """연속 실패 수를 세고, 기준을 넘으면 이번 실행 동안 이 API 를 건너뜁니다(Circuit Breaker)."""
        if reason in {"timeout", "network", "http_5xx"}:
            self._fails[api] = self._fails.get(api, 0) + 1
            if self._fails[api] >= max(1, self.policy(api).breaker_threshold) and api not in self._open:
                self._open.add(api)
                logger.warning("%s 이(가) 연속 %s번 응답하지 않아 이번 실행에서는 건너뛰어요(다른 확인 API 로 넘어감).",
                               api, self._fails[api])
        elif reason is None:
            self._fails[api] = 0

    def skip(self, api: str, purpose: str, target: str, reason: str = "circuit_open") -> None:
        """호출하지 않고 '건너뜀'으로 기록합니다(대시보드 건너뜀 수)."""
        self.record(ApiCall(api, purpose, "skipped", reason, target=target))

    def get_json(self, api: str, purpose: str, url: str, params: dict[str, Any], target: str,
                 judge: Callable[[Any], str | None] | None = None,
                 error_of: Callable[[Any], str | None] | None = None) -> Any | None:
        """GET 으로 JSON 을 받아 돌려줍니다. 실패하면 사유를 기록하고 None.

        Args:
            judge: 응답을 보고 '쓸모없는 응답'이면 실패 사유 코드(예: not_found)를 돌려주는 함수.
                   사유가 있으면 실패로 기록하되 응답은 그대로 돌려줍니다(호출한 쪽이 판단에 쓰도록).
            error_of: 기관 결과코드(HTTP 200 안의 오류)를 사유 코드로 바꾸는 함수(공공 Open API 용). 사유가 있으면 실패·None.
        """
        if api in self._open:
            self.skip(api, purpose, target)
            return None
        policy = self.policy(api)
        attempt = 0
        while True:
            self._wait_turn()
            started = time.monotonic()
            status: int | None = None
            try:
                resp = self._client.get(url, params=params, timeout=policy.timeout_s or self.timeout_s)
                status = resp.status_code
                self._last = time.monotonic()
                retry_after = resp.headers.get("Retry-After")
                if status in {429, 503} and attempt < policy.retries:
                    attempt += 1
                    wait = self._backoff(attempt, retry_after)
                    logger.info("%s 이(가) 잠시 쉬어 달래요(HTTP %s) — %.0f초 뒤 다시(%s/%s)", api, status, wait, attempt,
                                policy.retries)
                    self._sleep(wait)
                    continue
                resp.raise_for_status()
                data = parse_body(resp)
                if isinstance(data, dict) and isinstance(data.get("error"), dict):
                    code = str(data["error"].get("code") or "")
                    if code == "maxlag" and attempt < policy.retries:  # 위키미디어 서버 복제 지연: Retry-After 를 지키며 다시
                        attempt += 1
                        wait = self._backoff(attempt, retry_after)
                        logger.info("%s 서버 지연(maxlag) — %.0f초 뒤 다시(%s/%s)", api, wait, attempt, policy.retries)
                        self._sleep(wait)
                        continue
                    if code in {"missingtitle", "nosuchsection", "invalidtitle", "no-such-entity"}:  # 문서 없음 = 결과 없음
                        self._note(api, None)
                        self._fail(api, purpose, "not_found", status, started, target)
                        return None
                    raise ValueError(f"API 오류 응답: {code}")
                failed = error_of(data) if error_of else None
                if failed:
                    self._note(api, None)
                    self._fail(api, purpose, failed, status, started, target)
                    return None
                reason = judge(data) if judge else None
                self._note(api, None)
                self.record(ApiCall(api, purpose, "failure" if reason else "success", reason, status,
                                    int((time.monotonic() - started) * 1000), target,
                                    response_format="xml" if is_xml(resp) else "json"))
                return data
            except httpx.HTTPStatusError as exc:
                reason = classify_http_error(exc, status)
                self._note(api, reason)
                self._fail(api, purpose, reason, status, started, target)
                return None
            except ValueError as exc:
                reason = "server_busy" if "maxlag" in str(exc) else "parse_error"
                self._fail(api, purpose, reason, status, started, target)
                return None
            except httpx.HTTPError as exc:
                reason = classify_http_error(exc)
                self._note(api, reason)
                self._fail(api, purpose, reason, status, started, target)
                return None
            finally:
                self._last = time.monotonic()

    def get_page(self, api: str, purpose: str, url: str, target: str, max_bytes: int = 3_000_000
                 ) -> tuple[bytes, str, str] | None:
        """출처 페이지를 받아 (본문 바이트, Content-Type, 최종 URL)을 돌려줍니다(2단계 확인용, 저장하지 않음).

        robots.txt·허용 도메인 확인은 호출한 쪽(verifiers.py)이 먼저 합니다. 실패하면 사유를 기록하고 None.
        """
        if api in self._open:
            self.skip(api, purpose, target)
            return None
        self._wait_turn()
        started = time.monotonic()
        status: int | None = None
        try:
            with self._client.stream("GET", url, headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
                                     timeout=self.policy(api).timeout_s or self.timeout_s) as resp:
                status = resp.status_code
                resp.raise_for_status()
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > max_bytes:
                        break
                    chunks.append(chunk)
                body = b"".join(chunks)
                ctype = resp.headers.get("Content-Type", "")
                final = str(resp.url)
            self._note(api, None)
            self.record(ApiCall(api, purpose, "success", None, status, int((time.monotonic() - started) * 1000),
                                target))
            return body, ctype, final
        except httpx.HTTPStatusError as exc:
            reason = classify_http_error(exc, status)
            self._note(api, reason)
            self._fail(api, purpose, reason, status, started, target)
            return None
        except httpx.HTTPError as exc:
            reason = classify_http_error(exc)
            self._note(api, reason)
            self._fail(api, purpose, reason, status, started, target)
            return None
        finally:
            self._last = time.monotonic()

    def _fail(self, api: str, purpose: str, reason: str, status: int | None, started: float, target: str) -> None:
        """실패를 기록합니다(경고 로그 1줄 — 사유 코드만, 응답 본문은 남기지 않음)."""
        self.record(ApiCall(api, purpose, "failure", reason, status, int((time.monotonic() - started) * 1000), target))
