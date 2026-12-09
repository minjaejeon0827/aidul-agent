"""「웹크롤러」 탭(데이터 수집 조회) 집계 — MySQL 읽기 전용.

자동 발견·수집이 남긴 표만 읽습니다(쓰지 않음):
    - crawl_api_calls  : 검색 API(OpenAI·MediaWiki·Wikidata·Gutendex) 호출과 페이지 수집 결과 1건 = 1행
    - crawl_work_pages : 수집 대기열·완료 목록(게시판 글 = status collected 인 페이지, 원문 body_text)
    - crawl_works      : 작품(작가·사망 연도·권리 근거)
    - quote_candidates : 페이지에서 뽑은 문장 후보(게시글 상세의 '뽑은 문장')

기간은 화면의 시간대(CRAWL_TIMEZONE, 기본 Asia/Seoul) 기준으로 나누고, DB 에는 UTC 경계로 물어봅니다
(DATETIME 컬럼이 UTC 라서 인덱스를 그대로 씀). 웹 이미지(Cloud Run)에 crawler 폴더가 없어도 동작합니다.
모든 SQL 은 ``%s`` 바인딩만 씁니다.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any

from app.services.crawler_labels import (
    API_LABELS,
    COLLECT_APIS,
    REASON_LABELS,
    SEARCH_APIS,
)

logger = logging.getLogger(__name__)

PERIODS = ("day", "month", "year")
TREND_MONTHS = 12
EVIDENCE_KEYS = ("wikidata", "gutendex_id", "gutenberg_page", "wikisource_title", "author_link", "us_public_domain",
                 "llm_death_year")
# 게시글이 어디서 왔는지(crawl_work_pages.api)
PAGE_API_LABELS = {"mediawiki": "자동 발견 · MediaWiki Action API(위키문헌)", "gutendex": "자동 발견 · Gutendex",
                   "manual": "기본 수집처(crawler/sources.yaml)"}
SAFE_URL = re.compile(r"^https://[A-Za-z0-9.-]+(/[^\s<>\"']*)?$")


# ── 기간 계산 ──────────────────────────────────────────────────
def month_start(day: date) -> date:
    """그 달 1일."""
    return day.replace(day=1)


def add_months(day: date, months: int) -> date:
    """day(1일)에서 months 개월 뒤의 1일."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def local_bounds(tz: tzinfo, start: date, end: date) -> tuple[datetime, datetime]:
    """[start 0시, end 0시) 를 UTC naive(DB DATETIME) 로."""
    begin = datetime.combine(start, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    finish = datetime.combine(end, datetime.min.time(), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
    return begin, finish


def period_range(kind: str, day: date) -> tuple[date, date]:
    """DAY = 그날, MONTH = 그달(1일~말일), YEAR = 그해(1월 1일~12월 31일)."""
    if kind == "day":
        return day, day + timedelta(days=1)
    if kind == "month":
        start = month_start(day)
        return start, add_months(start, 1)
    return date(day.year, 1, 1), date(day.year + 1, 1, 1)


def period_label(kind: str, day: date) -> str:
    """화면 제목(예: 12월 9일 · 2026년 12월 · 2026년)."""
    if kind == "day":
        return f"{day.month}월 {day.day}일"
    if kind == "month":
        return f"{day.year}년 {day.month}월"
    return f"{day.year}년"


def to_local_iso(value: Any, tz: tzinfo) -> str | None:
    """DB 의 UTC naive 시각 → 화면 시간대 ISO 문자열."""
    if not isinstance(value, datetime):
        return None
    moment = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return moment.astimezone(tz).isoformat(timespec="seconds")


def safe_url(value: Any) -> str | None:
    """https 주소만 화면 링크로 내보냅니다(javascript: 등 차단)."""
    text = str(value or "")
    return text if SAFE_URL.match(text) else None


def like_pattern(text: str) -> str:
    """LIKE 검색어(%, _ 를 글자로)."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ── 집계 ───────────────────────────────────────────────────────
def empty_period(kind: str, day: date, start: date, end: date) -> dict[str, Any]:
    """빈 기간 틀."""
    return {"key": kind, "label": period_label(kind, day), "start": start.isoformat(),
            "end": (end - timedelta(days=1)).isoformat(),
            "search": {"total": 0, "success": 0, "failure": 0, "skipped": 0, "xml_converted": 0, "by_api": [],
                       "reasons": [], "skipped_reasons": []},
            "collect": {"total": 0, "success": 0, "failure": 0, "reasons": []}}


def fold_period(base: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """(api, status, reason, response_format, n) 행 → 기간 요약."""
    by_api: dict[str, dict[str, Any]] = {}
    fails: dict[str, int] = {}
    skips: dict[str, int] = {}
    collect_fails: dict[str, int] = {}
    search, collect = base["search"], base["collect"]
    for r in rows:
        api, st, n = str(r["api"]), str(r["status"]), int(r["n"] or 0)
        reason = str(r["reason"] or "error")
        if api in COLLECT_APIS:
            collect["total"] += n
            if st == "success":
                collect["success"] += n
            elif st == "failure":
                collect["failure"] += n
                collect_fails[reason] = collect_fails.get(reason, 0) + n
            continue
        row = by_api.setdefault(api, {"api": api, "label": API_LABELS.get(api, api), "total": 0, "success": 0,
                                      "failure": 0, "skipped": 0})
        row["total"] += n
        search["total"] += n
        if st in ("success", "failure", "skipped"):
            row[st] += n
            search[st] += n
        if st == "failure":
            fails[reason] = fails.get(reason, 0) + n
        elif st == "skipped":
            skips[reason] = skips.get(reason, 0) + n
        if r.get("response_format") == "xml":
            search["xml_converted"] += n
    order = {api: i for i, api in enumerate(SEARCH_APIS)}
    search["by_api"] = sorted(by_api.values(), key=lambda x: (order.get(x["api"], 99), x["api"]))
    search["reasons"] = reason_list(fails)
    search["skipped_reasons"] = reason_list(skips)
    collect["reasons"] = reason_list(collect_fails)
    return base


def reason_list(counts: dict[str, int]) -> list[dict[str, Any]]:
    """사유 코드별 건수(많은 순)."""
    return [{"reason": k, "label": REASON_LABELS.get(k, k), "count": v}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


class CrawlerDashboard:
    """웹크롤러 탭 데이터(읽기 전용 Repository + 집계)."""

    def __init__(self, pool: Any, tz: tzinfo) -> None:
        """MySQL 풀과 화면 시간대."""
        self.pool = pool
        self.tz = tz

    def today(self) -> date:
        """화면 시간대의 오늘."""
        return datetime.now(timezone.utc).astimezone(self.tz).date()

    # ── 요약(파이·선 그래프) ──
    def summary(self, day: date) -> dict[str, Any]:
        """DAY·MONTH·YEAR 파이 차트 데이터, 최근 12개월 추이, 게시판·대기열 현황."""
        periods = []
        for kind in PERIODS:
            start, end = period_range(kind, day)
            lo, hi = local_bounds(self.tz, start, end)
            rows = self.pool.fetch_all(
                "SELECT api, status, reason, response_format, COUNT(*) AS n FROM crawl_api_calls "
                "WHERE called_at_utc >= %s AND called_at_utc < %s GROUP BY api, status, reason, response_format",
                (lo, hi))
            periods.append(fold_period(empty_period(kind, day, start, end), rows))
        return {"date": day.isoformat(), "timezone": str(getattr(self.tz, "key", None) or self.tz),
                "generated_at": datetime.now(timezone.utc).astimezone(self.tz).isoformat(timespec="seconds"),
                "periods": periods, "trend": self.trend(day), "board": self.board_counts(),
                "labels": {"apis": API_LABELS, "reasons": REASON_LABELS}}

    def trend(self, day: date) -> dict[str, Any]:
        """조회 날짜가 속한 달까지 최근 12개월: API 별 월 호출 수, 페이지 수집 성공·실패 수."""
        last = month_start(day)
        first = add_months(last, -(TREND_MONTHS - 1))
        months = [add_months(first, i) for i in range(TREND_MONTHS)]
        keys = [f"{m.year:04d}-{m.month:02d}" for m in months]
        series: dict[str, list[int]] = {api: [0] * TREND_MONTHS for api in SEARCH_APIS}
        collect_ok, collect_fail = [0] * TREND_MONTHS, [0] * TREND_MONTHS
        # 달마다 UTC 경계로 나눠 물어봄(시간대가 바뀌는 지역도 정확, 인덱스 범위 검색 12번)
        for i, m in enumerate(months):
            lo, hi = local_bounds(self.tz, m, add_months(m, 1))
            rows = self.pool.fetch_all(
                "SELECT api, status, COUNT(*) AS n FROM crawl_api_calls WHERE called_at_utc >= %s AND called_at_utc < %s "
                "GROUP BY api, status", (lo, hi))
            for r in rows:
                api, n = str(r["api"]), int(r["n"] or 0)
                if api in COLLECT_APIS:
                    if r["status"] == "success":
                        collect_ok[i] += n
                    elif r["status"] == "failure":
                        collect_fail[i] += n
                else:
                    series.setdefault(api, [0] * TREND_MONTHS)[i] += n
        return {"months": keys, "labels": [f"{m.year % 100:02d}.{m.month}" for m in months],
                "apis": [{"api": api, "label": API_LABELS.get(api, api), "values": values}
                         for api, values in series.items()],
                "collect_success": collect_ok, "collect_failure": collect_fail}

    def board_counts(self) -> dict[str, Any]:
        """게시판(수집 완료)·대기열·실패 페이지 수와 작품 상태별 수."""
        pages = {str(r["status"]): int(r["n"]) for r in self.pool.fetch_all(
            "SELECT status, COUNT(*) AS n FROM crawl_work_pages GROUP BY status")}
        works = {str(r["status"]): int(r["n"]) for r in self.pool.fetch_all(
            "SELECT status, COUNT(*) AS n FROM crawl_works GROUP BY status")}
        return {"collected": pages.get("collected", 0), "queued": pages.get("queued", 0),
                "failed": pages.get("failed", 0), "works": works}

    # ── 게시판 ──
    def posts(self, page: int, size: int, q: str | None, language: str | None, origin: str | None) -> dict[str, Any]:
        """수집 완료 페이지 목록(최근 수집 순)."""
        where = ["p.status = 'collected'"]
        args: list[Any] = []
        if q:
            pattern = like_pattern(q.strip()[:60])
            where.append("(p.name LIKE %s OR p.author LIKE %s OR p.work LIKE %s)")
            args += [pattern, pattern, pattern]
        if language:
            where.append("p.language = %s")
            args.append(language)
        if origin:
            where.append("p.origin = %s")
            args.append(origin)
        cond = " AND ".join(where)
        total_row = self.pool.fetch_one(f"SELECT COUNT(*) AS n FROM crawl_work_pages p WHERE {cond}",  # nosec B608 - 고정 조건 조각 + %s 바인딩
                                        tuple(args))
        total = int((total_row or {}).get("n") or 0)
        rows = self.pool.fetch_all(
            "SELECT p.page_id, p.source_id, p.name, p.author, p.work, p.language, p.origin, p.api, p.url, "  # nosec B608
            "p.candidates, p.saved, p.body_chars, p.collected_at_utc FROM crawl_work_pages p "
            f"WHERE {cond} ORDER BY p.collected_at_utc DESC, p.page_id DESC LIMIT %s OFFSET %s",
            (*args, size, (page - 1) * size))
        items = [{"id": int(r["page_id"]), "source_id": r["source_id"], "title": r["name"], "author": r["author"],
                  "work": r["work"], "language": r["language"], "origin": r["origin"], "api": r["api"],
                  "url": safe_url(r["url"]), "candidates": int(r["candidates"] or 0),
                  "saved": None if r["saved"] is None else int(r["saved"]),
                  "body_chars": None if r["body_chars"] is None else int(r["body_chars"]),
                  "collected_at": to_local_iso(r["collected_at_utc"], self.tz)} for r in rows]
        return {"items": items, "total": total, "page": page, "size": size}

    def post(self, page_id: int) -> dict[str, Any] | None:
        """게시글 상세: 원문(보관한 본문)·작품·권리 근거·뽑은 문장."""
        r = self.pool.fetch_one(
            "SELECT p.page_id, p.source_id, p.name, p.author, p.work, p.language, p.origin, p.api, p.url, p.rights, "
            "p.mode, p.candidates, p.saved, p.body_text, p.body_chars, p.body_truncated, p.attempts, "
            "p.queued_at_utc, p.collected_at_utc, w.title AS work_title, w.author_death_year, w.verified_by, "
            "w.origin AS work_origin, w.evidence, w.region FROM crawl_work_pages p "
            "JOIN crawl_works w ON w.work_key = p.work_key WHERE p.page_id = %s AND p.status = 'collected'",
            (page_id,))
        if not r:
            return None
        evidence = {}
        try:
            raw = json.loads(r["evidence"]) if isinstance(r["evidence"], str | bytes) else (r["evidence"] or {})
            evidence = {k: raw[k] for k in EVIDENCE_KEYS if isinstance(raw, dict) and k in raw}
        except ValueError:
            logger.debug("근거 JSON 해석 실패 page=%s", page_id)
        links = []
        qid = str(evidence.get("wikidata") or "")
        if re.fullmatch(r"Q\d+", qid):
            links.append({"label": f"Wikidata {qid}", "url": f"https://www.wikidata.org/wiki/{qid}"})
        if safe_url(evidence.get("gutenberg_page")):
            links.append({"label": f"Project Gutenberg #{evidence.get('gutendex_id')}", "url": evidence["gutenberg_page"]})
        # 수집기는 후보에 페이지 주소·이름을 함께 남김(오프라인 재현은 주소가 127.0.0.1 이라 이름으로도 찾음)
        sentences = self.pool.fetch_all(
            "SELECT raw_text, status, exclude_reason FROM quote_candidates WHERE source_url = %s OR source_name = %s "
            "ORDER BY candidate_id LIMIT 30", (r["url"], str(r["name"])[:100]))
        return {
            "id": int(r["page_id"]), "source_id": r["source_id"], "title": r["name"], "author": r["author"],
            "work": r["work_title"] or r["work"], "language": r["language"], "origin": r["origin"], "api": r["api"],
            "api_label": PAGE_API_LABELS.get(str(r["api"]), str(r["api"])),
            "url": safe_url(r["url"]), "rights": r["rights"], "mode": r["mode"],
            "candidates": int(r["candidates"] or 0), "saved": None if r["saved"] is None else int(r["saved"]),
            "body": r["body_text"] or "", "body_chars": None if r["body_chars"] is None else int(r["body_chars"]),
            "body_truncated": bool(r["body_truncated"]), "attempts": int(r["attempts"] or 0),
            "queued_at": to_local_iso(r["queued_at_utc"], self.tz),
            "collected_at": to_local_iso(r["collected_at_utc"], self.tz),
            "author_death_year": r["author_death_year"], "verified_by": r["verified_by"],
            "work_origin": r["work_origin"], "evidence": evidence, "links": links,
            "sentences": [{"text": s["raw_text"], "status": s["status"], "reason": s["exclude_reason"]}
                          for s in sentences],
        }
