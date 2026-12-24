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
    for table in ("crawl_api_calls", "crawl_work_pages", "crawl_works", "quote_candidates", "crawl_domains"):
        pool.execute(f"DELETE FROM {table}")  # nosec B608 - 고정 표 이름(테스트 DB)
    yield SimpleNamespace(settings=settings, pool=pool, out=out, state={})
    MySQLPool.reset()


def test_steps_1_to_3_fill_the_queue_and_skip_rejected_works(env):
    from crawler.discover import run_discovery

    # 문학 갈래만(공식 연설·웹 검색 갈래는 아래 test_official_and_web_lanes… 에서)
    result = run_discovery(env.settings, env.pool, fixtures=FIXTURES, per_region=4, lanes="literature")
    assert result["suggesters"] == ["seed"] and result["suggested"] == 8
    # 메밀꽃: Wikidata 시간 초과 → 30일 잠금 대신 공유(만료)저작물 목록(Open API 8)으로 확인돼 대기열에 들어감
    assert (result["queued_works"], result["queued_pages"]) == (6, 7)
    assert result["rejected"] == {"not_found": 1, "no_text": 1}
    queue = yaml.safe_load((env.out / "sources.yaml").read_text(encoding="utf-8"))
    assert len(queue["sources"]) == 7 and set(queue["allowed_hosts"]) == {"ko.wikisource.org", "en.wikisource.org"}
    assert set(queue["sources"][0]) == {"id", "name", "url", "language", "author", "work", "rights", "mode", "selector"}
    calls = {(r["api"], r["status"], r["reason"], r["response_format"]) for r in env.pool.fetch_all(
        "SELECT api, status, reason, response_format FROM crawl_api_calls")}
    assert ("openai", "skipped", "llm_unavailable", None) in calls
    assert ("mediawiki", "success", None, "xml") in calls  # XML 로 받아 JSON 으로 변환
    assert any(c[0] == "gutendex" for c in calls)  # Wikidata 가 모르는 작가만(E2E 3차 N-05)
    assert ("copyright_expired", "success", None, "xml") in calls  # 공유저작물 XML → JSON
    env.state["queue"] = [s["id"] for s in queue["sources"]]


def test_a_second_run_never_suggests_known_works_again(env):
    from crawler.discover import run_discovery

    before = {r["work_key"] for r in env.pool.fetch_all("SELECT work_key FROM crawl_works")}
    result = run_discovery(env.settings, env.pool, fixtures=FIXTURES, per_region=2, lanes="literature")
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
    assert counts == {"collected": 6, "failed": 1, "retry": 0}
    exported = repo.export(env.out, curated)
    queue = yaml.safe_load((env.out / "sources.yaml").read_text(encoding="utf-8"))
    done = yaml.safe_load((env.out / "completed_sources.yaml").read_text(encoding="utf-8"))
    assert exported["completed"] == 6 and len(done["sources"]) == 6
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
    assert day["search"]["xml_converted"] >= 1 and day["collect"]["success"] == 6 and day["collect"]["failure"] == 1
    assert {r["reason"] for r in day["search"]["reasons"]} >= {"timeout", "not_found"}
    assert summary["trend"]["collect_success"][-1] == 6 and summary["board"]["collected"] == 6
    assert len(day["search"]["by_api"]) == 14  # 검색 API 14종(14~18 Open API·2026-12-20 OpenAI 후보 문장 선별 포함, 0건도 줄로)
    assert [g["group"] for g in day["search"]["groups"]] == ["llm", "wiki", "catalog", "public"]
    page = board.posts(1, 15, None, None, None)
    assert page["total"] == 6 and page["items"][0]["collected_at"].endswith("+09:00")
    korean = board.posts(1, 15, "운수", "ko", "discovered")
    detail = board.post(korean["items"][0]["id"])
    assert detail["body"].startswith("새침하게 흐린 품이") and detail["author_death_year"] == 1943
    assert detail["sentences"] and detail["links"][0]["url"] == "https://www.wikidata.org/wiki/Q9000001"


def test_official_and_web_lanes_queue_speeches_and_hold_new_domains(env):
    """공식 연설 Open API(15~18) + OpenAI 웹 검색(가짜) 갈래 → 승인 도메인만 대기열, 새 도메인은 승인 대기."""
    from crawler.discover import run_discovery
    from crawler.discovery.domains import DomainRepository

    result = run_discovery(env.settings, env.pool, fixtures=FIXTURES, lanes="official,web")
    queue = yaml.safe_load((env.out / "sources.yaml").read_text(encoding="utf-8"))["sources"]
    official = [s for s in queue if s["mode"] in {"pdf", "openapi"}]
    assert {s["mode"] for s in official} == {"pdf", "openapi"}
    assert all(s["rights"].startswith("[공개 정치 연설]") for s in official)
    assert all(set(s) == {"id", "name", "url", "language", "author", "work", "rights", "mode", "selector"} for s in queue)
    assert result["held"] == 1 and result["rejected"].get("domain_blocked") == 1
    assert result["rejected"].get("url_unverified") == 1  # 검색 인용에 없는 URL 은 버림
    domains = DomainRepository(env.pool)
    pending = domains.listing("pending")
    assert [d["domain"] for d in pending] == ["www.haneul-books.kr"]
    calls = {(r["api"], r["status"]) for r in env.pool.fetch_all("SELECT api, status FROM crawl_api_calls")}
    assert {("assembly_guest", "success"), ("mofa_speech", "success"), ("page_check", "success")} <= calls

    # 담당자가 승인하면 다음 실행에서 다시 확인해 '확인 필요·최소 수집'으로 대기열에 넣음(자동으로 서비스되지 않음)
    domains.decide("www.haneul-books.kr", "approved", "출판사 공식 소개 페이지 — 저작권 문구 확인", "publisher_intro",
                   "pytest", datetime.now(timezone.utc))
    again = run_discovery(env.settings, env.pool, fixtures=FIXTURES, lanes="official,web")
    assert again["held"] == 0
    queue = yaml.safe_load((env.out / "sources.yaml").read_text(encoding="utf-8"))["sources"]
    publisher = [s for s in queue if "haneul-books" in s["url"]]
    assert len(publisher) == 1 and publisher[0]["rights"].startswith("[확인 필요·최소 수집]")
    meta = env.pool.fetch_one(
        "SELECT m.source_type, m.usage_status, m.collect_mode FROM crawl_page_meta m "
        "JOIN crawl_work_pages p ON p.page_id = m.page_id WHERE p.source_id=%s", (publisher[0]["id"],))
    assert meta == {"source_type": "publisher_intro", "usage_status": "needs_review", "collect_mode": "minimal"}
