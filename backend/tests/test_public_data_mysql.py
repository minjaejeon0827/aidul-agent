"""공공 데이터 — 실제 MySQL 통합 테스트(선택 실행): 중복 검사 저장·호출 기록·질의 캐시·대시보드·웹크롤러 다리.

실행 조건: ``AIDUL_TEST_MYSQL=1``(또는 ``AIDUL_TEST_MYSQL=1``)과 ``MYSQL_PASSWORD``.
DB 는 ``MYSQL_TEST_DATABASE``(기본 aidul_test). openapi_calls·openapi_items·openapi_queries 는 테스트가 비웁니다.

    $env:AIDUL_TEST_MYSQL="1"; $env:MYSQL_PASSWORD="<비밀번호>"; $env:MYSQL_TEST_DATABASE="aidul_test"
    python -m pytest tests/test_public_data_mysql.py -q
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from tests.conftest import make_settings

FLAG = os.environ.get("AIDUL_TEST_MYSQL") == "1" or os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDUL_TEST_MYSQL=1(또는 AIDUL_TEST_MYSQL=1)과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aidul_test")
KEY = "career-mysql-key-123456"
TABLES = ("openapi_calls", "openapi_items", "openapi_queries")


@pytest.fixture()
def env():
    """테스트 DB 풀(공공 데이터 표 비움)·설정."""
    from app.db.mysql import MySQLPool

    settings = make_settings(use_mysql=True, mysql_database=TEST_DB, mysql_password=os.environ["MYSQL_PASSWORD"],
                             careernet_api_key=KEY, data_go_kr_service_key="", kosis_api_key="", easylaw_api_key="",
                             nl_cert_key="", assembly_api_key="", openapi_timeout_s=2.0)
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    for table in TABLES:
        pool.execute(f"DELETE FROM {table}")  # nosec B608 - 고정 표 이름(테스트 DB)
    yield SimpleNamespace(settings=settings, pool=pool, state={"jobs": [
        {"seq": "11", "job": "소방관", "aptitude": "체력"}, {"seq": "12", "job": "요리사", "aptitude": "손재주"}]})
    MySQLPool.reset()


def _registry(env, calls: list[str], *, fail: bool = False):
    from app.openapi_clients.registry import OpenApiRegistry

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if fail:
            return httpx.Response(503, text="busy")
        if "juniorjobsinfo" in request.url.path:
            return httpx.Response(200, json={"jobs": env.state["jobs"], "count": len(env.state["jobs"])})
        return httpx.Response(200, json={"result": [[{"qno": "6", "name": "직업흥미검사(H)"}]]})

    return OpenApiRegistry(env.settings, transport=httpx.MockTransport(handler))


def test_save_items_inserts_new_skips_duplicates_and_updates_changed(env):
    from app.public_data.repository import PublicDataRepository

    repo = PublicDataRepository(env.pool)
    now = datetime.now(timezone.utc)
    items = [{"seq": "1", "job": "소방관"}, {"seq": "2", "job": "요리사"}, {"seq": "1", "job": "소방관"}]
    first = repo.save_items("careernet", "careernet:junior_jobs", items, "reference", "공공누리", now)
    assert (first.received, first.new, first.changed, first.duplicate) == (3, 2, 0, 1)  # 같은 응답 안 중복 1
    again = repo.save_items("careernet", "careernet:junior_jobs", items[:2], "warmup", "공공누리", now)
    assert (again.new, again.changed, again.duplicate) == (0, 0, 2) and again.item_ids == first.item_ids
    changed = repo.save_items("careernet", "careernet:junior_jobs", [{"seq": "2", "job": "요리사(셰프)"}], "proxy",
                              "공공누리", now)
    assert (changed.new, changed.changed, changed.duplicate) == (0, 1, 0)
    rows = env.pool.fetch_all("SELECT item_key, title, seen_count, change_count, first_caller FROM openapi_items "
                              "ORDER BY item_key")
    assert [(r["item_key"], r["title"], r["seen_count"], r["change_count"]) for r in rows] == [
        ("1", "소방관", 2, 0), ("2", "요리사(셰프)", 3, 1)]
    assert {r["first_caller"] for r in rows} == {"reference"}  # 처음 받은 경로는 그대로
    # 다른 데이터셋이면 같은 키라도 따로 저장
    other = repo.save_items("careernet", "careernet:jobs", [{"seq": "1", "job": "소방관"}], "proxy", None, now)
    assert other.new == 1


def test_gateway_logs_every_call_and_dashboard_counts_them(env):
    from app.core.errors import ServiceError
    from app.openapi_clients.registry import OpenApiRegistry
    from app.public_data.dashboard import PublicDataDashboard
    from app.public_data.gateway import build_gateway
    from app.services.crawl_scheduler import resolve_timezone

    calls: list[str] = []
    gateway = build_gateway(env.settings, _registry(env, calls), env.pool)
    first = asyncio.run(gateway.fetch("careernet", {"kind": "junior_jobs"}, caller="reference",
                                      query_ttl=timedelta(days=7)))
    assert first.new_items == 2
    env.state["jobs"].append({"seq": "13", "job": "우주 비행사", "aptitude": "과학"})
    second = asyncio.run(gateway.fetch("careernet", {"kind": "junior_jobs"}, caller="warmup", use_cache=False))
    assert (second.new_items, second.duplicate_items) == (1, 2)  # 새 데이터만 저장
    cached = asyncio.run(gateway.fetch("careernet", {"kind": "junior_jobs"}, caller="reference",
                                       query_ttl=timedelta(days=7)))
    assert cached.origin == "db" and len(calls) == 2
    asyncio.run(gateway.fetch("careernet", {"kind": "psych_tests"}, caller="integration", use_cache=False))
    assert env.pool.fetch_one("SELECT COUNT(*) AS n FROM openapi_items WHERE dataset='careernet:psych_tests'")["n"] == 0
    # 기관 장애: 저장된 질의가 있으면 지난 데이터(stale), 없으면 오류 + 실패 기록
    down = build_gateway(env.settings, _registry(env, [], fail=True), env.pool)
    stale = asyncio.run(down.fetch("careernet", {"kind": "junior_jobs"}, caller="reference",
                                   query_ttl=timedelta(seconds=0), use_cache=False))
    assert stale.stale and len(stale.items) == 3
    no_key = build_gateway(env.settings, OpenApiRegistry(env.settings), env.pool)
    with pytest.raises(ServiceError):
        asyncio.run(no_key.fetch("nl_isbn", {"title": "운수"}, caller="proxy"))

    rows = env.pool.fetch_all("SELECT caller, status, reason, items, new_items, dup_items, stale FROM openapi_calls "
                              "ORDER BY call_id")
    assert [(r["caller"], r["status"]) for r in rows] == [
        ("reference", "success"), ("warmup", "success"), ("integration", "success"), ("reference", "failure"),
        ("proxy", "skipped")]
    assert rows[1]["new_items"] == 1 and rows[1]["dup_items"] == 2 and rows[3]["stale"] == 1
    assert rows[4]["reason"] == "key_missing"
    assert KEY not in str(env.pool.fetch_all("SELECT payload FROM openapi_items"))

    board = PublicDataDashboard(env.pool, resolve_timezone("Asia/Seoul"))
    summary = board.summary(board.today())
    day = summary["periods"][0]
    assert (day["total"], day["success"], day["failure"], day["skipped"]) == (5, 3, 1, 1)
    assert day["new_items"] == 3 and day["stale"] == 1
    assert {r["reason"] for r in day["reasons"]} == {"http_error"} or day["reasons"]
    assert summary["trend"]["success"][-1] == 3 and summary["trend"]["new_items"][-1] == 3
    assert summary["storage"]["items"] == 3 and summary["storage"]["duplicates_skipped"] == 2
    assert next(q for q in summary["quota"] if q["source"] == "careernet")["used"] == 4
    page = board.items(1, 15, None, "life", None)
    assert page["total"] == 3 and page["items"][0]["service"] == "한국직업능력연구원_커리어넷 직업정보"
    assert board.items(1, 15, "소방", None, None)["total"] == 1
    assert board.items(1, 15, None, "speech", None)["total"] == 0
    detail = board.item(page["items"][0]["id"])
    assert detail and detail["fields"] and detail["first_caller_label"] and detail["usage"]
    assert board.item(999_999_999) is None


def test_crawler_bridge_shares_calls_and_items(env):
    from app.openapi_clients.registry import OpenApiRegistry
    from crawler.discover import public_data_sink
    from crawler.discovery.http import PoliteApiClient
    from crawler.discovery.official import OpenApiBridge

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"jobs": [{"seq": "77", "job": "작가"}], "count": 1})

    transport = httpx.MockTransport(handler)
    polite = PoliteApiClient("pytest-agent/1.0", interval_s=0, transport=transport)
    bridge = OpenApiBridge(env.settings, polite, OpenApiRegistry(env.settings), sink=public_data_sink(env.settings,
                                                                                                         env.pool))
    assert bridge.fetch("careernet", {"kind": "junior_jobs"}, "verify", "작가") == [{"seq": "77", "job": "작가"}]
    assert bridge.fetch("nl_isbn", {"title": "운수"}, "verify", "책") is None  # 키 없음 → 건너뜀도 기록
    rows = env.pool.fetch_all("SELECT source, caller, status, reason, new_items FROM openapi_calls ORDER BY call_id")
    assert [(r["source"], r["caller"], r["status"], r["reason"], r["new_items"]) for r in rows] == [
        ("careernet", "crawler", "success", None, 1), ("nl_isbn", "crawler", "skipped", "key_missing", 0)]
