"""Open API 관문(Facade) — 모든 호출 경로가 같은 순서로 지나갑니다.

    호출자: 연동 점검 · Open API 프록시(로그인 사용자) · AI 에이전트(MCP, 서비스 키) · 화면 '참고' · 예열 명령
            (웹크롤러 자동 발견은 별도 프로세스라 같은 기록기 PublicDataRecorder 를 직접 씀)

    1 요청변수 검증(기존 클라이언트의 화이트리스트 정규식 — SSRF·인젝션 차단)
    2 질의 캐시(DB): '참고'·예열처럼 같은 요청을 되풀이하는 호출은 저장된 결과로 대신(서버가 여러 대여도 공유)
    3 하루 상한: 소스별 오늘 호출 수가 상한이면 부르지 않음(있으면 저장된 지난 데이터로 대신)
    4 호출: 기존 OpenApiRegistry(템플릿 메서드: 검증→요청→XML→JSON→정규화, 1시간 메모리 캐시 그대로)
    5 기록·저장: openapi_calls 1행 + 응답 항목 중복 검사 후 openapi_items 저장(저장 정책에 따라)
    6 기관 장애·하루 상한: 저장된 지난 결과가 있으면 stale=True 로 대신 돌려줌, 없으면 원래 오류 그대로
      (연동 점검은 실제 상태를 보여 줘야 하므로 대신하지 않음). 저장한 응답은 질의 캐시도 함께 새로 씀

디자인 패턴:
    - 퍼사드(Facade): 호출자는 ``fetch`` 하나만 압니다.
    - 프록시(Proxy): 메모리 캐시(기존) 앞에 DB 질의 캐시·하루 상한을 둡니다(실제 호출 접근 제어).
    - 전략(Strategy): 저장 정책·중복 키는 catalog 의 표가 정합니다.
MySQL 이 아니면(개발 메모리 모드) 기록·저장·DB 캐시 없이 기존 호출만 합니다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

from app.core.errors import ServiceError
from app.openapi_clients.base import OpenApiResult
from app.openapi_clients.registry import OpenApiRegistry
from app.public_data import catalog
from app.public_data.repository import (
    CallRecord,
    PublicDataRecorder,
    PublicDataRepository,
)

logger = logging.getLogger(__name__)

# ServiceError 코드 → 대시보드 사유 코드(건너뜀은 기관을 부르지 않은 경우)
ERROR_REASON: dict[str, tuple[str, str]] = {
    "API_KEY_MISSING": ("skipped", "key_missing"),
    "OP_NOT_CONFIGURED": ("skipped", "op_not_configured"),
    "QUOTA_GUARD": ("skipped", "quota_guard"),
    "UPSTREAM_AUTH": ("failure", "auth_failed"),
    "UPSTREAM_QUOTA": ("failure", "rate_limited"),
    "UPSTREAM_PARAM": ("failure", "param_error"),
    "UPSTREAM_TIMEOUT": ("failure", "timeout"),
    "UPSTREAM_FAILED": ("failure", "network"),
    "UPSTREAM_HTTP": ("failure", "http_error"),
    "UPSTREAM_FORMAT": ("failure", "bad_response"),
    "UPSTREAM_XML": ("failure", "bad_response"),
    "UPSTREAM_TOO_LARGE": ("failure", "too_large"),
    "UPSTREAM_ERROR": ("failure", "upstream_error"),
    "HOST_NOT_ALLOWED": ("skipped", "host_blocked"),
}


def params_hash(source: str, clean: dict[str, str]) -> str:
    """키를 뺀 요청변수의 해시(SHA1 40자). 검색어 원문은 어디에도 저장하지 않습니다."""
    text = source + "|" + json.dumps(clean, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()


@dataclass
class GatewayResult:
    """관문 결과(기존 OpenApiResult + 저장·캐시 정보)."""

    source: str
    title: str
    service: str
    items: list[dict[str, Any]]
    total: int | None
    raw_format: str
    license_note: str
    fetched_at: datetime
    origin: str = "upstream"  # upstream | memory | db
    stale: bool = False
    new_items: int = 0
    changed_items: int = 0
    duplicate_items: int = 0
    item_ids: list[int] = field(default_factory=list)
    error: str | None = None  # stale 일 때 원래 오류 코드

    def to_dict(self) -> dict[str, Any]:
        """프록시 응답: 기존 필드(source·title·items·total·raw_format·license_note·fetched_at·cached) + 저장 정보."""
        return {"source": self.source, "title": self.title, "items": self.items, "total": self.total,
                "raw_format": self.raw_format, "license_note": self.license_note,
                "fetched_at": self.fetched_at.timestamp(), "cached": self.origin != "upstream",
                "service": self.service, "stale": self.stale,
                "stored": {"new": self.new_items, "changed": self.changed_items, "duplicate": self.duplicate_items}}


class OpenApiGateway:
    """Open API 관문."""

    def __init__(self, registry: OpenApiRegistry, repo: PublicDataRepository | None, *, store_enabled: bool = True,
                 limits: dict[str, int] | None = None, retention_days: int = 400, tz: tzinfo = timezone.utc) -> None:
        """레지스트리(기존 클라이언트)·저장소(없으면 기록·저장 생략)·하루 상한·하루 경계 시간대."""
        self.registry = registry
        self.repo = repo
        self.recorder = PublicDataRecorder(repo, store_enabled, retention_days) if repo is not None else None
        self.limits = limits if limits is not None else catalog.daily_limits()
        self.tz = tz

    @property
    def persistent(self) -> bool:
        """DB 에 기록·저장하는지."""
        return self.repo is not None

    def has_key(self, source: str) -> bool:
        """인증키 설정 여부."""
        client = self.registry.clients.get(source)
        return bool(client and client.api_key)

    def _midnight(self, now: datetime) -> datetime:
        """오늘 0시(화면 시간대) — 하루 상한의 기준."""
        local = now.astimezone(self.tz)
        return local.replace(hour=0, minute=0, second=0, microsecond=0)

    async def fetch(self, source: str, params: dict[str, Any], *, caller: str, use_cache: bool = True,
                    query_ttl: timedelta | None = None) -> GatewayResult:
        """관문 한 번 통과.

        Args:
            source: Open API 소스 이름.
            params: 요청변수(검증 전).
            caller: integration | proxy | agent | reference | warmup.
            use_cache: False 면 메모리·DB 캐시를 건너뜀(연동 점검).
            query_ttl: 주면 DB 질의 캐시를 씀(같은 요청은 이 시간 동안 저장된 결과로).

        Raises:
            ServiceError: 기존 레지스트리와 같은 오류(지난 데이터로 대신할 수 없을 때).
        """
        client = self.registry.clients.get(source)
        if client is None:
            raise ServiceError(404, "UNKNOWN_SOURCE", "알 수 없는 Open API 소스입니다.")
        clean = client.validate_params(params)  # 422 — 기관을 부르기 전에 막음(기록하지 않음)
        dataset = catalog.dataset_of(source, clean)
        p_hash = params_hash(source, clean)
        meta = catalog.info(source)
        now = datetime.now(timezone.utc)
        stored: dict[str, Any] | None = None
        loaded = False
        if self.repo is not None and query_ttl is not None:
            stored, loaded = await self._load_query(dataset, p_hash), True
            if use_cache and stored and stored["expires_at_utc"] >= now.replace(tzinfo=None):
                return await self._from_store(stored, meta, client.title, client.license_note, stale=False)
        fallback = self.repo is not None and caller != "integration"  # 연동 점검은 실제 상태를 보여 줘야 해서 대신하지 않음
        limit = self.limits.get(source, 0)
        if self.repo is not None and limit > 0:
            used = await asyncio.to_thread(self.repo.calls_since, source, self._midnight(now))
            if used >= limit:
                if fallback and not loaded:
                    stored, loaded = await self._load_query(dataset, p_hash), True
                await self._record(source, dataset, caller, "skipped", "quota_guard", None, None, p_hash, [], clean,
                                   client, stale=bool(fallback and stored))
                if fallback and stored:
                    return await self._from_store(stored, meta, client.title, client.license_note, stale=True,
                                                  error="QUOTA_GUARD")
                raise ServiceError(429, "QUOTA_GUARD", f"{client.title} 오늘 호출 상한({limit}회)에 닿았어요. 내일 다시 불러요.")
        started = time.perf_counter()
        try:
            result: OpenApiResult = await self.registry.fetch(source, clean, use_cache=use_cache)
        except ServiceError as exc:
            status, reason = ERROR_REASON.get(exc.code, ("failure", "error"))
            http = exc.status_code if status == "failure" else None
            if fallback and not loaded and status == "failure":
                stored, loaded = await self._load_query(dataset, p_hash), True
            usable = bool(fallback and stored and status == "failure")
            await self._record(source, dataset, caller, status, reason, http, _ms(started), p_hash, [], clean, client,
                               stale=usable)
            if usable and stored:
                logger.warning("Open API 장애 — 저장된 지난 데이터로 대신 source=%s code=%s", source, exc.code)
                return await self._from_store(stored, meta, client.title, client.license_note, stale=True, error=exc.code)
            raise
        if result.cached:  # 메모리 캐시(기관을 부르지 않음) — 기록하지 않음
            return GatewayResult(source, result.title, meta.service, result.items, result.total, result.raw_format,
                                 result.license_note, datetime.fromtimestamp(result.fetched_at, timezone.utc),
                                 origin="memory")
        saved = await self._record(source, dataset, caller, "success", None, 200, _ms(started), p_hash, result.items,
                                   clean, client, result.raw_format)
        if self.repo is not None and saved is not None and saved.item_ids:
            # 저장한 응답은 질의 캐시도 새로 씀 — 다음 '참고'는 DB 로, 기관 장애 때는 지난 데이터로 대신(모든 경로 공통)
            ttl = query_ttl if query_ttl is not None else timedelta(hours=meta.query_ttl_hours)
            try:
                await asyncio.to_thread(self.repo.put_query, dataset, p_hash, source, saved.item_ids, result.total,
                                        result.raw_format, now, ttl)
            except Exception:
                logger.exception("질의 캐시 저장 실패 source=%s", source)
        return GatewayResult(source, result.title, meta.service, result.items, result.total, result.raw_format,
                             result.license_note, now, new_items=saved.new if saved else 0,
                             changed_items=saved.changed if saved else 0,
                             duplicate_items=saved.duplicate if saved else 0,
                             item_ids=saved.item_ids if saved else [])

    async def _load_query(self, dataset: str, p_hash: str) -> dict[str, Any] | None:
        """저장된 질의 결과(없거나 읽기 실패면 None — 조회를 막지 않음)."""
        if self.repo is None:
            return None
        try:
            return await asyncio.to_thread(self.repo.get_query, dataset, p_hash)
        except Exception:
            logger.exception("질의 캐시 읽기 실패 dataset=%s", dataset)
            return None

    async def _record(self, source: str, dataset: str, caller: str, status: str, reason: str | None,
                      http_status: int | None, duration_ms: int | None, p_hash: str, items: list[dict[str, Any]],
                      params: dict[str, Any], client: Any, fmt: str | None = None, *, stale: bool = False) -> Any:
        """기록·저장(스레드에서). MySQL 이 아니면 아무것도 하지 않음."""
        if self.recorder is None:
            return None
        call = CallRecord(source, dataset, caller, status, reason, http_status, duration_ms, fmt, p_hash[:16],
                          stale=stale)
        return await asyncio.to_thread(self.recorder.record, call, items, params, client.license_note,
                                       str(getattr(client, "api_key", "") or ""))

    async def _from_store(self, stored: dict[str, Any], meta: catalog.SourceInfo, title: str, license_note: str, *,
                          stale: bool, error: str | None = None) -> GatewayResult:
        """DB 에 저장된 질의 결과로 응답을 만듭니다."""
        rows = await asyncio.to_thread(self.repo.items_by_ids, list(stored.get("item_ids") or []))  # type: ignore[union-attr]
        fetched = stored["fetched_at_utc"]
        fetched = fetched.replace(tzinfo=timezone.utc) if isinstance(fetched, datetime) else datetime.now(timezone.utc)
        return GatewayResult(stored["source"], title, meta.service, [r["payload"] for r in rows], stored.get("total"),
                             str(stored.get("raw_format") or "json"), license_note, fetched, origin="db", stale=stale,
                             item_ids=[int(r["item_id"]) for r in rows], error=error)


def _ms(started: float) -> int:
    """걸린 시간(ms)."""
    return int((time.perf_counter() - started) * 1000)


def build_gateway(settings: Any, registry: OpenApiRegistry, pool: Any | None) -> OpenApiGateway:
    """설정·저장소로 관문을 만듭니다(팩토리 메서드)."""
    from app.services.crawl_scheduler import resolve_timezone

    repo = PublicDataRepository(pool) if pool is not None else None
    return OpenApiGateway(registry, repo, store_enabled=bool(getattr(settings, "public_data_store", True)),
                          limits=catalog.daily_limits(str(getattr(settings, "public_data_daily_limits", "") or "")),
                          retention_days=int(getattr(settings, "public_data_call_retention_days", 400) or 400),
                          tz=resolve_timezone(str(getattr(settings, "crawl_timezone", "Asia/Seoul"))))
