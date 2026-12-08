"""웹크롤러 자동 수집 — 실제 MySQL 통합 테스트(선택 실행).

실행 조건: ``AIDEUL_TEST_MYSQL=1``(또는 ``AIDUL_TEST_MYSQL=1``)과 ``MYSQL_PASSWORD`` 가 있을 때.
DB 이름은 ``MYSQL_TEST_DATABASE``(기본 aideul_test). 이 DB 의 자동 수집 표·quote_candidates 는 테스트가 비웁니다.

    # Windows PowerShell 예
    $env:AIDUL_TEST_MYSQL="1"; $env:MYSQL_PASSWORD="<비밀번호>"; $env:MYSQL_TEST_DATABASE="aidul_test"
    python -m pytest tests/test_crawl_scheduler_mysql.py -q

검증: 시간 칸 한 번만 차지(slot_key UNIQUE) · GET_LOCK 배타 · 실행 기록·소스 상태·요약 ·
      스케줄러 → 실제 수집기 자식 프로세스(오프라인 고정 HTML) → quote_candidates·quote_source_checks 저장(끝에서 끝까지).
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import make_settings

FLAG = os.environ.get("AIDEUL_TEST_MYSQL") == "1" or os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDEUL_TEST_MYSQL=1(또는 AIDUL_TEST_MYSQL=1)과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aideul_test")
FIXTURE_SOURCES = ["wikisource_yun_dongju", "gutenberg_anne"]  # 정적 소스만(크롬 없이)


@pytest.fixture(scope="module")
def db():
    """테스트 DB 풀·설정·저장소(자동 수집 표는 비우고 시작)."""
    from app.db.mysql import MySQLPool
    from app.db.store import MySQLStore
    from app.services.crawl_scheduler import CrawlRepository
    from app.services.quote_service import load_quotes

    settings = make_settings(use_mysql=True, mysql_database=TEST_DB, mysql_password=os.environ["MYSQL_PASSWORD"],
                             crawl_schedule=True, crawl_fixtures_dir="tests/fixtures/crawler")
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    MySQLStore(pool).sync_quotes(load_quotes(settings.quotes_path))  # quote_source_checks FK 충족
    for table in ("crawl_runs", "crawl_source_state", "quote_source_checks", "quote_candidates"):
        pool.execute(f"DELETE FROM {table}")  # nosec B608 - 고정 표 이름(테스트 DB)
    yield settings, pool, CrawlRepository(pool, settings)
    MySQLPool.reset()


def test_schema_has_the_scheduler_tables(db):
    _, pool, _ = db
    names = {next(iter(r.values())) for r in pool.fetch_all("SHOW TABLES")}
    assert {"crawl_runs", "crawl_source_state", "quote_source_checks"} <= names


def test_each_time_slot_runs_only_once_even_with_many_servers(db):
    _, _, repo = db
    now = datetime.now(timezone.utc)
    first = repo.claim_run("schedule:2030-01-01T00:10+09:00", "schedule", "crawl", ["a"], "server-1:1", now)
    second = repo.claim_run("schedule:2030-01-01T00:10+09:00", "schedule", "crawl", ["a"], "server-2:1", now)
    assert first and second is None
    repo.finish_run(first, "done", now, 10, 1, 1, {}, "ok")


def test_only_one_crawl_holds_the_lock(db):
    _, _, repo = db
    lock = repo.try_lock()
    try:
        assert lock is not None and repo.try_lock() is None
    finally:
        lock.release()
    again = repo.try_lock()
    assert again is not None
    again.release()


def test_records_source_state_overview_and_stale_cleanup(db):
    _, pool, repo = db
    now = datetime.now(timezone.utc)
    run_id = repo.claim_run("manual:2030-01-02T01:00+09:00", "manual", "crawl", ["s1", "s2"], "pytest:1", now)
    repo.record_sources(run_id, {"s1": {"status": "ok", "candidates": 5},
                                 "s2": {"status": "failed", "candidates": 0, "error": "ConnectError"}},
                        now, {}, timedelta(hours=20), timedelta(minutes=30), server_stopped=False)
    repo.finish_run(run_id, "partial", now, 1234, 5, 5, {"exit_code": 0}, "소스 1/2곳")
    states = repo.source_states()
    assert states["s1"].last_status == "ok" and states["s1"].consecutive_failures == 0
    assert states["s2"].consecutive_failures == 1
    assert abs((states["s2"].next_due_at - now) - timedelta(minutes=30)) < timedelta(seconds=2)
    ov = repo.overview(timedelta(minutes=14))
    assert ov["last_crawl"]["status"] == "partial" and ov["sources"]["failing"] >= 1
    started = datetime.fromisoformat(ov["last_crawl"]["started_at_utc"])
    assert abs(started - now) < timedelta(seconds=2)  # DATETIME(UTC) — MySQL 세션 시간대와 무관
    stale = repo.claim_run("schedule:2030-01-03T00:00+09:00", "schedule", "crawl", [], "dead:1",
                           now - timedelta(hours=1))
    assert repo.mark_stale_running(now - timedelta(minutes=20), now) >= 1
    row = pool.fetch_one("SELECT status FROM crawl_runs WHERE run_id=%s", (stale,))
    assert row["status"] == "failed"
    for table in ("crawl_runs", "crawl_source_state"):
        pool.execute(f"DELETE FROM {table}")  # nosec B608 - 다음 테스트(끝에서 끝까지)를 깨끗하게


def test_end_to_end_scheduler_runs_the_real_crawler_and_saves_to_mysql(db, tmp_path, monkeypatch):
    """스케줄러 → 별도 프로세스 수집기(오프라인 고정 HTML) → MySQL 저장 → 다음 칸은 원문 대조 → 쉼."""
    from app.services.crawl_scheduler import CrawlScheduler, build_config

    settings, pool, repo = db
    monkeypatch.setenv("USE_MYSQL", "true")  # 자식 프로세스(수집기)가 같은 테스트 DB 에 저장하도록
    monkeypatch.setenv("MYSQL_DATABASE", TEST_DB)
    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "crawler_status.json"))
    config = build_config(settings.model_copy(update={"reports_dir": tmp_path}), FIXTURE_SOURCES)
    clock = [datetime.now(timezone.utc)]
    sched = CrawlScheduler(config, repo, host="pytest:e2e", clock=lambda: clock[0])
    now = clock[0]

    first = asyncio.run(sched.run_once("manual", now))
    assert first["status"] == "done" and first["task"] == "crawl" and first["sources"] == FIXTURE_SOURCES
    stored = pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"]
    assert stored == first["saved"] > 0
    states = repo.source_states()
    assert {states[s].last_status for s in FIXTURE_SOURCES} == {"ok"}

    clock[0] = now + timedelta(minutes=1)
    second = asyncio.run(sched.run_once("manual", clock[0]))
    assert second["task"] == "verify" and second["status"] == "done"
    checks = {r["status"]: int(r["n"]) for r in pool.fetch_all(
        "SELECT status, COUNT(*) AS n FROM quote_source_checks GROUP BY status")}
    assert checks.get("verified", 0) >= 1

    clock[0] = now + timedelta(minutes=2)
    third = asyncio.run(sched.run_once("manual", clock[0]))
    assert third["status"] == "idle"
    clock[0] = now + timedelta(hours=21)  # 하루 뒤: 다시 수집하지만 이미 있는 문장은 저장하지 않음
    again = asyncio.run(sched.run_once("manual", clock[0]))
    assert again["task"] == "crawl" and again["saved"] == 0
    assert pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"] == stored
