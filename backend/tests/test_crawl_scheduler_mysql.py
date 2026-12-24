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
import json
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
    assert states["s1"].last_candidates == 5  # 0 이면 기본 수집처를 며칠 뒤 다시 받음(E2E 3차 F-05)
    pool.execute("INSERT INTO quote_source_checks (quote_id, status, score, url, checked_at_utc) VALUES "
                 "('Q001','verified',100,NULL,%s),('Q044','mismatch',71,NULL,%s)", (now, now))
    assert repo.overview(timedelta(minutes=14))["check_items"] == [{"quote_id": "Q044", "status": "mismatch"}]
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

    순서: 기본 수집처 수집 → 새 작품 찾기(1~3단계) → 대기열 2쪽씩 수집·완료 목록(4·5단계)
          → (2026-12-20) 대기열이 비면 같은 밤에 다시 찾기(하룻밤 예산) → 새 쪽 0개면 30분 쉬는 동안 원문 대조
          → 남는 칸은 후보 문장 AI 1차 선별(crawler.curate, 오프라인은 규칙 판정) → 쉼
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

    refill = tick(9)  # 2026-12-20: 예전에는 여기서 원문 대조 뒤 05:50 까지 쉼 — 이제 같은 밤에 다시 찾음
    assert refill["task"] == "discover" and "오늘 밤 2/3회" in refill["reason"], refill
    tasks: list[str] = []
    verify: dict = {}
    curate: dict = {}
    for i in range(10, 40):
        out = tick(i)
        tasks.append(out["task"])
        verify = out if out["task"] == "verify" else verify
        curate = out if out["task"] == "curate" and not curate else curate
        if out["task"] == "idle":
            break
    assert verify.get("status") == "done", tasks
    checks = {r["status"]: int(r["n"]) for r in pool.fetch_all(
        "SELECT status, COUNT(*) AS n FROM quote_source_checks GROUP BY status")}
    assert checks.get("verified", 0) >= 1
    assert curate.get("status") == "done" and tasks[-1] == "idle", tasks  # 남는 칸은 후보 선별, 다 하면 쉼
    reviews = int(pool.fetch_one("SELECT COUNT(*) AS n FROM candidate_reviews")["n"])
    assert reviews > 0 and pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates c LEFT JOIN candidate_reviews r "
                                          "ON r.candidate_id=c.candidate_id WHERE c.status='collected' "
                                          "AND r.candidate_id IS NULL")["n"] == 0
    stored = pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"]
    again = tick(21 * 60)  # 하루 뒤: 완료 목록은 다시 수집하지 않고 새 작품 찾기
    assert again["task"] == "discover"
    assert pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"] == stored
    overview = repo.overview(timedelta(minutes=15))
    assert overview["last_discover"]["status"] == "done" and overview["sources"]["tracked"] == len(FIXTURE_SOURCES)


def test_production_night_is_not_starved_and_survives_fresh_job_containers(db, tmp_path, monkeypatch):
    """운영 12-18 재현 → 개선 확인(실제 MySQL·실제 수집기·작품 찾기 자식 프로세스, 오프라인 고정 HTML).

    1) 기본 수집처 수집 뒤 검토 대기 문장이 12,661건(책 3권)이어도 다음 칸은 '쉼'이 아니라 작품 찾기
       (예전: '검토 대기 후보 12661건 — 작품 찾기 쉼(기준 500건)' 으로 05:50 까지 쉼).
    2) Cloud Run Job 처럼 칸 사이에 대기열 YAML 이 사라져도 DB 원본에서 다시 만들어 대기열을 수집.
    3) 최근 7일 새 글이 기준 이상이면 '사람 검토 속도' 쉼 + 다시 찾는 시각 안내, 7일 뒤 저절로 다시 찾음(기아 방지).
    """
    import hashlib

    from app.services.crawl_scheduler import CrawlScheduler, build_config

    settings, pool, repo = db
    for table in ("crawl_runs", "crawl_source_state", "quote_source_checks", "quote_candidates", "crawl_api_calls",
                  "crawl_work_pages", "crawl_works", "crawl_domains"):
        pool.execute(f"DELETE FROM {table}")  # nosec B608 - 고정 표 이름(테스트 DB)
    bucket = tmp_path / "bucket" / "crawler"  # 운영: CRAWL_DISCOVERY_DIR=/app/reports/crawler(버킷 마운트)
    monkeypatch.setenv("USE_MYSQL", "true")
    monkeypatch.setenv("MYSQL_DATABASE", TEST_DB)
    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "crawler_status.json"))
    monkeypatch.setenv("CRAWL_DISCOVERY_DIR", str(bucket))
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.delenv("CRAWL_DISCOVERY_REVIEW_BACKLOG", raising=False)  # 자식 프로세스는 기본 500(문장) 그대로
    config = build_config(settings.model_copy(update={
        "reports_dir": tmp_path, "crawl_discovery_dir": bucket, "crawl_discovery_works_per_region": 4,
        "crawl_discovery_review_pages": 10, "crawl_discovery_review_days": 7,
        "curation_enabled": False}), FIXTURE_SOURCES)  # 이 시험은 작품 찾기 기아만 봄(선별은 위 끝에서 끝까지 시험)
    clock = [datetime.now(timezone.utc)]
    sched = CrawlScheduler(config, repo, host="pytest:night", clock=lambda: clock[0])
    start = clock[0]

    def tick(minutes: float) -> dict:
        clock[0] = start + timedelta(minutes=minutes)
        return asyncio.run(sched.run_once("manual", clock[0]))

    assert tick(0)["task"] == "crawl"
    have = int(pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")["n"])
    rows = [(f"sentence {i}", hashlib.sha256(f"night{i}".encode()).hexdigest(), "a", "w", f"book{i % 3}",
             f"https://www.gutenberg.org/ebooks/{i % 3}", "collected") for i in range(12_661 - have)]
    pool.execute_many("INSERT INTO quote_candidates (raw_text, normalized_hash, author, work_title, source_name, "
                      "source_url, status) VALUES (%s,%s,%s,%s,%s,%s,%s)", rows)

    found = tick(1)  # ① 예전에는 여기서부터 밤새 'idle'
    assert found["task"] == "discover" and found["status"] == "done" and found["saved"] == 13, found
    waiting = int(pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates WHERE status='collected'")["n"])
    assert waiting > 12_000 and f"검토 대기 문장 {waiting}건" in found["reason"]  # 예전 기준(500)의 25배
    stats = pool.fetch_one("SELECT stats FROM crawl_runs WHERE task='discover' ORDER BY run_id DESC LIMIT 1")["stats"]
    stats = json.loads(stats) if isinstance(stats, str) else stats
    assert "skipped" not in stats and stats["api_calls"]  # 자식 프로세스가 문장 기준(500)으로 다시 쉬지 않음(--ignore-backlog)

    (bucket / "sources.yaml").unlink()  # ② 새 컨테이너: 대기열 사본이 없음(지난 칸의 디스크)
    crawled = []
    for i in range(10):
        out = tick(2 + i)
        if out["task"] != "crawl":
            break
        crawled.append(out)
    assert crawled and all(r.get("config") == "queue" and r["status"] in {"done", "partial"} for r in crawled)
    pages = {r["status"]: int(r["n"]) for r in pool.fetch_all(
        "SELECT status, COUNT(*) AS n FROM crawl_work_pages GROUP BY status")}
    assert pages.get("collected", 0) == 14 and "queued" not in pages  # 기본 2 + 자동 발견 12(봄봄은 본문 없음)

    rest = tick(21 * 60)  # ③ 하루 뒤: 최근 7일 새 글 14편 ≥ 기준 10편 → 쉼(이유·다시 찾는 시각)
    assert rest["task"] in {"idle", "verify"}
    if rest["task"] == "verify":
        rest = tick(21 * 60 + 10)
    assert rest["task"] == "idle" and "새로 모은 글 14편" in rest["reason"] and "이후 다시 찾음" in rest["reason"]
    later = tick(8 * 24 * 60)  # 7일이 지나면 저절로 다시 찾음
    assert later["task"] in {"discover", "verify"}
