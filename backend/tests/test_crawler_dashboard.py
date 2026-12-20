"""「웹크롤러」 탭 API — 권한·저장소 확인과 집계 규칙(MySQL 없이)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

from app.services.crawl_scheduler import resolve_timezone
from app.services.crawler_dashboard import (
    CrawlerDashboard,
    add_months,
    empty_period,
    fold_period,
    like_pattern,
    local_bounds,
    period_range,
    safe_url,
)

KST = resolve_timezone("Asia/Seoul")


def test_dashboard_needs_login(client):
    assert client.get("/api/v1/crawler/dashboard").status_code == 401


def test_dashboard_explains_that_records_live_in_mysql(client, api_headers):
    res = client.get("/api/v1/crawler/dashboard", headers=api_headers)
    assert res.status_code == 503 and "MySQL" in res.json()["detail"]


def test_accounts_without_ops_rights_get_403(client, api_headers, monkeypatch):
    from app.routers import crawler_dashboard as router

    monkeypatch.setattr(router, "can_check_integrations", lambda principal, settings: False)
    assert client.get("/api/v1/crawler/posts", headers=api_headers).status_code == 403


def test_kst_days_and_months_become_utc_ranges():
    utc = timezone.utc
    expected = (datetime(2026, 12, 8, 15, 0, tzinfo=utc).replace(tzinfo=None),
                datetime(2026, 12, 9, 15, 0, tzinfo=utc).replace(tzinfo=None))  # DB 는 UTC naive
    assert local_bounds(KST, date(2026, 12, 9), date(2026, 12, 10)) == expected
    assert period_range("month", date(2026, 12, 9)) == (date(2026, 12, 1), date(2027, 1, 1))
    assert period_range("year", date(2026, 12, 9)) == (date(2026, 1, 1), date(2027, 1, 1))
    assert add_months(date(2026, 12, 1), -11) == date(2026, 1, 1)


def test_period_counts_split_search_apis_from_page_collection():
    rows = [
        {"api": "mediawiki", "status": "success", "reason": None, "response_format": "json", "n": 10},
        {"api": "mediawiki", "status": "success", "reason": None, "response_format": "xml", "n": 2},
        {"api": "wikidata", "status": "failure", "reason": "timeout", "response_format": None, "n": 1},
        {"api": "gutendex", "status": "failure", "reason": "not_found", "response_format": "json", "n": 3},
        {"api": "openai", "status": "skipped", "reason": "llm_unavailable", "response_format": None, "n": 1},
        {"api": "crawl_static", "status": "success", "reason": None, "response_format": None, "n": 5},
        {"api": "crawl_selenium", "status": "failure", "reason": "timeout", "response_format": None, "n": 1},
    ]
    day = date(2026, 12, 9)
    out = fold_period(empty_period("day", day, day, date(2026, 12, 10)), rows)
    search = out["search"]
    assert (search["total"], search["success"], search["failure"], search["skipped"]) == (17, 12, 4, 1)
    assert search["xml_converted"] == 2
    # 검색 API 14종이 호출 0건이어도 모두 나옴(14~18 국립중앙도서관·국회 3종·외교부 포함), 묶음 4개
    # 2026-12-20: openai_judge(후보 문장 선별) 추가 — OpenAI 묶음 안
    assert [a["api"] for a in search["by_api"]][:7] == ["openai", "openai_search", "openai_judge", "mediawiki",
                                                        "wikidata", "wikiquote", "gutendex"]
    assert {"nl_isbn", "assembly_guest", "mofa_speech", "assembly_inaugural", "assembly_policy"} <= {
        a["api"] for a in search["by_api"]}
    assert [g["group"] for g in search["groups"]] == ["llm", "wiki", "catalog", "public"]
    assert sum(g["total"] for g in search["groups"]) == search["total"]
    assert search["reasons"][0] == {"reason": "not_found", "label": "검색 결과 없음", "count": 3}
    assert out["collect"] == {"total": 6, "success": 5, "failure": 1,
                              "reasons": [{"reason": "timeout", "label": "시간 초과", "count": 1}]}


def test_only_https_links_and_literal_search_text():
    assert safe_url("https://ko.wikisource.org/wiki/운수_좋은_날")
    assert safe_url("javascript:alert(1)") is None and safe_url("http://insecure.example") is None
    assert like_pattern("100%_off") == "%100\\%\\_off%"


class FakePool:
    """마지막 SQL·인자를 기억하는 풀(바인딩 확인용)."""

    def __init__(self, rows=None):
        self.rows = rows or []
        self.calls: list[tuple[str, tuple]] = []

    def fetch_all(self, sql, args=()):
        self.calls.append((sql, tuple(args)))
        return list(self.rows)

    def fetch_one(self, sql, args=()):
        self.calls.append((sql, tuple(args)))
        return {"n": 0}


def test_board_filters_are_bound_parameters_not_sql_text():
    pool = FakePool()
    CrawlerDashboard(pool, KST).posts(2, 15, "x' OR 1=1 --", "ko", "discovered")
    sql, args = pool.calls[-1]
    assert "OR 1=1" not in sql and args[:3] == ("%x' OR 1=1 --%",) * 3 and args[-2:] == (15, 15)


def test_trend_has_twelve_months_ending_with_the_query_month():
    rows = [{"api": "mediawiki", "status": "success", "n": 4}, {"api": "crawl_static", "status": "success", "n": 2},
            {"api": "crawl_static", "status": "failure", "n": 1}]
    trend = CrawlerDashboard(FakePool(rows), KST).trend(date(2026, 12, 9))
    assert trend["months"][0] == "2026-01" and trend["months"][-1] == "2026-12" and len(trend["labels"]) == 12
    media = next(s for s in trend["apis"] if s["api"] == "mediawiki")
    assert media["values"] == [4] * 12 and trend["collect_success"] == [2] * 12 and trend["collect_failure"] == [1] * 12


def test_dashboard_today_uses_the_crawl_timezone():
    board = CrawlerDashboard(SimpleNamespace(), KST)
    assert board.today() == datetime.now(timezone.utc).astimezone(KST).date()
