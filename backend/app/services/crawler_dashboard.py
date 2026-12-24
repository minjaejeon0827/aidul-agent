"""「웹크롤러」 탭(데이터 수집 조회) 집계 — MySQL 읽기 전용.

자동 발견·수집이 남긴 표만 읽습니다(쓰지 않음):
    - crawl_api_calls  : 검색 API(OpenAI·MediaWiki·Wikidata·Wikiquote·Gutendex·국립중앙도서관·공유저작물·국회 3종·외교부·
                         출처 페이지 확인) 호출과 페이지 수집 결과 1건 = 1행
    - crawl_work_pages : 수집 대기열·완료 목록(게시판 글 = status collected 인 페이지, 원문 body_text)
    - crawl_page_meta  : 출처 유형·이용 확인 상태·수집 방식·원출처 점수·번역 구분(행이 없으면 문학 작품·퍼블릭 도메인)
    - crawl_works      : 작품·출처(작가·사망 연도·권리 근거)
    - crawl_domains    : 승인·승인 대기·차단 도메인 수
    - quote_candidates : 페이지에서 뽑은 문장 후보(게시글 상세의 '뽑은 문장')

검색 API 가 10종이 넘어 파이 조각은 4개 묶음(API_GROUPS)으로 그리고, 묶음 안의 API 별 건수(호출 0건 포함)는 범례 줄과
'표로 보기'에 모두 내보냅니다(14~18 국립중앙도서관·국회 연설 회의록 3종·외교부 연설문도 0건이어도 보임).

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

from app.db.data_usage import DataUsageRepository, usage_labels
from app.db.quote_pool import POOL_STATUSES
from app.services.crawler_labels import (
    API_GROUP_LABELS,
    API_GROUP_OF,
    API_GROUPS,
    API_LABELS,
    COLLECT_APIS,
    REASON_LABELS,
    SEARCH_APIS,
    SERVABLE_USAGE,
    SOURCE_TYPE_LABELS,
    USAGE_LABELS,
)

logger = logging.getLogger(__name__)

PERIODS = ("day", "month", "year")
TREND_MONTHS = 12
EVIDENCE_KEYS = ("wikidata", "gutendex_id", "gutenberg_page", "wikisource_title", "author_link", "us_public_domain",
                 "llm_death_year", "expired_list", "llm_rights_basis", "lead_evidence", "license", "isbn",
                 "official_site_p856", "wikiquote_cited", "content_match", "conf_id", "eraco", "translator")
# 게시글이 어디서 왔는지(crawl_work_pages.api)
PAGE_API_LABELS = {"mediawiki": "자동 발견 · MediaWiki Action API(위키문헌)", "gutendex": "자동 발견 · Gutendex",
                   "manual": "기본 수집처(crawler/sources.yaml)", "openai_search": "자동 발견 · OpenAI 웹 검색(출처 후보)",
                   "mofa_speech": "자동 발견 · 외교부 연설문 Open API", "assembly_policy": "자동 발견 · 국회 대통령시정연설 회의록",
                   "assembly_inaugural": "자동 발견 · 국회 대통령취임연설 회의록", "assembly_guest": "자동 발견 · 국회 외빈연설 회의록"}
TRANSLATION_LABELS = {"original": "원문", "own_translation": "자체 번역 필요(영어 원문)",
                      "published_translation": "출간 번역(번역자 표기)", "institution_translation": "기관 번역(비공식 국문본·통역)"}
META_COLS = ("COALESCE(m.source_type, 'literature') AS source_type, COALESCE(m.usage_status, 'public_domain') AS usage_status, "
             "COALESCE(m.collect_mode, 'full') AS collect_mode, m.organization, m.published_on, "
             "COALESCE(m.translation, 'original') AS translation, m.primary_score, m.domain")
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
    for api in SEARCH_APIS:  # 호출이 없는 API 도 0건으로(검색 API 유형 목록이 항상 같은 줄)
        by_api.setdefault(api, {"api": api, "label": API_LABELS.get(api, api), "total": 0, "success": 0, "failure": 0,
                                "skipped": 0})
    order = {api: i for i, api in enumerate(SEARCH_APIS)}
    search["by_api"] = sorted(by_api.values(), key=lambda x: (order.get(x["api"], 99), x["api"]))
    search["groups"] = group_rows(search["by_api"])
    search["reasons"] = reason_list(fails)
    search["skipped_reasons"] = reason_list(skips)
    collect["reasons"] = reason_list(collect_fails)
    return base


def group_rows(by_api: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """API 별 줄 → 4개 묶음(원그래프 조각). 모르는 API 는 '공공 연설·출처 확인' 묶음 뒤에 붙지 않고 버리지도 않게 public 에."""
    groups: dict[str, dict[str, Any]] = {
        g: {"group": g, "label": API_GROUP_LABELS[g], "total": 0, "success": 0, "failure": 0, "skipped": 0, "apis": []}
        for g in API_GROUPS}
    for row in by_api:
        g = groups[API_GROUP_OF.get(row["api"], "public")]
        g["apis"].append(row)
        for k in ("total", "success", "failure", "skipped"):
            g[k] += int(row[k])
    return list(groups.values())


def reason_list(counts: dict[str, int]) -> list[dict[str, Any]]:
    """사유 코드별 건수(많은 순)."""
    return [{"reason": k, "label": REASON_LABELS.get(k, k), "count": v}
            for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


class CrawlerDashboard:
    """웹크롤러 탭 데이터(읽기 전용 Repository + 집계)."""

    def __init__(self, pool: Any, tz: tzinfo, pool_mode: str = "reviewed") -> None:
        """MySQL 풀·화면 시간대·지금 추천이 쓰는 수집 문장 범위(QUOTE_POOL)."""
        self.pool = pool
        self.tz = tz
        self.pool_statuses = POOL_STATUSES.get(pool_mode, ())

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
                "sources": self.source_counts(), "curation": self.curation_counts(),
                "labels": {"apis": API_LABELS, "reasons": REASON_LABELS, "groups": API_GROUP_LABELS,
                           "source_types": SOURCE_TYPE_LABELS, "usage": USAGE_LABELS}}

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
        groups = {g: [0] * TREND_MONTHS for g in API_GROUPS}
        for api, values in series.items():
            target = groups[API_GROUP_OF.get(api, "public")]
            for i, v in enumerate(values):
                target[i] += v
        return {"months": keys, "labels": [f"{m.year % 100:02d}.{m.month}" for m in months],
                "apis": [{"api": api, "label": API_LABELS.get(api, api), "values": values}
                         for api, values in series.items()],
                "groups": [{"api": g, "label": API_GROUP_LABELS[g], "values": v} for g, v in groups.items()],
                "collect_success": collect_ok, "collect_failure": collect_fail}

    def board_counts(self) -> dict[str, Any]:
        """게시판(수집 완료)·대기열·실패 페이지 수와 작품 상태별 수."""
        pages = {str(r["status"]): int(r["n"]) for r in self.pool.fetch_all(
            "SELECT status, COUNT(*) AS n FROM crawl_work_pages GROUP BY status")}
        works = {str(r["status"]): int(r["n"]) for r in self.pool.fetch_all(
            "SELECT status, COUNT(*) AS n FROM crawl_works GROUP BY status")}
        # E2E 2차 F-05: 문장 0개인 글이 '수집 완료'에만 섞여 보였음 → 따로 셈(본문 없음·난이도 등으로 전부 제외)
        empty = self.pool.fetch_one(
            "SELECT COUNT(*) AS n FROM crawl_work_pages WHERE status = 'collected' AND COALESCE(candidates, 0) = 0")
        return {"collected": pages.get("collected", 0), "queued": pages.get("queued", 0),
                "failed": pages.get("failed", 0), "works": works, "empty": int((empty or {}).get("n") or 0)}

    def source_counts(self) -> dict[str, Any]:
        """출처 유형별·이용 확인 상태별 집계(페이지 수·후보 문장 수)와 도메인 승인 현황.

        제안서의 '수집 건수와 선별 후보, 실제 서비스에 쓸 수 있는 문구 수를 따로 집계'에 맞춰
        후보 문장을 '서비스 가능(퍼블릭 도메인·이용허락·공개 정치 연설)'과 '확인 필요(서비스 금지)'로 나눠 셉니다.
        """
        rows = self.pool.fetch_all(
            "SELECT COALESCE(m.source_type, 'literature') AS source_type, "
            "COALESCE(m.usage_status, 'public_domain') AS usage_status, p.status, COUNT(*) AS pages, "
            "COALESCE(SUM(p.candidates), 0) AS candidates FROM crawl_work_pages p "
            "LEFT JOIN crawl_page_meta m ON m.page_id = p.page_id GROUP BY 1, 2, 3")
        types: dict[str, dict[str, Any]] = {
            t: {"type": t, "label": lbl, "pages": 0, "collected": 0, "queued": 0, "candidates": 0}
            for t, lbl in SOURCE_TYPE_LABELS.items()}
        usage: dict[str, dict[str, Any]] = {
            u: {"usage": u, "label": lbl, "servable": u in SERVABLE_USAGE, "pages": 0, "collected": 0, "queued": 0,
                "candidates": 0} for u, lbl in USAGE_LABELS.items()}
        matrix: dict[tuple[str, str], int] = {}
        for r in rows:
            t = types.setdefault(str(r["source_type"]), {"type": r["source_type"], "label": r["source_type"], "pages": 0,
                                                          "collected": 0, "queued": 0, "candidates": 0})
            u = usage.setdefault(str(r["usage_status"]), {"usage": r["usage_status"], "label": r["usage_status"],
                                                            "servable": False, "pages": 0, "collected": 0, "queued": 0,
                                                            "candidates": 0})
            n, cands, st = int(r["pages"] or 0), int(r["candidates"] or 0), str(r["status"])
            for bucket in (t, u):
                bucket["pages"] += n
                bucket["candidates"] += cands
                if st in ("collected", "queued"):
                    bucket[st] += n
            key = (str(r["source_type"]), str(r["usage_status"]))
            matrix[key] = matrix.get(key, 0) + n
        held = self.pool.fetch_one("SELECT COUNT(*) AS n FROM crawl_works WHERE status = 'held'")
        domains = {str(r["status"]): int(r["n"]) for r in self.pool.fetch_all(
            "SELECT status, COUNT(*) AS n FROM crawl_domains GROUP BY status")}
        return {"by_type": list(types.values()), "by_usage": list(usage.values()),
                "matrix": [{"type": t, "usage": u, "pages": n} for (t, u), n in sorted(matrix.items())],
                "servable_candidates": sum(u["candidates"] for u in usage.values() if u["servable"]),
                "review_candidates": sum(u["candidates"] for u in usage.values() if not u["servable"]),
                "held": int((held or {}).get("n") or 0),
                "domains": {k: domains.get(k, 0) for k in ("approved", "pending", "blocked")}}

    def curation_counts(self) -> dict[str, Any]:
        """수집 문장 활용 현황(2026-12-20): 후보 선별 단계별 수 · 지금 '오늘의 문장' 추천 후보 수 · 답으로 쓰인 글 수."""
        out: dict[str, Any] = {"stages": {}, "pool": 0, "answered_pages": 0, "pending": 0}
        try:
            out["stages"] = {str(r["stage"]): int(r["n"] or 0) for r in self.pool.fetch_all(
                "SELECT stage, COUNT(*) AS n FROM candidate_reviews GROUP BY stage")}
            if self.pool_statuses:  # 실제로 추천에 쓰는 상태만 셈(사람 검토 대기는 stages.promoted 로 따로 보임)
                marks = ",".join(["%s"] * len(self.pool_statuses))
                row = self.pool.fetch_one(
                    "SELECT COUNT(*) AS n FROM quotes q JOIN candidate_reviews r ON r.quote_id = q.quote_id "
                    f"WHERE q.servable = 1 AND q.review_status IN ({marks})", self.pool_statuses)  # nosec B608 - 자리표시자만 조립
                out["pool"] = int((row or {}).get("n") or 0)
            out["answered_pages"] = DataUsageRepository(self.pool).counts("crawl_page").get("quote_answer", 0)
            row = self.pool.fetch_one(
                "SELECT COUNT(*) AS n FROM quote_candidates c LEFT JOIN candidate_reviews r "
                "ON r.candidate_id = c.candidate_id WHERE c.status='collected' AND r.candidate_id IS NULL")
            out["pending"] = int((row or {}).get("n") or 0)
            return out
        except Exception:  # 새 표가 없으면(schema 적용 전) 0 으로
            logger.warning("수집 문장 활용 현황 조회 실패", exc_info=True)
            return out

    def _curation_of(self, page_id: int) -> dict[str, Any]:
        """게시글 하나의 선별 결과(단계별 문장 수·추천 후보로 등록한 문장 ID)."""
        out: dict[str, Any] = {"stages": {}, "quotes": []}
        try:
            out["stages"] = {str(r["stage"]): int(r["n"] or 0) for r in self.pool.fetch_all(
                "SELECT stage, COUNT(*) AS n FROM candidate_reviews WHERE page_id=%s GROUP BY stage", (page_id,))}
            out["quotes"] = [str(r["quote_id"]) for r in self.pool.fetch_all(
                "SELECT quote_id FROM candidate_reviews WHERE page_id=%s AND quote_id IS NOT NULL "
                "ORDER BY quote_id LIMIT 20", (page_id,))]
            return out
        except Exception:
            logger.warning("게시글 선별 결과 조회 실패 page=%s", page_id, exc_info=True)
            return out

    # ── 게시판 ──
    def posts(self, page: int, size: int, q: str | None, language: str | None, origin: str | None,
              source_type: str | None = None, usage: str | None = None,
              usage_type: str | None = None) -> dict[str, Any]:
        """수집 완료 페이지 목록(최근 수집 순). 출처 유형·이용 확인 상태·데이터 활용으로 거를 수 있습니다.

        2026-12-20: 「공공 데이터」 게시판과 같은 이름의 공통 칸(title·collected_at·usage_type·usage_labels)을 씁니다.
            usage_status(이용 확인 상태 — 권리)와 usage_type(데이터 활용 — 어디에 쓰였는지)은 다른 뜻이라 따로 둡니다.
        """
        where = ["p.status = 'collected'"]
        args: list[Any] = []
        if usage_type:
            ids = DataUsageRepository(self.pool).targets_with("crawl_page", usage_type)
            if not ids:
                return {"items": [], "total": 0, "page": page, "size": size}
            where.append(f"p.page_id IN ({','.join(['%s'] * len(ids))})")
            args += ids
        if source_type:
            where.append("COALESCE(m.source_type, 'literature') = %s")
            args.append(source_type)
        if usage:
            where.append("COALESCE(m.usage_status, 'public_domain') = %s")
            args.append(usage)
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
        join = "FROM crawl_work_pages p LEFT JOIN crawl_page_meta m ON m.page_id = p.page_id"
        total_row = self.pool.fetch_one(f"SELECT COUNT(*) AS n {join} WHERE {cond}",  # nosec B608 - 고정 조건 조각 + %s 바인딩
                                        tuple(args))
        total = int((total_row or {}).get("n") or 0)
        rows = self.pool.fetch_all(
            "SELECT p.page_id, p.source_id, p.name, p.author, p.work, p.language, p.origin, p.api, p.url, "  # nosec B608
            f"p.candidates, p.saved, p.body_chars, p.collected_at_utc, {META_COLS} {join} "
            f"WHERE {cond} ORDER BY p.collected_at_utc DESC, p.page_id DESC LIMIT %s OFFSET %s",
            (*args, size, (page - 1) * size))
        items = [{"id": int(r["page_id"]), "source_id": r["source_id"], "title": r["name"], "author": r["author"],
                  "work": r["work"], "language": r["language"], "origin": r["origin"], "api": r["api"],
                  "url": safe_url(r["url"]), "candidates": int(r["candidates"] or 0),
                  "saved": None if r["saved"] is None else int(r["saved"]),
                  "body_chars": None if r["body_chars"] is None else int(r["body_chars"]),
                  "collected_at": to_local_iso(r["collected_at_utc"], self.tz),
                  "source_type": r["source_type"], "usage_status": r["usage_status"],
                  "servable": r["usage_status"] in SERVABLE_USAGE} for r in rows]
        used = DataUsageRepository(self.pool).for_targets("crawl_page", [i["id"] for i in items])
        for item in items:
            codes = used.get(item["id"], [])
            item.update(usage_type=codes, usage_labels=usage_labels(codes))
        return {"items": items, "total": total, "page": page, "size": size}

    def post(self, page_id: int) -> dict[str, Any] | None:
        """게시글 상세: 원문(보관한 본문)·작품·권리 근거·뽑은 문장."""
        r = self.pool.fetch_one(
            "SELECT p.page_id, p.source_id, p.name, p.author, p.work, p.language, p.origin, p.api, p.url, p.rights, "
            "p.mode, p.candidates, p.saved, p.body_text, p.body_chars, p.body_truncated, p.attempts, "
            "p.queued_at_utc, p.collected_at_utc, w.title AS work_title, w.author_death_year, w.verified_by, "
            f"w.origin AS work_origin, w.evidence, w.region, {META_COLS} FROM crawl_work_pages p "  # nosec B608 - 고정 컬럼 목록
            "JOIN crawl_works w ON w.work_key = p.work_key LEFT JOIN crawl_page_meta m ON m.page_id = p.page_id "
            "WHERE p.page_id = %s AND p.status = 'collected'",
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
        for site in evidence.get("official_site_p856") or []:
            if safe_url(site):
                links.append({"label": "공식 웹사이트(Wikidata P856)", "url": site})

        # 수집기는 후보에 페이지 주소·이름을 함께 남김(오프라인 재현은 주소가 127.0.0.1 이라 이름으로도 찾음)
        sentences = self.pool.fetch_all(
            "SELECT raw_text, status, exclude_reason FROM quote_candidates WHERE source_url = %s OR source_name = %s "
            "ORDER BY candidate_id LIMIT 30", (r["url"], str(r["name"])[:100]))
        codes = DataUsageRepository(self.pool).for_targets("crawl_page", [page_id]).get(page_id, [])
        return {
            "usage_type": codes, "usage_labels": usage_labels(codes), "curation": self._curation_of(page_id),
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
            "source_type": r["source_type"], "source_type_label": SOURCE_TYPE_LABELS.get(r["source_type"], r["source_type"]),
            "usage_status": r["usage_status"], "usage_label": USAGE_LABELS.get(r["usage_status"], r["usage_status"]),
            "servable": r["usage_status"] in SERVABLE_USAGE, "collect_mode": r["collect_mode"],
            "organization": r["organization"], "published_on": r["published_on"],
            "translation": r["translation"], "translation_label": TRANSLATION_LABELS.get(r["translation"], r["translation"]),
            "primary_score": None if r["primary_score"] is None else int(r["primary_score"]), "domain": r["domain"],
            "sentences": [{"text": s["raw_text"], "status": s["status"], "reason": s["exclude_reason"]}
                          for s in sentences],
        }
