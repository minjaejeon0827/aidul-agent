"""자동 발견 1~5단계 + 「웹크롤러」 탭 — 실제 MySQL 통합 테스트(선택 실행).

실행 조건: ``AIDUL_TEST_MYSQL=1``(또는 ``AIDUL_TEST_MYSQL=1``)과 ``MYSQL_PASSWORD``.
DB 는 ``MYSQL_TEST_DATABASE``(기본 aidul_test). 자동 발견 표(crawl_works·crawl_work_pages·crawl_api_calls)와
quote_candidates 는 테스트가 비웁니다. 외부 API 대신 가짜 전송기(tests/fixtures/crawler/discovery)를 씁니다.

    $env:AIDUL_TEST_MYSQL="1"; $env:MYSQL_PASSWORD="<비밀번호>"; $env:MYSQL_TEST_DATABASE="aidul_test"
    python -m pytest tests/test_crawler_discovery_mysql.py -q
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from tests.conftest import make_settings

FLAG = os.environ.get("AIDUL_TEST_MYSQL") == "1" or os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDUL_TEST_MYSQL=1(또는 AIDUL_TEST_MYSQL=1)과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aidul_test")
FIXTURES = Path(__file__).parent / "fixtures" / "crawler"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    """테스트 DB 풀(자동 발견 표 비움)·설정·출력 폴더."""
    from app.db.mysql import MySQLPool

    out = tmp_path_factory.mktemp("crawler_data")
    settings = make_settings(use_mysql=True, mysql_database=TEST_DB, mysql_password=os.environ["MYSQL_PASSWORD"],
                             crawl_discovery_dir=out, crawl_discovery_api_interval_s=0)
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    for table in ("crawl_api_calls", "crawl_work_pages", "crawl_works", "quote_candidates"):
        pool.execute(f"DELETE FROM {table}")  # nosec B608 - 고정 표 이름(테스트 DB)
    yield SimpleNamespace(settings=settings, pool=pool, out=out, state={})
    MySQLPool.reset()


def test_steps_1_to_3_fill_the_queue_and_skip_rejected_works(env):
    from crawler.discover import run_discovery

    result = run_discovery(env.settings, env.pool, fixtures=FIXTURES, per_region=4)
    assert result["suggesters"] == ["seed"] and result["suggested"] == 8
    assert (result["queued_works"], result["queued_pages"]) == (5, 6)
    assert result["rejected"] == {"not_found": 1, "rights_unverified": 1, "no_text": 1}
    queue = yaml.safe_load((env.out / "sources.yaml").read_text(encoding="utf-8"))
    assert len(queue["sources"]) == 6 and set(queue["allowed_hosts"]) == {"ko.wikisource.org", "en.wikisource.org"}
    assert set(queue["sources"][0]) == {"id", "name", "url", "language", "author", "work", "rights", "mode", "selector"}
    calls = {(r["api"], r["status"], r["reason"], r["response_format"]) for r in env.pool.fetch_all(
        "SELECT api, status, reason, response_format FROM crawl_api_calls")}
    assert ("openai", "skipped", "llm_unavailable", None) in calls
    assert ("mediawiki", "success", None, "xml") in calls  # XML 로 받아 JSON 으로 변환
    assert ("gutendex", "failure", "timeout", None) in calls
    env.state["queue"] = [s["id"] for s in queue["sources"]]


def test_a_second_run_never_suggests_known_works_again(env):
    from crawler.discover import run_discovery

    before = {r["work_key"] for r in env.pool.fetch_all("SELECT work_key FROM crawl_works")}
    result = run_discovery(env.settings, env.pool, fixtures=FIXTURES, per_region=2)
    titles = {w["title"] for w in result["works"]}
    assert not titles & {"운수 좋은 날", "봄봄", "동백꽃", "메밀꽃 필 무렵", "The Secret Garden"}
    after = {r["work_key"] for r in env.pool.fetch_all("SELECT work_key FROM crawl_works")}
    assert before < after


def test_steps_4_and_5_crawl_save_complete_and_empty_the_queue(env, monkeypatch):
    from crawler import run_crawl
    from crawler.discovery.registry import DiscoveryRepository, load_curated

    run_dir = env.out / "run"
    queue_ids = env.state["queue"]
    code = run_crawl.main(["--config", str(env.out / "sources.yaml"), "--fixtures", str(FIXTURES), "--mysql",
                           "--out", str(run_dir / "candidates"), "--result-file", str(run_dir / "result.json"),
                           "--texts-dir", str(run_dir / "texts"), "--only", *queue_ids])
    assert code == 0
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    repo = DiscoveryRepository(env.pool)
    curated = load_curated(ROOT / "crawler" / "sources.yaml")
    counts = repo.complete(queue_ids, result["by_source"], run_dir / "texts", curated, None,
                           datetime.now(timezone.utc), 3, 50_000, "exited")
    assert counts == {"collected": 5, "failed": 1, "retry": 0}
    exported = repo.export(env.out, curated)
    queue = yaml.safe_load((env.out / "sources.yaml").read_text(encoding="utf-8"))
    done = yaml.safe_load((env.out / "completed_sources.yaml").read_text(encoding="utf-8"))
    assert exported["completed"] == 5 and len(done["sources"]) == 5
    assert all(s["id"] not in {d["id"] for d in done["sources"]} for s in queue["sources"])
    spring = env.pool.fetch_one("SELECT status, reason FROM crawl_works WHERE title='봄봄'")
    assert spring == {"status": "failed", "reason": "no_text"}  # 목차뿐인 문서
    saved = env.pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates")
    assert saved["n"] >= 10


def test_dashboard_reads_the_same_tables(env):
    from app.services.crawl_scheduler import resolve_timezone
    from app.services.crawler_dashboard import CrawlerDashboard

    board = CrawlerDashboard(env.pool, resolve_timezone("Asia/Seoul"))
    summary = board.summary(board.today())
    day = summary["periods"][0]
    assert day["search"]["xml_converted"] >= 1 and day["collect"]["success"] == 5 and day["collect"]["failure"] == 1
    assert {r["reason"] for r in day["search"]["reasons"]} >= {"timeout", "not_found"}
    assert summary["trend"]["collect_success"][-1] == 5 and summary["board"]["collected"] == 5
    page = board.posts(1, 15, None, None, None)
    assert page["total"] == 5 and page["items"][0]["collected_at"].endswith("+09:00")
    korean = board.posts(1, 15, "운수", "ko", "discovered")
    detail = board.post(korean["items"][0]["id"])
    assert detail["body"].startswith("새침하게 흐린 품이") and detail["author_death_year"] == 1943
    assert detail["sentences"] and detail["links"][0]["url"] == "https://www.wikidata.org/wiki/Q9000001"
