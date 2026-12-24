"""「공공 데이터」 탭(공공 데이터 수집 조회) 집계 — MySQL 읽기 전용.

읽는 표(쓰지 않음):
    - openapi_calls : Open API 호출 1번 = 1행(호출 경로·결과·사유·받은/새/바뀐/중복 항목 수)
    - openapi_items : 응답 항목(중복 검사 후 저장된 것만) — 게시판·원문 보기

보여 주는 것:
    - DAY·MONTH·YEAR 원그래프: API 유형(4묶음 + 묶음 안 18종 건수), 성공·실패·건너뜀, 실패 사유, 건너뜀 사유
    - YEAR 선그래프: 최근 12개월 API 묶음·종류별 월 호출 수, 성공·실패, 새로 저장한 항목 수
    - 호출 경로별 건수·중복 검사 결과(새·바뀜·중복), 오늘 하루 상한 사용량
    - 게시판: 저장된 항목(최근 처음 받은 순), 상세(원본 JSON·출처·이용 조건·쓰는 곳)

기간 계산 도우미는 웹크롤러 탭(app/services/crawler_dashboard.py)과 같은 함수를 그대로 씁니다(같은 시간대·경계).
모든 SQL 은 ``%s`` 바인딩만 씁니다.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from app.db.data_usage import (
    ORDER,
    USAGE_TYPES,
    DataUsageRepository,
    item_codes,
    legacy_condition,
    usage_labels,
)
from app.public_data import catalog
from app.services.crawler_dashboard import (
    add_months,
    like_pattern,
    local_bounds,
    month_start,
    period_label,
    period_range,
    to_local_iso,
)

logger = logging.getLogger(__name__)

PERIODS = ("day", "month", "year")
TREND_MONTHS = 12
STATUSES = ("success", "failure", "skipped")

# 사유 코드 → 화면 이름(관문 코드 + 웹크롤러 다리 코드)
REASON_LABELS: dict[str, str] = {
    "auth_failed": "인증키 오류",
    "rate_limited": "기관 요청 제한(429·한도 초과)",
    "param_error": "요청변수 오류(기관 응답)",
    "timeout": "시간 초과",
    "network": "네트워크 오류",
    "http_error": "HTTP 오류",
    "http_4xx": "요청 거부(4xx)",
    "http_5xx": "서버 오류(5xx)",
    "bad_response": "응답 형식 오류(XML·JSON)",
    "parse_error": "응답 형식 오류",
    "too_large": "응답이 너무 큼",
    "upstream_error": "기관 오류 응답",
    "not_found": "결과 없음",
    "error": "기타 오류",
    "key_missing": "인증키 없음",
    "op_not_configured": "기능 주소 미설정",
    "quota_guard": "하루 호출 상한 도달",
    "host_blocked": "허용 밖 주소",
    "circuit_open": "연속 실패로 이번 실행 건너뜀",
}
# 사유 묶음(원그래프 조각 3개 — 웹크롤러 탭과 같은 색 계열)
REASON_FAMILY: dict[str, str] = {
    "timeout": "network", "network": "network", "http_error": "network", "http_5xx": "network",
    "too_large": "network", "circuit_open": "network",
    "auth_failed": "access", "rate_limited": "access", "key_missing": "access", "quota_guard": "access",
    "host_blocked": "access", "op_not_configured": "access",
    "param_error": "request", "bad_response": "request", "parse_error": "request", "upstream_error": "request",
    "http_4xx": "request", "not_found": "request", "error": "request",
}
FAMILY_LABELS = {"network": "연결·서버", "access": "인증·한도", "request": "요청·응답 형식"}
STATUS_LABELS = {"success": "성공", "failure": "실패", "skipped": "건너뜀"}


def _source_row(source: str) -> dict[str, Any]:
    """API 별 빈 줄."""
    meta = catalog.SOURCES.get(source)
    return {"source": source, "number": meta.number if meta else 99, "label": meta.service if meta else source,
            "group": meta.group if meta else "life", "total": 0, "success": 0, "failure": 0, "skipped": 0,
            "items": 0, "new_items": 0, "changed_items": 0, "dup_items": 0}


def reason_list(counts: dict[str, int]) -> list[dict[str, Any]]:
    """사유별 건수(많은 순) + 묶음."""
    return [{"reason": k, "label": REASON_LABELS.get(k, k), "family": REASON_FAMILY.get(k, "request"), "count": v}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def family_list(counts: dict[str, int]) -> list[dict[str, Any]]:
    """사유 묶음별 건수(항상 3줄)."""
    out: dict[str, int] = dict.fromkeys(FAMILY_LABELS, 0)
    for reason, n in counts.items():
        out[REASON_FAMILY.get(reason, "request")] += n
    return [{"family": f, "label": FAMILY_LABELS[f], "count": n} for f, n in out.items()]


def fold_period(kind: str, day: date, start: date, end: date, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """(source, caller, status, reason, response_format, n, items, new, changed, dup) 행 → 기간 요약."""
    by_source = {s: _source_row(s) for s in catalog.SOURCE_ORDER}
    callers: dict[str, dict[str, int]] = {c: {**dict.fromkeys(STATUSES, 0), "unstored": 0} for c in catalog.CALLERS}
    fails: dict[str, int] = {}
    skips: dict[str, int] = {}
    # unstored_items(E2E 2차 F-07): 받은 항목 중 저장 대상이 아니라 세지 않던 것(연동 점검 시험 응답·상담글 종류).
    # 받은 = 새로 저장 + 바뀜 + 중복 + 저장 대상 아님 — 네 칸의 합이 늘 맞습니다.
    totals = {"total": 0, "success": 0, "failure": 0, "skipped": 0, "xml_converted": 0, "stale": 0,
              "items": 0, "new_items": 0, "changed_items": 0, "dup_items": 0, "unstored_items": 0}
    for r in rows:
        source, status, n = str(r["source"]), str(r["status"]), int(r["n"] or 0)
        row = by_source.setdefault(source, _source_row(source))
        row["total"] += n
        totals["total"] += n
        caller = callers.setdefault(str(r["caller"]), {**dict.fromkeys(STATUSES, 0), "unstored": 0})
        if status in STATUSES:
            row[status] += n
            totals[status] += n
            caller[status] += n
        reason = str(r["reason"] or "error")
        if status == "failure":
            fails[reason] = fails.get(reason, 0) + n
        elif status == "skipped":
            skips[reason] = skips.get(reason, 0) + n
        if r.get("response_format") == "xml":
            totals["xml_converted"] += n
        totals["stale"] += int(r.get("stale_n") or 0)
        for k in ("items", "new_items", "changed_items", "dup_items"):
            v = int(r.get(k) or 0)
            row[k] += v
            totals[k] += v
        unstored = max(0, int(r.get("items") or 0) - int(r.get("new_items") or 0) - int(r.get("changed_items") or 0)
                       - int(r.get("dup_items") or 0))
        totals["unstored_items"] += unstored
        caller["unstored"] += unstored
    sources = sorted(by_source.values(), key=lambda x: (x["number"], x["source"]))
    groups = []
    for g, label in catalog.GROUPS.items():
        members = [s for s in sources if s["group"] == g]
        groups.append({"group": g, "label": label, "sources": members,
                       **{k: sum(int(m[k]) for m in members) for k in ("total", "success", "failure", "skipped")}})
    return {"key": kind, "label": period_label(kind, day), "start": start.isoformat(),
            "end": (end - timedelta(days=1)).isoformat(), **totals,
            "sources": sources, "groups": groups,
            "reasons": reason_list(fails), "reason_families": family_list(fails),
            "skipped_reasons": reason_list(skips),
            "callers": [{"caller": c, "label": catalog.CALLERS.get(c, c), **v} for c, v in callers.items()]}


class PublicDataDashboard:
    """공공 데이터 탭 데이터(읽기 전용 Repository + 집계)."""

    def __init__(self, pool: Any, tz: tzinfo, configured: dict[str, bool] | None = None,
                 limits: dict[str, int] | None = None) -> None:
        """MySQL 풀·화면 시간대·키 설정 여부·하루 상한."""
        self.pool = pool
        self.tz = tz
        self.configured = configured or {}
        self.limits = limits if limits is not None else catalog.daily_limits()

    def today(self) -> date:
        """화면 시간대의 오늘."""
        return datetime.now(timezone.utc).astimezone(self.tz).date()

    def summary(self, day: date) -> dict[str, Any]:
        """DAY·MONTH·YEAR 원그래프, 12개월 선그래프, 저장 현황, 오늘 상한 사용량, 18종 목록."""
        periods = []
        for kind in PERIODS:
            start, end = period_range(kind, day)
            lo, hi = local_bounds(self.tz, start, end)
            try:
                rows = self.pool.fetch_all(
                    "SELECT source, caller, status, reason, response_format, COUNT(*) AS n, SUM(stale) AS stale_n, "
                    "SUM(items) AS items, SUM(new_items) AS new_items, SUM(changed_items) AS changed_items, "
                    "SUM(dup_items) AS dup_items FROM openapi_calls WHERE called_at_utc >= %s AND called_at_utc < %s "
                    "GROUP BY source, caller, status, reason, response_format", (lo, hi))
            except Exception:
                logger.exception("공공 데이터 기간 집계 실패 kind=%s", kind)
                raise
            periods.append(fold_period(kind, day, start, end, rows))
        return {"date": day.isoformat(), "timezone": str(getattr(self.tz, "key", None) or self.tz),
                "generated_at": datetime.now(timezone.utc).astimezone(self.tz).isoformat(timespec="seconds"),
                "periods": periods, "trend": self.trend(day), "storage": self.storage(),
                "quota": self.quota(), "catalog": catalog.catalog_rows(self.configured),
                "labels": {"groups": catalog.GROUPS, "reasons": REASON_LABELS, "families": FAMILY_LABELS,
                           "callers": catalog.CALLERS, "statuses": STATUS_LABELS}}

    def trend(self, day: date) -> dict[str, Any]:
        """조회 날짜가 속한 달까지 최근 12개월: 묶음·API 별 월 호출 수, 성공·실패·건너뜀, 새로 저장한 항목 수."""
        last = month_start(day)
        first = add_months(last, -(TREND_MONTHS - 1))
        months = [add_months(first, i) for i in range(TREND_MONTHS)]
        series = {s: [0] * TREND_MONTHS for s in catalog.SOURCE_ORDER}
        status = {s: [0] * TREND_MONTHS for s in STATUSES}
        new_items = [0] * TREND_MONTHS
        for i, m in enumerate(months):  # 달마다 UTC 경계(인덱스 범위 검색 12번)
            lo, hi = local_bounds(self.tz, m, add_months(m, 1))
            rows = self.pool.fetch_all(
                "SELECT source, status, COUNT(*) AS n, SUM(new_items) AS new_items FROM openapi_calls "
                "WHERE called_at_utc >= %s AND called_at_utc < %s GROUP BY source, status", (lo, hi))
            for r in rows:
                n = int(r["n"] or 0)
                series.setdefault(str(r["source"]), [0] * TREND_MONTHS)[i] += n
                if r["status"] in status:
                    status[str(r["status"])][i] += n
                new_items[i] += int(r["new_items"] or 0)
        groups = {g: [0] * TREND_MONTHS for g in catalog.GROUPS}
        for source, values in series.items():
            meta = catalog.SOURCES.get(source)
            target = groups[meta.group if meta else "life"]
            for i, v in enumerate(values):
                target[i] += v
        return {"months": [f"{m.year:04d}-{m.month:02d}" for m in months],
                "labels": [f"{m.year % 100:02d}.{m.month}" for m in months],
                "groups": [{"key": g, "label": catalog.GROUPS[g], "values": v} for g, v in groups.items()],
                "sources": [{"key": s, "label": catalog.SOURCES[s].service if s in catalog.SOURCES else s,
                             "number": catalog.SOURCES[s].number if s in catalog.SOURCES else 99,
                             "group": catalog.SOURCES[s].group if s in catalog.SOURCES else "life", "values": v}
                            for s, v in series.items()],
                "success": status["success"], "failure": status["failure"], "skipped": status["skipped"],
                "new_items": new_items}

    def storage(self) -> dict[str, Any]:
        """저장 현황: 항목 수(소스별)·바뀐 적 있는 항목·누적 본 횟수·중복이라 저장하지 않은 횟수."""
        rows = self.pool.fetch_all(
            "SELECT source, COUNT(*) AS n, SUM(change_count > 0) AS changed, SUM(change_count) AS changes, "
            "SUM(seen_count) AS seen, "
            "MAX(last_seen_at_utc) AS last_seen FROM openapi_items GROUP BY source")
        by = {str(r["source"]): r for r in rows}
        sources: list[dict[str, Any]] = []
        for s in catalog.SOURCE_ORDER:
            r = by.get(s) or {}
            sources.append({"source": s, "number": catalog.SOURCES[s].number, "label": catalog.SOURCES[s].service,
                            "group": catalog.SOURCES[s].group, "items": int(r.get("n") or 0),
                            "changed": int(r.get("changed") or 0), "changes": int(r.get("changes") or 0),
                            "seen": int(r.get("seen") or 0),
                            "last_seen": to_local_iso(r.get("last_seen"), self.tz)})
        total = sum(int(x["items"]) for x in sources)
        seen = sum(int(x["seen"]) for x in sources)
        changes = sum(int(x["changes"]) for x in sources)
        # 본 횟수 = 처음 저장 1 + 바뀐 횟수 + 중복(저장 안 함) 횟수
        return {"items": total, "seen": seen, "duplicates_skipped": max(0, seen - total - changes),
                "changed": sum(int(x["changed"]) for x in sources), "sources": sources}

    def quota(self) -> list[dict[str, Any]]:
        """오늘(화면 시간대 0시부터) 소스별 실제 호출 수와 하루 상한."""
        today = self.today()
        lo, hi = local_bounds(self.tz, today, today + timedelta(days=1))
        rows = self.pool.fetch_all(
            "SELECT source, COUNT(*) AS n FROM openapi_calls WHERE called_at_utc >= %s AND called_at_utc < %s "
            "AND status IN ('success','failure') GROUP BY source", (lo, hi))
        used = {str(r["source"]): int(r["n"] or 0) for r in rows}
        return [{"source": s, "number": catalog.SOURCES[s].number, "label": catalog.SOURCES[s].service,
                 "used": used.get(s, 0), "limit": self.limits.get(s, 0)} for s in catalog.SOURCE_ORDER]

    # ── 게시판 ──
    def items(self, page: int, size: int, q: str | None, group: str | None, source: str | None,
              usage_type: str | None = None) -> dict[str, Any]:
        """저장된 항목 목록(최근 처음 받은 순). 묶음·API·제목 검색·데이터 활용으로 거를 수 있습니다.

        2026-12-20: 「웹크롤러」 게시판과 같은 이름의 공통 칸(title·collected_at·usage_type·usage_labels)과
            source_type(= 묶음 group — 내용 유형)을 더했습니다. 예전 칸(first_seen·first_caller)은 그대로 둡니다(호환).
        """
        where: list[str] = []
        args: list[Any] = []
        if usage_type:
            ids = DataUsageRepository(self.pool).targets_with("openapi_item", usage_type)
            legacy = legacy_condition(usage_type)
            parts: list[str] = []
            if ids:
                parts.append(f"item_id IN ({','.join(['%s'] * len(ids))})")
                args += ids
            if legacy:
                parts.append(legacy[0])
                args += legacy[1]
            if not parts:
                return {"items": [], "total": 0, "page": page, "size": size}
            where.append("(" + " OR ".join(parts) + ")")
        if source:
            where.append("source = %s")
            args.append(source)
        elif group:
            members = [s for s in catalog.SOURCE_ORDER if catalog.SOURCES[s].group == group]
            if not members:
                return {"items": [], "total": 0, "page": page, "size": size}
            where.append(f"source IN ({','.join(['%s'] * len(members))})")
            args += members
        if q:
            pattern = like_pattern(q.strip()[:60])
            where.append("(title LIKE %s OR subtitle LIKE %s)")
            args += [pattern, pattern]
        cond = ("WHERE " + " AND ".join(where)) if where else ""
        total_row = self.pool.fetch_one(f"SELECT COUNT(*) AS n FROM openapi_items {cond}", tuple(args))  # nosec B608
        rows = self.pool.fetch_all(
            "SELECT item_id, source, dataset, title, subtitle, url, first_caller, first_seen_at_utc, "  # nosec B608
            f"last_seen_at_utc, seen_count, change_count FROM openapi_items {cond} "
            "ORDER BY first_seen_at_utc DESC, item_id DESC LIMIT %s OFFSET %s", (*args, size, (page - 1) * size))
        self._fresh_titles(rows)
        items = []
        for r in rows:
            meta = catalog.SOURCES.get(str(r["source"]))
            items.append({"id": int(r["item_id"]), "source": r["source"], "number": meta.number if meta else None,
                          "service": meta.service if meta else r["source"], "group": meta.group if meta else None,
                          "dataset": r["dataset"], "title": r["title"], "subtitle": r["subtitle"],
                          "url": catalog.safe_url(r["url"]), "first_caller": r["first_caller"],
                          "first_seen": to_local_iso(r["first_seen_at_utc"], self.tz),
                          "last_seen": to_local_iso(r["last_seen_at_utc"], self.tz),
                          "seen_count": int(r["seen_count"] or 0), "change_count": int(r["change_count"] or 0),
                          "collected_at": to_local_iso(r["first_seen_at_utc"], self.tz),
                          "source_type": meta.group if meta else None})
        used = DataUsageRepository(self.pool).for_targets("openapi_item", [i["id"] for i in items])
        for item in items:
            codes = item_codes(used.get(item["id"], []), item["first_caller"], item["dataset"])
            item.update(usage_type=codes, usage_labels=usage_labels(codes))
        return {"items": items, "total": int((total_row or {}).get("n") or 0), "page": page, "size": size}

    def _fresh_titles(self, rows: list[dict[str, Any]]) -> None:
        """12-18 이전에 저장해 내부 이름이 제목으로 남은 행만 원본에서 제목을 다시 만듭니다(보여 줄 때만 — DB 는 그대로).

        제목은 저장할 때 한 번 만들고 원본이 바뀔 때만 고치므로, 규칙을 고친 뒤에도 옛 항목에는 옛 제목이 남습니다(E2E 3차 F-03).
        """
        old = [r for r in rows if catalog.needs_new_title(r.get("title"), r.get("subtitle"))]
        if not old:
            return
        try:
            marks = ",".join(["%s"] * len(old))
            payloads = {int(p["item_id"]): p["payload"] for p in self.pool.fetch_all(
                f"SELECT item_id, payload FROM openapi_items WHERE item_id IN ({marks})",  # nosec B608 - 자리표시자만 조립
                tuple(int(r["item_id"]) for r in old))}
            for r in old:
                raw = payloads.get(int(r["item_id"]))
                payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
                if isinstance(payload, dict):
                    r["title"], r["subtitle"], _ = catalog.describe(str(r["source"]), payload)
        except Exception:  # 제목을 못 고쳐도 목록은 보여 줌
            logger.warning("옛 제목 다시 만들기 실패", exc_info=True)

    def item(self, item_id: int) -> dict[str, Any] | None:
        """항목 상세: 원본 JSON(필드 목록)·출처·이용 조건·쓰는 곳·처음/마지막 확인."""
        r = self.pool.fetch_one("SELECT * FROM openapi_items WHERE item_id = %s", (item_id,))
        if not r:
            return None
        payload: Any = r.get("payload")
        if isinstance(payload, (str, bytes)):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        if isinstance(payload, dict) and catalog.needs_new_title(r.get("title"), r.get("subtitle")):
            r["title"], r["subtitle"], _ = catalog.describe(str(r["source"]), payload)
        fields = []
        for key, value in (payload or {}).items() if isinstance(payload, dict) else []:
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
            fields.append({"key": str(key)[:80], "value": str(text)})
        meta = catalog.SOURCES.get(str(r["source"]))
        usage_rows: list[dict[str, Any]] = []
        try:
            usage_rows = self.pool.fetch_all(
                "SELECT usage_type, use_count, first_used_at_utc, last_used_at_utc FROM data_usage "
                "WHERE target_kind='openapi_item' AND target_id=%s", (item_id,))
        except Exception:  # 새 표가 없으면 기록 없이
            logger.warning("데이터 활용 기록 조회 실패 item=%s", item_id, exc_info=True)
        codes = item_codes([str(u["usage_type"]) for u in usage_rows], str(r["first_caller"]), str(r["dataset"]))
        detail = [{"usage_type": str(u["usage_type"]), "label": USAGE_TYPES.get(str(u["usage_type"]), str(u["usage_type"])),
                   "count": int(u["use_count"] or 0), "first_used": to_local_iso(u["first_used_at_utc"], self.tz),
                   "last_used": to_local_iso(u["last_used_at_utc"], self.tz)}
                  for u in sorted(usage_rows, key=lambda u: ORDER.get(str(u["usage_type"]), 99))]
        return {"usage_type": codes, "usage_labels": usage_labels(codes), "usage_detail": detail,
                "collected_at": to_local_iso(r["first_seen_at_utc"], self.tz),
                "source_type": meta.group if meta else None,
                "id": int(r["item_id"]), "source": r["source"], "number": meta.number if meta else None,
                "service": meta.service if meta else r["source"], "provider": meta.provider if meta else "",
                "group": meta.group if meta else None, "usage": meta.usage if meta else "",
                "dataset": r["dataset"], "item_key": r["item_key"], "title": r["title"], "subtitle": r["subtitle"],
                "url": catalog.safe_url(r["url"]), "license_note": r.get("license_note") or "",
                "first_caller": r["first_caller"], "first_caller_label": catalog.CALLERS.get(str(r["first_caller"]), ""),
                "first_seen": to_local_iso(r["first_seen_at_utc"], self.tz),
                "last_seen": to_local_iso(r["last_seen_at_utc"], self.tz),
                "changed_at": to_local_iso(r.get("changed_at_utc"), self.tz),
                "seen_count": int(r["seen_count"] or 0), "change_count": int(r["change_count"] or 0),
                "truncated": bool(r["payload_truncated"]), "fields": fields}
