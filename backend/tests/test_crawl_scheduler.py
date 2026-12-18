"""웹크롤러 자동 수집 스케줄러(app/services/crawl_scheduler.py)·외부 실행 진입점(crawler/auto_run.py) 테스트.

DB·인터넷 없이 돕니다(가짜 저장소·가짜 실행기). 실제 자식 프로세스 테스트는 짧은 파이썬 모듈을 띄워
시간 제한 → 정리 신호 → 강제 종료 순서를 확인합니다(신호 관련은 리눅스·macOS 에서만).
실제 MySQL 까지 붙인 테스트는 tests/test_crawl_scheduler_mysql.py 에 있습니다.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import textwrap
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.config import BACKEND_DIR
from app.services import crawl_scheduler as cs
from app.services.crawl_scheduler import (
    CrawlPlan,
    CrawlPlanner,
    CrawlProcessRunner,
    CrawlScheduler,
    CrawlWindow,
    ProcessOutcome,
    SourceState,
    create_crawl_scheduler,
    next_due_at,
    parse_hhmm,
    resolve_timezone,
    source_outcomes,
    summarize,
)
from tests.conftest import make_settings

KST = timezone(timedelta(hours=9), "Asia/Seoul")
POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM·프로세스 그룹 동작은 리눅스·macOS 에서 확인")


def kst(y: int, mo: int, d: int, h: int, mi: int, s: int = 0) -> datetime:
    """한국 시각."""
    return datetime(y, mo, d, h, mi, s, tzinfo=KST)


def night(interval: int = 10, start: str = "00:00", end: str = "06:00") -> CrawlWindow:
    """기본 수집 시간대(00:00~06:00, 10분)."""
    return CrawlWindow(KST, parse_hhmm(start), parse_hhmm(end), timedelta(minutes=interval))


# ── 시간대 ──────────────────────────────────────────────────────
def test_parse_hhmm_accepts_24_00_and_rejects_bad_values():
    assert parse_hhmm("24:00").hour == 0 and parse_hhmm("6:05").minute == 5
    for bad in ("25:00", "12:60", "ab", ""):
        with pytest.raises(ValueError):
            parse_hhmm(bad)


def test_window_contains_only_midnight_to_six():
    w = night()
    assert w.contains(kst(2026, 12, 9, 0, 0)) and w.contains(kst(2026, 12, 9, 5, 59))
    assert not w.contains(kst(2026, 12, 9, 6, 0)) and not w.contains(kst(2026, 12, 8, 23, 59))
    assert w.contains(datetime(2026, 12, 8, 15, 30, tzinfo=timezone.utc))  # UTC 15:30 = 한국 00:30


def test_next_slot_steps_every_ten_minutes_and_jumps_to_next_night():
    w = night()
    assert w.next_slot(kst(2026, 12, 8, 23, 55)) == kst(2026, 12, 9, 0, 0)
    assert w.next_slot(kst(2026, 12, 9, 0, 3)) == kst(2026, 12, 9, 0, 10)
    assert w.next_slot(kst(2026, 12, 9, 0, 10)) == kst(2026, 12, 9, 0, 10)  # 같은 시각 포함
    assert w.next_slot(kst(2026, 12, 9, 5, 55)) == kst(2026, 12, 10, 0, 0)  # 06:00 은 칸이 아님
    assert w.next_slot(kst(2026, 12, 9, 14, 0)) == kst(2026, 12, 10, 0, 0)


def test_current_slot_groups_late_wakeups_into_the_same_slot():
    w = night()
    assert w.current_slot(kst(2026, 12, 9, 0, 10, 3)) == kst(2026, 12, 9, 0, 10)
    assert w.current_slot(kst(2026, 12, 9, 5, 59, 59)) == kst(2026, 12, 9, 5, 50)
    assert w.current_slot(kst(2026, 12, 9, 6, 0)) is None


def test_window_across_midnight_and_full_day():
    w = night(start="22:00", end="02:00")
    assert w.contains(kst(2026, 12, 8, 23, 0)) and w.contains(kst(2026, 12, 9, 1, 50))
    assert not w.contains(kst(2026, 12, 9, 2, 0))
    assert w.next_slot(kst(2026, 12, 9, 1, 55)) == kst(2026, 12, 9, 22, 0)
    full = night(start="00:00", end="00:00")
    assert full.contains(kst(2026, 12, 9, 13, 37)) and full.describe().startswith("00:00~00:00")


def test_timezone_falls_back_to_fixed_offset_without_tzdata(monkeypatch):
    import zoneinfo

    def _missing(name: str):
        raise zoneinfo.ZoneInfoNotFoundError(name)

    monkeypatch.setattr(zoneinfo, "ZoneInfo", _missing)
    tz = resolve_timezone("Asia/Seoul")
    assert datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc).astimezone(tz).hour == 0


# ── 계획(무엇을 할지) ───────────────────────────────────────────
NOW = kst(2026, 12, 9, 0, 20).astimezone(timezone.utc)
IDS = ["a", "b", "c", "d"]


def ok_state(sid: str, hours_ago: float) -> SourceState:
    at = NOW - timedelta(hours=hours_ago)
    return SourceState(sid, "ok", 0, at, at, at + timedelta(hours=20))


def test_never_collected_sources_go_first_in_yaml_order_two_at_a_time():
    planner = CrawlPlanner(IDS, per_run=2, verify_every=timedelta(hours=20))
    plan = planner.plan(NOW, {"a": ok_state("a", 30)}, None)
    assert plan.task == "crawl" and plan.sources == ("b", "c")


def test_fresh_sources_wait_and_old_ones_are_due():
    planner = CrawlPlanner(IDS, per_run=2, verify_every=None, refresh=timedelta(hours=20))
    states = {sid: ok_state(sid, 1) for sid in IDS} | {"d": ok_state("d", 25)}
    assert planner.plan(NOW, states, None) == CrawlPlan("crawl", ("d",), "수집할 차례인 소스 1곳 중 1곳")


def test_changing_refresh_hours_takes_effect_without_waiting_for_the_stored_due_time():
    states = {sid: ok_state(sid, 2) for sid in IDS}  # DB 에는 18시간 뒤로 예정돼 있음
    assert CrawlPlanner(IDS, 4, None, refresh=timedelta(hours=20)).plan(NOW, states, None).task == "idle"
    assert CrawlPlanner(IDS, 4, None, refresh=timedelta(hours=1)).plan(NOW, states, None).sources == tuple(IDS)


def test_failed_sources_follow_the_backoff_time():
    planner = CrawlPlanner(["x"], 1, None)
    waiting = SourceState("x", "failed", 2, NOW - timedelta(minutes=5), None, NOW + timedelta(minutes=55))
    due = SourceState("x", "failed", 2, NOW - timedelta(hours=2), None, NOW - timedelta(minutes=1))
    assert planner.plan(NOW, {"x": waiting}, None).task == "idle"
    assert planner.plan(NOW, {"x": due}, None).sources == ("x",)


def test_verify_runs_after_all_sources_are_fresh_then_idle_with_next_due_time():
    planner = CrawlPlanner(IDS, 2, timedelta(hours=20))
    states = {sid: ok_state(sid, 3) for sid in IDS}
    assert planner.plan(NOW, states, None).task == "verify"
    idle = planner.plan(NOW, states, NOW - timedelta(hours=1))
    assert idle.task == "idle" and idle.next_due == NOW + timedelta(hours=17)


def test_backoff_doubles_and_is_capped():
    refresh, retry = timedelta(hours=20), timedelta(minutes=30)
    assert next_due_at("ok", NOW, 0, refresh, retry) == NOW + refresh
    assert next_due_at("blocked", NOW, 0, refresh, retry) == NOW + refresh
    assert [next_due_at("failed", NOW, n, refresh, retry) - NOW for n in (1, 2, 3)] == [
        timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2)]
    assert next_due_at("failed", NOW, 12, refresh, retry) == NOW + refresh
    assert next_due_at("failed", NOW, 50, refresh, retry) == NOW + refresh


# ── 결과 요약 ───────────────────────────────────────────────────
CRAWL = CrawlPlan("crawl", ("a", "b"))
RESULT = {"candidates": 19, "mysql": {"saved": 16}, "by_status": {"collected": 16, "excluded": 3},
          "by_source": {"a": {"status": "ok", "candidates": 13}, "b": {"status": "ok", "candidates": 6}}}


def test_summary_done_partial_failed_timeout():
    done = summarize(CRAWL, ProcessOutcome("exited", 0, 3000, RESULT))
    assert done[:3] == ("done", 19, 16) and "새로 저장 16건" in done[4] and done[3]["exit_code"] == 0
    part = json.loads(json.dumps(RESULT))
    part["by_source"]["b"] = {"status": "failed", "error": "ConnectError"}
    assert summarize(CRAWL, ProcessOutcome("exited", 0, 3000, part))[0] == "partial"
    failed = summarize(CRAWL, ProcessOutcome("exited", 1, 3000, {"error": "설정 파일 없음"}))
    assert failed[0] == "failed" and "설정 파일 없음" in failed[4]
    timeout = summarize(CRAWL, ProcessOutcome("timeout", 143, 9000, RESULT, "시간 제한"))
    assert timeout[0] == "timeout" and timeout[1] == 19
    assert summarize(CRAWL, ProcessOutcome("error", None, 1, None, "실행 못 함"))[0] == "failed"


def test_verify_summary_counts_and_db_saves():
    plan = CrawlPlan("verify")
    out = summarize(plan, ProcessOutcome("exited", 0, 900, {"total": 4, "summary": {"verified": 3, "mismatch": 1},
                                                             "mysql": {"saved": 4}}))
    assert out[0] == "done" and out[1] == 4 and "verified 3, mismatch 1" in out[4] and "DB 저장 4건" in out[4]


def test_sources_without_result_get_the_process_status():
    outcomes = source_outcomes(CRAWL, ProcessOutcome("timeout", 143, 9000, {"by_source": {
        "a": {"status": "ok", "candidates": 3}, "b": {"status": "stopped"}}}))
    assert outcomes["a"]["status"] == "ok" and outcomes["b"]["status"] == "timeout"
    missing = source_outcomes(CRAWL, ProcessOutcome("error", None, 1, None, "실행 못 함"))
    assert {v["status"] for v in missing.values()} == {"failed"}


# ── 한 칸 실행(가짜 저장소·실행기) ──────────────────────────────
class FakeLock:
    def __init__(self) -> None:
        self.released = False

    def release(self) -> None:
        self.released = True


class FakeRepo:
    """CrawlRepository 와 같은 메서드를 가진 메모리 저장소."""

    def __init__(self, *, claim: bool = True, lock: bool = True, empty: bool = True,
                 states: dict[str, SourceState] | None = None) -> None:
        self.claim, self.lock_ok, self.empty = claim, lock, empty
        self.states = states or {}
        self.claims: list[tuple] = []
        self.finished: list[tuple] = []
        self.recorded: list[dict] = []
        self.locks: list[FakeLock] = []
        self.stale_calls = 0
        self.fail_finish = False

    def source_states(self):
        return dict(self.states)

    def last_finished_at(self, task):
        return None

    def is_empty(self):
        return self.empty

    def claim_run(self, slot_key, trigger, task, sources, host, started_at):
        self.claims.append((slot_key, trigger, task, tuple(sources)))
        return len(self.claims) if self.claim else None

    def try_lock(self):
        if not self.lock_ok:
            return None
        lock = FakeLock()
        self.locks.append(lock)
        return lock

    def finish_run(self, run_id, status, finished_at, duration_ms, candidates, saved, stats, message):
        if self.fail_finish and status != "failed":
            raise RuntimeError("DB 끊김")
        self.finished.append((run_id, status, candidates, saved, message))

    def record_sources(self, run_id, outcomes, now, states, refresh, retry, server_stopped):
        self.recorded.append(outcomes)

    def mark_stale_running(self, older_than, now):
        self.stale_calls += 1
        return 0

    def overview(self, grace):
        return {"last_crawl": None}


class FakeRunner:
    """CrawlProcessRunner 대신 결과만 돌려주는 실행기."""

    grace_s = 0.1

    def __init__(self, outcome: ProcessOutcome | None = None, delay: float = 0.0) -> None:
        self.outcome = outcome or ProcessOutcome("exited", 0, 1200, RESULT)
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    def run(self, module_args, deadline, log_path, result_path, stop):
        self.calls.append({"args": module_args, "remaining": deadline - time.monotonic(), "stop": stop})
        if self.delay:
            stop.wait(self.delay)
        return self.outcome


def make_config(tmp_path: Path, **over) -> cs.SchedulerConfig:
    base = {"window": night(), "sources": ["a", "b", "c"], "per_run": 2, "refresh": timedelta(hours=20),
            "retry": timedelta(minutes=30), "verify_every": timedelta(hours=20),
            "run_timeout": timedelta(minutes=9), "on_startup": "never", "startup_delay_s": 0.0, "keep_runs": 3,
            "runs_dir": tmp_path / "crawler_runs", "reports_dir": tmp_path, "quotes_path": tmp_path / "quotes.json"}
    base.update(over)
    return cs.SchedulerConfig(**base)


def make_scheduler(tmp_path, repo=None, runner=None, clock_at=None, **over) -> CrawlScheduler:
    clock_at = clock_at or kst(2026, 12, 9, 0, 10)
    return CrawlScheduler(make_config(tmp_path, **over), repo or FakeRepo(), runner or FakeRunner(),
                          clock=lambda: clock_at.astimezone(timezone.utc), host="pytest:1")


def test_run_once_claims_locks_runs_records_and_releases(tmp_path):
    repo, runner = FakeRepo(), FakeRunner()
    sched = make_scheduler(tmp_path, repo, runner)
    tick = asyncio.run(sched.run_once("schedule", kst(2026, 12, 9, 0, 10)))
    assert tick["status"] == "done" and tick["sources"] == ["a", "b"] and tick["saved"] == 16
    assert repo.claims == [("schedule:2026-12-09T00:10+09:00", "schedule", "crawl", ("a", "b"))]
    assert repo.finished[0][1:4] == ("done", 19, 16) and repo.locks[0].released
    assert set(repo.recorded[0]) == {"a", "b"} and repo.stale_calls == 1
    args = runner.calls[0]["args"]
    assert args[:2] == ["crawler.run_crawl", "--mysql"] and args[-3:] == ["--only", "a", "b"]
    assert "--trigger" in args and args[args.index("--trigger") + 1] == "schedule"


def test_second_server_skips_a_slot_already_claimed(tmp_path):
    repo, runner = FakeRepo(claim=False), FakeRunner()
    tick = asyncio.run(make_scheduler(tmp_path, repo, runner).run_once("schedule", kst(2026, 12, 9, 0, 10)))
    assert tick["status"] == "claimed_elsewhere" and not runner.calls and not repo.locks


def test_slot_is_closed_as_skipped_when_another_crawl_holds_the_lock(tmp_path):
    repo, runner = FakeRepo(lock=False), FakeRunner()
    tick = asyncio.run(make_scheduler(tmp_path, repo, runner).run_once("schedule", kst(2026, 12, 9, 0, 10)))
    assert tick["status"] == "skipped" and repo.finished[0][1] == "skipped" and not runner.calls


def test_failure_while_recording_closes_the_run_and_releases_the_lock(tmp_path):
    repo = FakeRepo()
    repo.fail_finish = True
    with pytest.raises(RuntimeError):
        asyncio.run(make_scheduler(tmp_path, repo).run_once("schedule", kst(2026, 12, 9, 0, 10)))
    assert repo.finished[-1][1] == "failed" and repo.locks[0].released


def test_idle_tick_does_not_touch_the_runs_table(tmp_path):
    fresh = {sid: SourceState(sid, "ok", 0, NOW, NOW, NOW + timedelta(hours=20)) for sid in ("a", "b", "c")}
    repo = FakeRepo(states=fresh)
    sched = make_scheduler(tmp_path, repo, verify_every=None)
    tick = asyncio.run(sched.run_once("schedule", kst(2026, 12, 9, 0, 20)))
    assert tick["status"] == "idle" and tick["next_due"] and not repo.claims


def test_six_oclock_cuts_the_last_run_short(tmp_path):
    runner = FakeRunner()
    at = kst(2026, 12, 9, 5, 55)
    asyncio.run(make_scheduler(tmp_path, runner=runner, clock_at=at).run_once("schedule", kst(2026, 12, 9, 5, 50)))
    assert 290 < runner.calls[0]["remaining"] <= 300  # 9분 제한보다 06:00 마감(5분 뒤)이 먼저


def test_verify_command_saves_to_mysql_and_uses_fixtures(tmp_path):
    sched = make_scheduler(tmp_path, fixtures_dir=tmp_path / "fx")
    args = sched.command(CrawlPlan("verify"), "schedule", tmp_path / "run")
    assert args[:2] == ["crawler.verify_sources", "--mysql"] and args[args.index("--fixtures") + 1] == str(tmp_path / "fx")


def test_old_run_folders_are_pruned(tmp_path):
    sched = make_scheduler(tmp_path, keep_runs=2)
    runs = tmp_path / "crawler_runs"
    for i in range(5):
        (runs / f"20261209T00{i}000_{i}_crawl").mkdir(parents=True)
    (runs / "keep-me").mkdir()
    sched._prune_runs()
    assert sorted(p.name for p in runs.iterdir()) == ["20261209T003000_3_crawl", "20261209T004000_4_crawl", "keep-me"]


def test_loop_runs_startup_crawl_then_stops_quickly(tmp_path):
    repo, runner = FakeRepo(empty=True), FakeRunner()

    async def scenario() -> float:
        sched = CrawlScheduler(make_config(tmp_path, on_startup="if_empty"), repo, runner, host="pytest:1")
        await sched.start()
        for _ in range(100):
            if repo.finished:
                break
            await asyncio.sleep(0.02)
        assert sched.snapshot()["loop_alive"]
        started = time.monotonic()
        await sched.stop()
        assert not sched.snapshot()["loop_alive"]
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 2.0
    assert repo.claims[0][1] == "startup" and repo.finished[0][1] == "done"
    assert repo.claims[0][0].count(":") == 3  # startup:YYYY-MM-DDTHH:MM+09:00 (분 단위 — 동시에 뜬 워커끼리 같은 칸)


def test_existing_data_means_no_startup_crawl(tmp_path):
    repo, runner = FakeRepo(empty=False), FakeRunner()

    async def scenario() -> None:
        sched = CrawlScheduler(make_config(tmp_path, on_startup="if_empty"), repo, runner, host="pytest:1")
        await sched.start()
        await asyncio.sleep(0.1)
        await sched.stop()

    asyncio.run(scenario())
    assert not repo.claims and not runner.calls


def test_stop_tells_a_running_crawl_to_finish(tmp_path):
    repo, runner = FakeRepo(empty=True), FakeRunner(delay=30)

    async def scenario() -> None:
        sched = CrawlScheduler(make_config(tmp_path, on_startup="always"), repo, runner, host="pytest:1")
        await sched.start()
        for _ in range(100):
            if runner.calls:
                break
            await asyncio.sleep(0.02)
        await sched.stop()

    started = time.monotonic()
    asyncio.run(scenario())
    assert time.monotonic() - started < 5 and runner.calls[0]["stop"].is_set()


# ── 만들기 ──────────────────────────────────────────────────────
def fake_store(backend: str = "mysql"):
    return SimpleNamespace(backend=backend, pool=SimpleNamespace())


def test_scheduler_is_off_in_tests_and_without_mysql():
    assert "테스트" in create_crawl_scheduler(make_settings(), fake_store()).disabled_reason
    off = create_crawl_scheduler(make_settings(crawl_schedule=False), fake_store())
    assert "CRAWL_SCHEDULE=false" in off.disabled_reason and off.repo is not None  # 기록 조회는 가능
    memory = create_crawl_scheduler(make_settings(crawl_schedule=True), fake_store("memory"))
    assert "USE_MYSQL" in memory.disabled_reason and memory.repo is None


def test_scheduler_reads_sources_yaml_and_fixture_folder():
    on = create_crawl_scheduler(make_settings(crawl_schedule=True), fake_store())
    assert on.enabled and len(on.config.sources) >= 7 and on.config.window.describe().startswith("00:00~06:00")
    fx = create_crawl_scheduler(make_settings(crawl_schedule=True, crawl_fixtures_dir="tests/fixtures/crawler"),
                                fake_store())
    assert fx.config.sources == ["wikisource_yun_dongju", "gutenberg_anne", "ctext_daodejing"]
    assert fx.config.fixtures_dir == BACKEND_DIR / "tests" / "fixtures" / "crawler"


def test_standalone_runner_ignores_the_in_server_switch():
    sched = create_crawl_scheduler(make_settings(crawl_schedule=False), pool=SimpleNamespace())
    assert sched.enabled  # crawler.auto_run 은 웹 서버 안 반복(CRAWL_SCHEDULE)과 따로 켭니다


def test_bad_window_setting_does_not_break_the_server():
    sched = create_crawl_scheduler(make_settings(crawl_schedule=True, crawl_window_start="25:00"), fake_store())
    assert not sched.enabled and "설정 오류" in sched.disabled_reason


def test_run_timeout_is_kept_shorter_than_the_interval():
    cfg = cs.build_config(make_settings(crawl_interval_minutes=5, crawl_run_timeout_minutes=9), ["a"])
    assert cfg.run_timeout == timedelta(minutes=4)


# ── 외부 실행(crawler.auto_run) ─────────────────────────────────
def test_auto_run_does_nothing_outside_the_window(tmp_path):
    from crawler.auto_run import run_tick

    repo = FakeRepo()
    code, tick = asyncio.run(run_tick(make_scheduler(tmp_path, repo, clock_at=kst(2026, 12, 9, 14, 0)), False))
    assert code == 0 and tick["status"] == "outside_window" and not repo.claims


def test_auto_run_uses_the_current_slot_and_force_runs_now(tmp_path):
    from crawler.auto_run import run_tick

    repo = FakeRepo()
    code, tick = asyncio.run(run_tick(make_scheduler(tmp_path, repo, clock_at=kst(2026, 12, 9, 0, 10, 4)), False))
    assert code == 0 and repo.claims[0][0] == "schedule:2026-12-09T00:10+09:00"
    asyncio.run(run_tick(make_scheduler(tmp_path, repo, clock_at=kst(2026, 12, 9, 14, 0)), True))
    assert repo.claims[1][:2] == ("manual:2026-12-09T14:00:00+09:00", "manual")  # 직접 실행은 초 단위


def test_auto_run_exit_code_is_one_when_the_crawl_fails(tmp_path):
    from crawler.auto_run import run_tick

    runner = FakeRunner(ProcessOutcome("exited", 1, 10, {"error": "x"}))
    code, tick = asyncio.run(run_tick(make_scheduler(tmp_path, runner=runner), False))
    assert code == 1 and tick["status"] == "failed"


def test_auto_run_refuses_without_mysql(monkeypatch):
    from app.core import config
    from crawler import auto_run

    monkeypatch.setattr(config, "get_settings", lambda: make_settings(use_mysql=False))
    assert auto_run.main([]) == 2


# ── 실제 자식 프로세스 ──────────────────────────────────────────
FAKE_MODULES = {
    "quick.py": """
        import json, sys
        json.dump({"candidates": 2, "by_source": {"a": {"status": "ok", "candidates": 2}}}, open(sys.argv[1], "w"))
    """,
    "polite.py": """
        import json, sys, time
        from crawler.signals import STOP_EXIT_CODE, CrawlStopped, install_stop_handlers
        install_stop_handlers()
        try:
            time.sleep(30)
        except CrawlStopped:
            json.dump({"stopped": True}, open(sys.argv[1], "w"))
            sys.exit(STOP_EXIT_CODE)
    """,
    "stubborn.py": """
        import signal, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(30)
    """,
}


@pytest.fixture()
def fake_pkg(tmp_path, monkeypatch):
    pkg = tmp_path / "fakecrawl"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    for name, body in FAKE_MODULES.items():
        (pkg / name).write_text(textwrap.dedent(body), encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(BACKEND_DIR), os.environ.get("PYTHONPATH", "")]))
    return tmp_path


def run_child(fake_pkg: Path, module: str, seconds: float, stop: threading.Event | None = None,
              grace: float = 10.0) -> ProcessOutcome:
    runner = CrawlProcessRunner(cwd=fake_pkg, grace_s=grace, poll_s=0.1)
    result = fake_pkg / f"{module}.json"
    return runner.run([f"fakecrawl.{module}", str(result)], time.monotonic() + seconds,
                      fake_pkg / f"{module}.log", result, stop or threading.Event())


def test_child_process_result_file_is_read(fake_pkg):
    out = run_child(fake_pkg, "quick", 20)
    assert out.status == "exited" and out.exit_code == 0 and out.result["candidates"] == 2


@POSIX_ONLY
def test_time_limit_sends_a_polite_stop_and_the_child_saves_its_work(fake_pkg):
    started = time.monotonic()
    out = run_child(fake_pkg, "polite", 1.0)
    assert out.status == "timeout" and out.exit_code == 143 and out.result == {"stopped": True}
    assert time.monotonic() - started < 8


@POSIX_ONLY
def test_server_shutdown_stops_the_child(fake_pkg):
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()
    out = run_child(fake_pkg, "polite", 30, stop)
    assert out.status == "stopped" and out.exit_code == 143


@POSIX_ONLY
def test_child_that_ignores_the_stop_signal_is_killed(fake_pkg):
    started = time.monotonic()
    out = run_child(fake_pkg, "stubborn", 1.0, grace=1.0)
    assert out.status == "timeout" and out.exit_code == -signal.SIGKILL and time.monotonic() - started < 8


@POSIX_ONLY
def test_child_runs_with_lower_cpu_priority(fake_pkg):
    pkg = fake_pkg / "fakecrawl"
    (pkg / "nice.py").write_text("import json, os, sys, time\ntime.sleep(0.5)\n"
                                 "json.dump({'nice': os.nice(0)}, open(sys.argv[1], 'w'))\n", encoding="utf-8")
    out = run_child(fake_pkg, "nice", 20)
    assert out.result["nice"] >= 10


# ── 수집기 쪽: 멈춤 신호·결과 파일·원문 대조 저장 ────────────────
@POSIX_ONLY
def test_sigterm_becomes_crawl_stopped_so_finally_blocks_run():
    from crawler.signals import CrawlStopped, install_stop_handlers

    before = signal.getsignal(signal.SIGTERM)
    try:
        assert "SIGTERM" in install_stop_handlers()
        cleaned = []
        with pytest.raises(CrawlStopped):
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(1)
            finally:
                cleaned.append(True)
        assert cleaned == [True]
    finally:
        signal.signal(signal.SIGTERM, before)


def test_crawl_keeps_finished_sources_when_stopped(monkeypatch):
    from crawler import run_crawl
    from crawler.signals import CrawlStopped

    pages = iter(["<html><body><div class='mw-parser-output'><p>천 리 길도 한 걸음부터 시작해 보는 거야.</p>"
                  "</div></body></html>"])

    class Fetcher:
        def __init__(self, policy) -> None:
            pass

        def fetch(self, url: str) -> str:
            try:
                return next(pages)
            except StopIteration:
                raise CrawlStopped("signal 15") from None

        def close(self) -> None:
            pass

    monkeypatch.setattr(run_crawl, "HttpxFetcher", Fetcher)
    config = {"user_agent": "t", "allowed_hosts": ["h"], "sources": [
        {"id": "s1", "url": "https://h/1", "author": "a", "work": "w", "language": "ko", "mode": "static",
         "selector": "div.mw-parser-output p"},
        {"id": "s2", "url": "https://h/2", "author": "a", "work": "w", "language": "ko", "mode": "static",
         "selector": "p"},
        {"id": "s3", "url": "https://h/3", "author": "a", "work": "w", "language": "ko", "mode": "static"}]}
    report = run_crawl._new_report()
    found = run_crawl.crawl(config, report=report)
    assert report["stopped"] and report["by_source"]["s1"]["status"] == "ok"
    assert report["by_source"]["s2"]["status"] == "stopped" and "s3" not in report["by_source"]
    assert len(found) == report["by_source"]["s1"]["candidates"]


def test_run_crawl_writes_a_result_file_for_the_scheduler(tmp_path, monkeypatch):
    from crawler.run_crawl import ROOT, main

    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "status.json"))
    result = tmp_path / "run" / "result.json"
    code = main(["--fixtures", str(ROOT / "tests" / "fixtures" / "crawler"), "--out", str(tmp_path / "out"),
                 "--trigger", "schedule", "--result-file", str(result), "--only", "wikisource_yun_dongju"])
    data = json.loads(result.read_text(encoding="utf-8"))
    assert code == 0 and data["trigger"] == "schedule" and data["by_source"]["wikisource_yun_dongju"]["status"] == "ok"


def test_verify_results_are_saved_once_per_quote_with_bound_parameters(monkeypatch):
    from app.db import mysql as mysql_mod
    from crawler.verify_sources import save_checks_to_mysql

    calls: dict[str, Any] = {}

    class Pool:
        def fetch_all(self, sql, params):
            calls["select"] = (sql, list(params))
            return [{"quote_id": "Q001"}, {"quote_id": "Q002"}]

        def execute_many(self, sql, rows):
            calls["insert"] = (sql, rows)
            return len(rows)

    monkeypatch.setattr(mysql_mod.MySQLPool, "instance", classmethod(lambda cls, settings=None: Pool()))
    out = save_checks_to_mysql([
        {"quote_id": "Q001", "status": "verified", "score": 97.5, "url": "https://ko.wikisource.org/x"},
        {"quote_id": "Q002", "status": "no_source", "score": None, "url": None},
        {"quote_id": "Q999", "status": "mismatch", "score": 10.0, "url": "https://x"}])
    assert out == {"saved": 2, "skipped": 1}
    assert calls["select"][1] == ["Q001", "Q002", "Q999"] and "%s" in calls["select"][0]
    sql, rows = calls["insert"]
    assert "ON DUPLICATE KEY UPDATE" in sql and [r[0] for r in rows] == ["Q001", "Q002"] and rows[1][3] is None


# ── 「연동 상태」 웹크롤러 줄 ──────────────────────────────────
def _checker_container(snapshot: dict | None, overview: dict | None, *, enabled: bool = True,
                       candidate_stats: dict | None = None):
    from tests.test_integrations import _clean, _fake_container

    container = _fake_container(_clean(), store_backend="mysql", candidate_stats=candidate_stats)

    async def _ov():
        return overview

    container.crawler = SimpleNamespace(enabled=enabled, snapshot=lambda: snapshot, overview=_ov)
    return container


SNAP_ON = {"enabled": True, "reason": None, "window": "00:00~06:00 (Asia/Seoul) · 10분마다", "in_window": False,
           "next_slot": "2026-12-09T00:00:00+09:00", "sources": 7, "per_run": 2, "fixtures": False,
           "loop_alive": True, "running": None, "last_tick": None, "error": None, "host": "pc:1"}
LAST_CRAWL = {"status": "done", "finished_at_utc": "2026-12-08T15:10:04+00:00",
              "message": "소스 2/2곳 · 후보 19건 · 새로 저장 16건"}
OVERVIEW = {"last_crawl": LAST_CRAWL, "last_verify": {"status": "done", "finished_at_utc": "2026-12-08T15:40:02+00:00",
                                                      "message": "원문 대조 verified 60, mismatch 2 · DB 저장 62건"},
            "running": None, "sources": {"tracked": 7, "ok": 6, "failing": 1}, "checks": {"verified": 60}}


@pytest.fixture()
def _status_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "crawler_status.json"))


def _rows(verdict) -> dict[str, Any]:
    return {c.label: c for c in verdict.checks}


@pytest.mark.usefixtures("_status_file")
def test_tab_shows_schedule_and_recent_automatic_runs():
    from app.services.integration_check import IntegrationChecker

    verdict = asyncio.run(IntegrationChecker(_checker_container(SNAP_ON, OVERVIEW)).check_crawler())
    rows = _rows(verdict)
    assert rows["자동 수집 스케줄러"].status == "ok" and "00:00~06:00" in rows["자동 수집 스케줄러"].summary
    assert "다음 확인" in rows["자동 수집 스케줄러"].summary
    assert rows["최근 자동 수집"].status == "ok" and "새로 저장 16건" in rows["최근 자동 수집"].summary
    assert "실패 중 1곳" in rows["최근 자동 수집"].summary and rows["최근 자동 원문 대조"].status == "ok"
    assert verdict.status != "off" and "자동 수집이 켜져" in verdict.summary  # 수동 실행 기록이 없어도 'off' 아님


@pytest.mark.usefixtures("_status_file")
def test_tab_reports_a_dead_scheduler_loop_as_an_error():
    from app.services.integration_check import IntegrationChecker

    verdict = asyncio.run(IntegrationChecker(_checker_container({**SNAP_ON, "loop_alive": False}, OVERVIEW))
                          .check_crawler())
    assert _rows(verdict)["자동 수집 스케줄러"].status == "error" and verdict.status == "error"


@pytest.mark.usefixtures("_status_file")
def test_tab_explains_why_the_scheduler_is_off():
    from app.services.integration_check import IntegrationChecker

    snap = {**SNAP_ON, "enabled": False, "reason": "CRAWL_SCHEDULE=false 로 꺼 두었어요.", "loop_alive": False}
    verdict = asyncio.run(IntegrationChecker(_checker_container(snap, {}, enabled=False)).check_crawler())
    row = _rows(verdict)["자동 수집 스케줄러(이 서버)"]
    assert row.status == "off" and "CRAWL_SCHEDULE=false" in row.summary


@pytest.mark.usefixtures("_status_file")
def test_web_image_without_crawler_shows_cloud_run_job_results(monkeypatch):
    from app.services import infra_probe
    from app.services.integration_check import IntegrationChecker

    monkeypatch.setattr(infra_probe, "crawler_environment", lambda: {"crawler_package": False})
    snap = {**SNAP_ON, "enabled": False, "reason": "이 서버(이미지)에는 수집기가 없어요.", "loop_alive": False}
    container = _checker_container(snap, OVERVIEW, enabled=False,
                                   candidate_stats={"count": 120, "last_at": "2026-12-08T15:10:04+00:00"})
    verdict = asyncio.run(IntegrationChecker(container).check_crawler())
    rows = _rows(verdict)
    assert verdict.status == "ok" and "별도 작업" in verdict.summary
    assert rows["최근 자동 수집"].status == "ok" and rows["MySQL quote_candidates"].summary.startswith("120건")
    no_records = _checker_container(snap, {"last_crawl": None, "last_verify": None, "running": None}, enabled=False)
    assert asyncio.run(IntegrationChecker(no_records).check_crawler()).status == "off"


# ── 2026-12-18: '쉼'도 기록(마지막 자동 확인) · 시간대 시작 시각 ─────────────────
def test_latest_start_is_tonight_or_last_night():
    win = night()
    assert win.latest_start(kst(2026, 12, 18, 10, 11)) == kst(2026, 12, 18, 0, 0)   # 오전: 오늘 00:00 에 시작한 시간대
    assert win.latest_start(kst(2026, 12, 18, 0, 0)) == kst(2026, 12, 18, 0, 0)
    assert win.latest_start(kst(2026, 12, 17, 23, 59)) == kst(2026, 12, 17, 0, 0)
    across = night(start="22:00", end="06:00")
    assert across.latest_start(kst(2026, 12, 18, 3, 0)) == kst(2026, 12, 17, 22, 0)  # 자정을 넘는 시간대


def test_idle_tick_is_remembered_with_its_reason(tmp_path, monkeypatch):
    """운영 12-18: 00:20 이후 '쉼'이 어디에도 남지 않아 멈춘 것처럼 보였음 → auto_run 구역에 언제·무엇을·왜."""
    from crawler.auto_run import remember_tick, run_tick
    from crawler.status import read_status

    status = tmp_path / "crawler_status.json"
    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(status))
    monkeypatch.setenv("CLOUD_RUN_EXECUTION", "aidul-crawler-abc12")
    fresh = {s: SourceState(s, "ok", 0, kst(2026, 12, 18, 0, 0), kst(2026, 12, 18, 0, 0), None) for s in "abc"}
    repo = FakeRepo(states=fresh)
    repo.last_finished_at = lambda task: kst(2026, 12, 18, 0, 20)  # 원문 대조는 이미 함 → 쉼
    sched = make_scheduler(tmp_path, repo, clock_at=kst(2026, 12, 18, 3, 50, 5), recrawl_completed=False)
    code, tick = asyncio.run(run_tick(sched, False))
    remember_tick(tick, code, sched.snapshot()["window"])
    saved = read_status(status)["auto_run"]
    assert code == 0 and saved["status"] == "idle" and saved["task"] == "idle" and saved["exit_code"] == 0
    assert "할 일 없음" in saved["reason"] and saved["execution"] == "aidul-crawler-abc12"
    assert saved["window"].startswith("00:00~06:00") and saved["at"] and not repo.claims  # DB 에는 여전히 안 남김


def test_remember_tick_keeps_only_known_short_fields(tmp_path, monkeypatch):
    from crawler.auto_run import remember_tick
    from crawler.status import read_status

    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "s.json"))
    remember_tick({"status": "failed", "task": "crawl", "message": "x" * 900, "token": "sk-secret",
                   "sources": ["a"]}, 1)
    saved = read_status(tmp_path / "s.json")["auto_run"]
    assert len(saved["message"]) == 300 and "token" not in saved and saved["exit_code"] == 1


def test_auto_run_failure_before_the_tick_is_remembered(tmp_path, monkeypatch):
    """DB 연결 실패처럼 칸을 차지하기 전에 끝나도 '실패 — 이유'가 남아 「연동 상태」에 보임(예전엔 아무 기록 없음)."""
    from app.core import config
    from app.db import mysql
    from crawler import auto_run
    from crawler.status import read_status

    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "s.json"))
    monkeypatch.setattr(config, "get_settings", lambda: make_settings(use_mysql=True, mysql_password="pw"))

    def refuse(_settings):
        raise ConnectionRefusedError("Can't connect to MySQL server on /cloudsql/p:r:i")

    monkeypatch.setattr(mysql.MySQLPool, "instance", staticmethod(refuse))
    assert auto_run.main([]) == 1
    saved = read_status(tmp_path / "s.json")["auto_run"]
    assert saved["status"] == "error" and "ConnectionRefusedError" in saved["message"]
    assert "/cloudsql/" not in saved["message"]  # 경로는 가림(short_error)


# ── 2026-12-18 오후: 자식 프로세스가 결과 없이 죽으면 run.log 의 마지막 예외를 화면에(운영 12:12 '종료 코드 1') ─────────

def test_crash_reason_finds_the_last_exception_and_hides_keys_and_paths(tmp_path: Path) -> None:
    """운영 run.log 모양: Traceback 끝줄을 짧게 + 키·로컬 경로·토큰은 가림(시큐어코딩 '오류 메시지 정보노출')."""
    log = tmp_path / "run.log"
    log.write_text(
        "2026-12-18 03:12:40 INFO crawler.discover 시작\n"
        "Traceback (most recent call last):\n"
        '  File "/app/crawler/discovery/official.py", line 20, in <module>\n'
        "httpx.HTTPStatusError: GET https://apis.data.go.kr/x?serviceKey=AbC%2B123&pageNo=1 at /app/crawler/x.py token=sk-abcdefghijk\n",
        encoding="utf-8")
    reason = cs.crash_reason(log)
    assert reason.startswith("httpx.HTTPStatusError: GET https://apis.data.go.kr/x?serviceKey=***&pageNo=1")
    assert "AbC%2B123" not in reason and "sk-abcdefghijk" not in reason and "/app/crawler/" not in reason
    assert cs.crash_reason(tmp_path / "none.log") == ""
    (tmp_path / "quiet.log").write_text("그냥 끝남\n", encoding="utf-8")
    assert cs.crash_reason(tmp_path / "quiet.log") == ""


def test_child_that_dies_on_import_reports_the_missing_module(tmp_path: Path) -> None:
    """진짜 자식 프로세스: 가져오기 단계에서 ModuleNotFoundError → 실행 기록 메시지에 이유 + 고치는 방법(이미지 다시)."""
    (tmp_path / "boom.py").write_text("import not_a_real_module_aidul_xyz  # 수집 이미지에 빠진 라이브러리 흉내\n",
                                      encoding="utf-8")
    runner = CrawlProcessRunner(cwd=tmp_path, grace_s=2.0, poll_s=0.05)
    outcome = runner.run(["boom"], time.monotonic() + 30, tmp_path / "run.log", tmp_path / "result.json",
                         threading.Event())
    assert outcome.status == "exited" and outcome.exit_code == 1 and outcome.result is None
    assert outcome.message == "ModuleNotFoundError: No module named 'not_a_real_module_aidul_xyz'"
    status, _, _, stats, message = summarize(CrawlPlan("discover"), outcome)
    assert status == "failed" and stats["exit_code"] == 1
    assert message.startswith("수집기 종료 코드 1: ModuleNotFoundError: No module named 'not_a_real_module_aidul_xyz' — ")
    assert "deploy.sh crawler" in message and "run.log 를 확인하세요" not in message


def test_summarize_prefers_the_childs_own_error_and_keeps_the_old_fallback() -> None:
    """수집기가 결과 파일에 남긴 오류가 먼저, 아무 단서도 없으면 예전처럼 'run.log 를 확인하세요'."""
    own = ProcessOutcome("exited", 1, 10, {"error": "OperationalError: (2003, 'Can't connect')"}, "무시됨")
    message = summarize(CrawlPlan("discover"), own)[4]
    assert "OperationalError" in message and "DB 접속 문제" in message and "무시됨" not in message
    bare = ProcessOutcome("exited", 1, 10, None, "")
    assert summarize(CrawlPlan("discover"), bare)[4] == "수집기 종료 코드 1: run.log 를 확인하세요"
