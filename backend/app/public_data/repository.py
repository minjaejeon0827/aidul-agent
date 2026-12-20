"""공공 데이터 MySQL 저장소(Repository) — 호출 기록·항목 저장(중복 검사)·질의 캐시.

표(app/db/schema.sql):
    openapi_calls   : Open API 호출 1번 = 1행(호출 경로·결과·사유·받은 항목/새 항목/바뀐 항목/중복 수). 키·검색어 원문 없음
    openapi_items   : 응답 항목 1개 = 1행. UNIQUE(dataset, item_key) 로 같은 항목은 한 번만 저장
    openapi_queries : '참고'·예열용 질의 캐시(요청변수 해시 → 항목 ID 목록, 만료 시각). 서버가 여러 대여도 공유

중복 검사(항목 단위, 한 트랜잭션):
    1) 응답 항목마다 고유 키(기관 키 또는 내용 해시)와 내용 해시를 계산
    2) (dataset, item_key) 로 이미 있는지 한 번에 조회
    3) 없음 → INSERT(새 항목) / 있음 + 해시 같음 → 저장하지 않고 '마지막 확인 시각·본 횟수'만 갱신(중복)
       / 있음 + 해시 다름 → 내용 갱신·바뀐 횟수 +1(바뀐 항목)

모든 SQL 은 ``%s`` 바인딩만 씁니다(문자열로 SQL 을 만들지 않음 — 자리표시자 개수만 코드에서 만듦).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from app.public_data import catalog

logger = logging.getLogger(__name__)

CHUNK = 200


def to_db(moment: datetime) -> datetime:
    """aware → UTC naive(DATETIME 컬럼)."""
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def url_hash(url: str | None) -> str | None:
    """원문 주소 해시(문장 출처 주소로 원문 기록을 찾을 때)."""
    return hashlib.sha1(url.encode("utf-8"), usedforsecurity=False).hexdigest() if url else None


@dataclass
class SaveResult:
    """항목 저장 결과(중복 검사 결과)."""

    received: int = 0
    new: int = 0
    changed: int = 0
    duplicate: int = 0
    item_ids: list[int] = field(default_factory=list)


@dataclass
class CallRecord:
    """호출 1번의 기록(openapi_calls 1행)."""

    source: str
    dataset: str
    caller: str
    status: str  # success | failure | skipped
    reason: str | None = None
    http_status: int | None = None
    duration_ms: int | None = None
    response_format: str | None = None
    params_hash: str | None = None
    called_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    saved: SaveResult = field(default_factory=SaveResult)
    stale: bool = False


class PublicDataRepository:
    """openapi_calls·openapi_items·openapi_queries 읽기·쓰기."""

    def __init__(self, pool: Any) -> None:
        """MySQL 풀(app.db.mysql.MySQLPool)."""
        self.pool = pool

    # ── 항목 저장(중복 검사) ─────────────────────────────────────
    def save_items(self, source: str, dataset: str, items: list[dict[str, Any]], caller: str,
                   license_note: str | None, now: datetime, api_key: str = "") -> SaveResult:
        """응답 항목을 중복 검사 후 새 항목·바뀐 항목만 저장합니다.

        Args:
            source: Open API 소스.
            dataset: 소스(+종류) — 중복 검사 범위.
            items: 정규화된 응답 항목.
            caller: 처음 받은 경로(integration·proxy·agent·reference·crawler·warmup).
            license_note: 이용 조건(화면 표시용).
            now: 받은 시각.
            api_key: 응답에 키가 섞여 오면 가리기 위한 값(저장하지 않음).

        Returns:
            SaveResult(받은·새·바뀐·중복 수, 항목 ID — 응답 순서).
        """
        result = SaveResult(received=len(items))
        rows: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            payload, truncated = catalog.trim_payload(raw, api_key)
            key = catalog.item_key(source, payload)
            if key in rows:
                result.duplicate += 1  # 같은 응답 안에서 겹친 항목
            else:
                order.append(key)
            title, subtitle, url = catalog.describe(source, payload)
            rows[key] = {"payload": payload, "hash": catalog.content_hash(payload), "title": title,
                         "subtitle": subtitle or None, "url": url, "truncated": truncated}
        if not rows:
            return result
        stamp = to_db(now)
        try:
            with self.pool.connection() as conn, conn.cursor() as cur:
                existing = self._existing(cur, dataset, list(rows))
                new_rows, touch_ids, changed_rows = [], [], []
                for key, row in rows.items():
                    found = existing.get(key)
                    if found is None:
                        new_rows.append((source, dataset, key, row["hash"], row["title"], row["subtitle"], row["url"],
                                         url_hash(row["url"]), json.dumps(row["payload"], ensure_ascii=False, default=str),
                                         int(row["truncated"]), (license_note or "")[:200] or None, caller, stamp, stamp))
                    elif found["content_hash"] == row["hash"]:
                        touch_ids.append(int(found["item_id"]))
                    else:
                        changed_rows.append((row["hash"], row["title"], row["subtitle"], row["url"], url_hash(row["url"]),
                                             json.dumps(row["payload"], ensure_ascii=False, default=str),
                                             int(row["truncated"]), stamp, stamp, int(found["item_id"])))
                if new_rows:
                    inserted = cur.executemany(
                        "INSERT IGNORE INTO openapi_items (source, dataset, item_key, content_hash, title, subtitle, url, "
                        "url_hash, payload, payload_truncated, license_note, first_caller, first_seen_at_utc, "
                        "last_seen_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", new_rows)
                    result.new = int(inserted or 0)
                    result.duplicate += len(new_rows) - result.new  # 동시에 다른 서버가 먼저 넣은 경우
                for start in range(0, len(touch_ids), CHUNK):
                    part = touch_ids[start:start + CHUNK]
                    marks = ",".join(["%s"] * len(part))
                    cur.execute(f"UPDATE openapi_items SET last_seen_at_utc=%s, seen_count=seen_count+1 "  # nosec B608
                                f"WHERE item_id IN ({marks})", [stamp, *part])
                result.duplicate += len(touch_ids)
                if changed_rows:
                    cur.executemany(
                        "UPDATE openapi_items SET content_hash=%s, title=%s, subtitle=%s, url=%s, url_hash=%s, payload=%s, "
                        "payload_truncated=%s, changed_at_utc=%s, last_seen_at_utc=%s, seen_count=seen_count+1, "
                        "change_count=change_count+1 WHERE item_id=%s", changed_rows)
                    result.changed = len(changed_rows)
                ids = self._existing(cur, dataset, order)
                result.item_ids = [int(ids[k]["item_id"]) for k in order if k in ids]
        except Exception:
            logger.exception("공공 데이터 항목 저장 실패 source=%s dataset=%s", source, dataset)
            raise
        finally:
            logger.debug("공공 데이터 저장 source=%s 받음=%d 새=%d 바뀜=%d 중복=%d", source, result.received, result.new,
                         result.changed, result.duplicate)
        return result

    @staticmethod
    def _existing(cur: Any, dataset: str, keys: list[str]) -> dict[str, dict[str, Any]]:
        """(dataset, item_key) 로 이미 있는 항목 조회(청크 단위)."""
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(keys), CHUNK):
            part = keys[start:start + CHUNK]
            marks = ",".join(["%s"] * len(part))
            cur.execute(f"SELECT item_id, item_key, content_hash FROM openapi_items "  # nosec B608 - 자리표시자만 만듦
                        f"WHERE dataset=%s AND item_key IN ({marks})", [dataset, *part])
            for row in cur.fetchall():
                found[str(row["item_key"])] = row
        return found

    # ── 호출 기록 ───────────────────────────────────────────────
    def record_call(self, call: CallRecord) -> None:
        """호출 1번 = openapi_calls 1행(검색어 원문·키 없이)."""
        s = call.saved
        self.pool.execute(
            "INSERT INTO openapi_calls (called_at_utc, source, dataset, caller, status, reason, http_status, duration_ms, "
            "response_format, params_hash, items, new_items, changed_items, dup_items, stale) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (to_db(call.called_at), call.source, call.dataset[:48], call.caller, call.status, (call.reason or None),
             call.http_status, call.duration_ms, call.response_format, call.params_hash, s.received, s.new, s.changed,
             s.duplicate, int(call.stale)))

    def calls_since(self, source: str, since: datetime) -> int:
        """하루 상한 확인: since 이후 실제로 기관을 부른 횟수(성공+실패)."""
        row = self.pool.fetch_one("SELECT COUNT(*) AS n FROM openapi_calls WHERE source=%s AND called_at_utc >= %s "
                                  "AND status IN ('success','failure')", (source, to_db(since)))
        return int(row["n"] or 0) if row else 0

    def prune_calls(self, before: datetime) -> int:
        """보관 기간이 지난 호출 기록 삭제(한 번에 최대 5000행)."""
        return self.pool.execute("DELETE FROM openapi_calls WHERE called_at_utc < %s LIMIT 5000", (to_db(before),))

    # ── 질의 캐시 ───────────────────────────────────────────────
    def get_query(self, dataset: str, params_hash: str) -> dict[str, Any] | None:
        """저장된 질의 결과(만료 여부와 상관없이 — 지난 데이터로도 씀)."""
        row = self.pool.fetch_one("SELECT dataset, params_hash, source, item_ids, total, raw_format, fetched_at_utc, "
                                  "expires_at_utc FROM openapi_queries WHERE dataset=%s AND params_hash=%s",
                                  (dataset, params_hash))
        if row and isinstance(row.get("item_ids"), (str, bytes)):
            row["item_ids"] = json.loads(row["item_ids"])
        return row

    def put_query(self, dataset: str, params_hash: str, source: str, item_ids: list[int], total: int | None,
                  raw_format: str | None, now: datetime, ttl: timedelta) -> None:
        """질의 결과 저장(같은 질의면 덮어씀)."""
        self.pool.execute(
            "INSERT INTO openapi_queries (dataset, params_hash, source, item_ids, total, raw_format, fetched_at_utc, "
            "expires_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE item_ids=VALUES(item_ids), "
            "total=VALUES(total), raw_format=VALUES(raw_format), fetched_at_utc=VALUES(fetched_at_utc), "
            "expires_at_utc=VALUES(expires_at_utc)",
            (dataset, params_hash, source, json.dumps(item_ids[:500]), total, raw_format, to_db(now), to_db(now + ttl)))

    # ── 항목 읽기 ───────────────────────────────────────────────
    def items_by_ids(self, ids: list[int]) -> list[dict[str, Any]]:
        """항목 ID 순서대로(payload 는 dict 로)."""
        if not ids:
            return []
        found: dict[int, dict[str, Any]] = {}
        for start in range(0, len(ids), CHUNK):
            part = [int(i) for i in ids[start:start + CHUNK]]
            marks = ",".join(["%s"] * len(part))
            for row in self.pool.fetch_all(f"SELECT * FROM openapi_items WHERE item_id IN ({marks})", part):  # nosec B608
                found[int(row["item_id"])] = _decode(row)
        return [found[i] for i in (int(x) for x in ids) if i in found]

    def items_in_dataset(self, dataset: str, limit: int = 500) -> list[dict[str, Any]]:
        """한 데이터셋의 항목(최근 확인 순) — 그림 놀이 '주니어 직업' 맞추기처럼 서버 안에서만 비교할 때."""
        rows = self.pool.fetch_all("SELECT * FROM openapi_items WHERE dataset=%s ORDER BY last_seen_at_utc DESC LIMIT %s",
                                   (dataset, int(limit)))
        return [_decode(r) for r in rows]

    def record_usage(self, usage_type: str, item_ids: list[int] | None = None,
                     keys: list[tuple[str, str]] | None = None) -> int:
        """화면 '참고'에 보인 항목의 데이터 활용 기록(2026-12-20) — 「공공 데이터」 게시판 '데이터 활용' 칸.

        Args:
            usage_type: quote_reference(오늘의 문장 '참고') | drawing_reference(무슨 그림일까? '참고').
            item_ids: 이미 아는 항목 id.
            keys: (dataset, item_key) — 방금 받은 응답 항목(같은 키의 저장 행을 찾아 기록).
        """
        from app.db.data_usage import DataUsageRepository

        ids = {int(i) for i in (item_ids or []) if i}
        try:
            by_dataset: dict[str, list[str]] = {}
            for dataset, key in keys or []:
                by_dataset.setdefault(dataset, []).append(key)
            for dataset, wanted in by_dataset.items():
                wanted = list(dict.fromkeys(wanted))[:50]
                marks = ",".join(["%s"] * len(wanted))
                rows = self.pool.fetch_all(
                    f"SELECT item_id FROM openapi_items WHERE dataset=%s AND item_key IN ({marks})",  # nosec B608 - 자리표시자만 조립
                    [dataset, *wanted])
                ids.update(int(r["item_id"]) for r in rows)
        except Exception:  # 기록 실패가 '참고'를 막지 않게
            logger.warning("참고 항목 id 찾기 실패 usage=%s", usage_type, exc_info=True)
        return DataUsageRepository(self.pool).record("openapi_item", sorted(ids), usage_type)

    def item_by_url(self, url: str) -> dict[str, Any] | None:
        """원문 주소가 같은 항목(문장 출처가 국회 회의록·외교부 연설이면 원문 기록 '참고')."""
        row = self.pool.fetch_one("SELECT * FROM openapi_items WHERE url_hash=%s ORDER BY last_seen_at_utc DESC LIMIT 1",
                                  (url_hash(url),))
        return _decode(row) if row else None


def _decode(row: dict[str, Any]) -> dict[str, Any]:
    """payload JSON 문자열 → dict."""
    out = dict(row)
    if isinstance(out.get("payload"), (str, bytes)):
        try:
            out["payload"] = json.loads(out["payload"])
        except ValueError:
            out["payload"] = {}
    return out


class PublicDataRecorder:
    """호출 기록 + 항목 저장을 한 번에(관문·웹크롤러 다리가 함께 씀). 실패해도 본 흐름을 막지 않습니다."""

    PRUNE_EVERY = timedelta(hours=1)

    def __init__(self, repo: PublicDataRepository, store_enabled: bool = True, retention_days: int = 400) -> None:
        """저장소·저장 여부·보관 일수."""
        self.repo = repo
        self.store_enabled = store_enabled
        self.retention = timedelta(days=max(30, retention_days))
        self._last_prune: datetime | None = None

    def record(self, call: CallRecord, items: list[dict[str, Any]] | None = None, params: dict[str, Any] | None = None,
               license_note: str | None = None, api_key: str = "") -> SaveResult:
        """항목 저장(정책 허용 시) → 호출 기록. 예외는 로그만 남기고 삼킵니다(조회·추천을 멈추지 않음)."""
        saved = SaveResult(received=len(items or []))
        try:
            if items and self.store_enabled and catalog.store_policy(call.source, params, call.caller):
                saved = self.repo.save_items(call.source, call.dataset, items, call.caller, license_note, call.called_at,
                                             api_key)
            call.saved = saved
            self.repo.record_call(call)
            self._maybe_prune(call.called_at)
        except Exception:
            logger.exception("공공 데이터 기록 실패 source=%s caller=%s", call.source, call.caller)
        return saved

    def _maybe_prune(self, now: datetime) -> None:
        """한 시간에 한 번 오래된 호출 기록 정리."""
        if self._last_prune and now - self._last_prune < self.PRUNE_EVERY:
            return
        self._last_prune = now
        try:
            removed = self.repo.prune_calls(now - self.retention)
            if removed:
                logger.info("공공 데이터 호출 기록 %d행 정리(보관 %d일)", removed, self.retention.days)
        except Exception:
            logger.exception("공공 데이터 호출 기록 정리 실패")
