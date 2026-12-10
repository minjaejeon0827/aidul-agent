"""웹크롤러 자동 수집 — 실제 MySQL 통합 테스트(선택 실행).

실행 조건: ``AIDUL_TEST_MYSQL=1``(또는 ``AIDUL_TEST_MYSQL=1``)과 ``MYSQL_PASSWORD`` 가 있을 때.
DB 이름은 ``MYSQL_TEST_DATABASE``(기본 aidul_test). 이 DB 의 자동 수집 표·quote_candidates 는 테스트가 비웁니다.

    # Windows PowerShell 예
    $env:AIDUL_TEST_MYSQL="1"; $env:MYSQL_PASSWORD="<비밀번호>"; $env:MYSQL_TEST_DATABASE="aidul_test"
    python -m pytest tests/test_crawl_scheduler_mysql.py -q

검증: 시간 칸 한 번만 차지(slot_key UNIQUE) · GET_LOCK 배타 · 실행 기록·소스 상태·요약 ·
      스케줄러 → 실제 수집기·작품 찾기 자식 프로세스(오프라인 고정 HTML·가짜 검색 API) → quote_candidates·자동 발견 표·
      quote_source_checks 저장 → 하루 뒤에는 완료 목록을 다시 받지 않고 새 작품 찾기(끝에서 끝까지).
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import make_settings

FLAG = os.environ.get("AIDUL_TEST_MYSQL") == "1" or os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDUL_TEST_MYSQL=1(또는 AIDUL_TEST_MYSQL=1)과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aidul_test")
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
    for table in ("crawl_runs", "crawl_source_state", "quote_source_checks", "quote_candidates", "crawl_api_calls",
                  "crawl_work_pages", "crawl_works", "crawl_domains"):  # crawl_page_meta 는 crawl_work_pages 와 함께 지워짐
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
    """스케줄러 → 별도 프로세스(오프라인 고정 HTML·가짜 검색 API) → MySQL.

    순서: 기본 수집처 수집 → 새 작품 찾기(1~3단계) → 대기열 2쪽씩 수집·완료 목록(4·5단계) → 원문 대조 → 쉼
          → 하루 뒤: 이미 모은 페이지는 다시 받지 않고(저장 0) 새 작품 찾기만.
    """
    import yaml

    from app.services.crawl_scheduler import CrawlScheduler, build_config
    from crawler.discovery.models import PageSource

    settings, pool, repo = db
    data_dir = tmp_path / "data"
    monkeypatch.setenv("USE_MYSQL", "true")  # 자식 프로세스(수집기)가 같은 테스트 DB 에 저장하도록
    monkeypatch.setenv("MYSQL_DATABASE", TEST_DB)
    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "crawler_status.json"))
    monkeypatch.setenv("CRAWL_DISCOVERY_DIR", str(data_dir))
    monkeypatch.setenv("OPENAI_API_KEY", "")
    config = build_config(settings.model_copy(update={"reports_dir": tmp_path, "crawl_discovery_dir": data_dir,
                                                      "crawl_discovery_works_per_region": 4}), FIXTURE_SOURCES)
    clock = [datetime.now(timezone.utc)]
    sched = CrawlScheduler(config, repo, host="pytest:e2e", clock=lambda: clock[0])
    now = clock[0]

    def tick(minutes: float) -> dict:
        clock[0] = now + timedelta(minutes=minutes)
        return asyncio.run(sched.run_once("manual", clock[0]))

    first = tick(0)
    assert first["status"] == "done" and first["task"] == "crawl" and first["sources"] == FIXTURE_SOURCES
    stored = pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"]
    assert stored == first["saved"] > 0
    states = repo.source_states()
    assert {states[s].last_status for s in FIXTURE_SOURCES} == {"ok"}

    found = tick(1)  # 수집할 기본 수집처가 없고 대기열이 비었으니 새 출처 찾기(문학·공식 연설·웹 검색 3갈래)
    # 문학 7쪽(메밀꽃 = Wikidata 시간 초과 → 공유저작물 목록으로 확인) + 공식 연설 Open API 4쪽 + 웹 검색 2쪽
    assert found["task"] == "discover" and found["status"] == "done" and found["saved"] == 13
    queue = yaml.safe_load((data_dir / "sources.yaml").read_text(encoding="utf-8"))["sources"]
    assert len(queue) == 13 and all(set(item) == set(PageSource.YAML_FIELDS) for item in queue)  # 9개 항목 그대로
    assert {item["mode"] for item in queue} >= {"static", "pdf", "openapi"}

    crawled = [tick(2 + i) for i in range(7)]  # 대기열 2쪽씩
    assert [(r["task"], r.get("config")) for r in crawled] == [("crawl", "queue")] * 7
    assert yaml.safe_load((data_dir / "sources.yaml").read_text(encoding="utf-8"))["sources"] == []
    done = yaml.safe_load((data_dir / "completed_sources.yaml").read_text(encoding="utf-8"))["sources"]
    assert len(done) == 2 + 12  # 기본 수집처 2 + 자동 발견 12(봄봄은 본문 없음 → failed)
    pages = {r["status"]: int(r["n"]) for r in pool.fetch_all(
        "SELECT status, COUNT(*) AS n FROM crawl_work_pages GROUP BY status")}
    assert pages == {"collected": 14, "failed": 1}
    usage = {r["usage_status"]: int(r["n"]) for r in pool.fetch_all(
        "SELECT usage_status, COUNT(*) AS n FROM crawl_page_meta GROUP BY usage_status")}
    assert usage.get("political_speech", 0) >= 4 and "needs_review" not in usage  # 승인 대기 출처는 대기열에 없음
    assert not any(tmp_path.glob("crawler_runs/*/texts"))  # 본문 파일은 DB 로 옮긴 뒤 지움
    assert not any((data_dir / "api_texts").glob("*.txt"))  # Open API 본문도 수집 뒤 지움

    verify = tick(9)
    assert verify["task"] == "verify" and verify["status"] == "done"
    checks = {r["status"]: int(r["n"]) for r in pool.fetch_all(
        "SELECT status, COUNT(*) AS n FROM quote_source_checks GROUP BY status")}
    assert checks.get("verified", 0) >= 1

    assert tick(10)["status"] == "idle"
    stored = pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"]
    again = tick(21 * 60)  # 하루 뒤: 완료 목록은 다시 수집하지 않고 새 작품 찾기
    assert again["task"] == "discover"
    assert pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"] == stored
    overview = repo.overview(timedelta(minutes=15))
    assert overview["last_discover"]["status"] == "done" and overview["sources"]["tracked"] == len(FIXTURE_SOURCES)
