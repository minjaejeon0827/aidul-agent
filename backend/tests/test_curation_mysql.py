"""수집 데이터 활용(2026-12-20) — 실제 MySQL 통합 시험(선택 실행).

후보 문장 선별 → quotes(Q10001~) 등록 → '오늘의 문장' 추천 후보 묶음 → 사람 승인·제외 → 데이터 활용·결과 없음 기록 →
두 게시판의 '데이터 활용' 칸 → 스케줄러의 선별 대기 수·하룻밤 작품 찾기 횟수.

실행 조건: ``AIDUL_TEST_MYSQL=1``과 ``MYSQL_PASSWORD``. DB 는 ``MYSQL_TEST_DATABASE``(기본 aidul_test).
수집 표(quote_candidates·crawl_work_pages·candidate_reviews·data_usage·recommendation_gaps)와 수집 문장(Q1xxxx)은 시험이 비웁니다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tests.conftest import make_settings

FLAG = os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDUL_TEST_MYSQL=1 과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aidul_test")
NOW = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
GOOD = ["친구야, 천천히 걸어도 괜찮아. 내일은 또 봄이 온다.", "너는 너대로 충분히 고운 마음을 가진 사람이다.",
        "작은 별 하나도 제 빛으로 밤하늘을 밝힌다."]


def _clean(pool) -> None:
    for sql in ("DELETE FROM data_usage", "DELETE FROM recommendation_gaps", "DELETE FROM candidate_reviews",
                "DELETE FROM recommendations WHERE quote_id REGEXP '^Q1[0-9]{4}$'",
                "DELETE FROM quotes WHERE quote_id REGEXP '^Q1[0-9]{4}$'", "DELETE FROM quote_candidates",
                "DELETE FROM crawl_work_pages", "DELETE FROM crawl_works WHERE origin = 'seed' AND title = '시험 작품'",
                "DELETE FROM crawl_runs WHERE task IN ('discover','curate')",
                "DELETE FROM openapi_items WHERE dataset = 'mofa_speech'"):
        pool.execute(sql)


def _page(pool, n: int, usage: str = "public_domain", language: str = "ko") -> tuple[int, str]:
    url = f"https://ko.wikisource.org/wiki/pytest_{n}"
    key = hashlib.sha1(f"w{n}".encode()).hexdigest()
    pool.execute(
        "INSERT IGNORE INTO crawl_works (work_key, title, author, region, language, author_death_year, origin, status, "
        "first_seen_at_utc, updated_at_utc) VALUES (%s,'시험 작품','시험 작가','kr',%s,1940,'seed','collected',%s,%s)",
        (key, language, NOW, NOW))
    pool.execute(
        "INSERT INTO crawl_work_pages (source_id, work_key, origin, api, name, url, url_hash, language, author, work, "
        "rights, selector, status, queued_at_utc, collected_at_utc, updated_at_utc) VALUES "
        "(%s,%s,'discovered','mediawiki',%s,%s,%s,%s,'시험 작가','시험 작품','저작자 1940년 사망','div','collected',%s,%s,%s)",
        (f"auto_ko_pytest{n}", key, f"위키문헌 — 시험 {n}", url,
         hashlib.sha1(url.encode()).hexdigest(), language, NOW, NOW, NOW))
    page_id = int(pool.fetch_one("SELECT page_id FROM crawl_work_pages WHERE url=%s", (url,))["page_id"])
    pool.execute("INSERT INTO crawl_page_meta (page_id, source_type, usage_status) VALUES (%s,'literature',%s)",
                 (page_id, usage))
    return page_id, url


def _candidates(pool, url: str, name: str, texts: list[str]) -> None:
    pool.execute_many(
        "INSERT INTO quote_candidates (raw_text, normalized_hash, author, work_title, source_name, source_url, status) "
        "VALUES (%s,%s,'시험 작가','시험 작품',%s,%s,'collected')",
        [(t, hashlib.sha256((t + url).encode()).hexdigest(), name, url) for t in texts])


@pytest.fixture(scope="module")
def env():
    from app.db.mysql import MySQLPool

    settings = make_settings(use_mysql=True, mysql_database=TEST_DB, mysql_password=os.environ["MYSQL_PASSWORD"],
                             curation_judge="heuristic", curation_min_score=0.6, curation_require_llm=False)
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    _clean(pool)
    page_id, url = _page(pool, 1)
    _candidates(pool, url, "위키문헌 — 시험 1", [*GOOD, "짧다.", "Hope is the thing with feathers."])
    licensed_id, licensed_url = _page(pool, 2, usage="licensed")
    _candidates(pool, licensed_url, "위키문헌 — 시험 2", ["모두가 서로를 믿을 때 우리는 멀리 갈 수 있다."])
    yield SimpleNamespace(settings=settings, pool=pool, page_id=page_id, url=url, licensed_id=licensed_id)
    _clean(pool)
    MySQLPool.reset()


def test_curation_promotes_good_sentences_into_quotes(env):
    from crawler.curation.pipeline import run_curation

    out = run_curation(env.settings, env.pool, limit=50, offline=True, run_id=None)
    assert out["screened"] == 6 and out["rule_rejected"] == 2 and out["needs_human"] >= 1
    assert out["promoted"] >= 1 and out["engine"] == "heuristic"
    rows = env.pool.fetch_all("SELECT q.quote_id, q.text, q.review_status, q.servable, q.source_detail, q.source_url "
                              "FROM quotes q JOIN candidate_reviews r ON r.quote_id=q.quote_id ORDER BY q.quote_id")
    assert rows[0]["quote_id"] == "Q10001" and rows[0]["text"] in GOOD  # 원문 그대로
    assert rows[0]["review_status"] == "ai_screened" and rows[0]["servable"] == 1
    assert "사람 검토 전" in rows[0]["source_detail"] and rows[0]["source_url"].startswith("https://")
    tags = env.pool.fetch_all("SELECT topic_code FROM quote_topic_tags WHERE quote_id='Q10001'")
    assert tags
    stages = {r["stage"] for r in env.pool.fetch_all("SELECT stage FROM candidate_reviews")}
    assert {"promoted", "rule_rejected", "needs_human"} <= stages
    used = env.pool.fetch_all("SELECT target_kind, target_id, usage_type FROM data_usage")
    assert {"target_kind": "crawl_page", "target_id": env.page_id, "usage_type": "quote_pool"} in used
    again = run_curation(env.settings, env.pool, limit=50, offline=True)
    assert again["screened"] == 0  # 한 번 본 문장은 다시 보지 않음


def test_production_never_promotes_with_rules_only(env):
    from crawler.curation.pipeline import run_curation

    _candidates(env.pool, env.url, "위키문헌 — 시험 1", ["하늘의 구름도 제 길을 천천히 간다."])
    prod = env.settings.model_copy(update={"curation_require_llm": True, "curation_judge": "auto",
                                           "openai_api_key": type(env.settings.openai_api_key)("")})
    before = env.pool.fetch_one("SELECT COUNT(*) AS n FROM candidate_reviews WHERE stage='promoted'")["n"]
    out = run_curation(prod, env.pool, limit=10, offline=False)
    assert "운영에서는 AI 판정" in out.get("skipped", "") and out["promoted"] == 0
    assert env.pool.fetch_one("SELECT COUNT(*) AS n FROM candidate_reviews WHERE stage='promoted'")["n"] == before
    pending = env.pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates c LEFT JOIN candidate_reviews r "
                                 "ON r.candidate_id=c.candidate_id WHERE r.candidate_id IS NULL")["n"]
    assert pending == 1  # LLM 이 돌아오면 다음 칸에 이어서


def test_quote_service_serves_the_pool_from_mysql(env, tmp_path):
    from app.db.store import MySQLStore
    from app.graphs.common import EventBus
    from app.guards.factory import GuardFactory
    from app.llm.offline_provider import OfflineProvider
    from app.rag.embeddings import create_embedding_strategy
    from app.services.quote_service import QuoteService

    def serve(mode: str) -> QuoteService:
        settings = env.settings.model_copy(update={"index_dir": tmp_path / "index", "quote_pool": mode})
        return QuoteService(settings, store, OfflineProvider(), create_embedding_strategy(settings), GuardFactory(settings),
                            EventBus())

    store = MySQLStore(env.pool)
    assert "Q10001" not in serve(env.settings.quote_pool).quotes  # 기본(reviewed): 사람이 승인하기 전에는 나가지 않음(E2E 3차 N-03)
    qs = serve("screened")
    assert "Q10001" in qs.quotes and qs.pool_info["size"] >= 1
    assert store.pool_version("off") == "off" and store.pool_quotes("reviewed") == []  # 사람 승인 전
    store.record_answer_usage(env.page_id, env.url)
    used = env.pool.fetch_one("SELECT use_count FROM data_usage WHERE target_kind='crawl_page' AND target_id=%s "
                              "AND usage_type='quote_answer'", (env.page_id,))
    assert used["use_count"] == 1
    assert store.record_gap("no_candidate", ["SELF", "FRIEND"], ["LONELY"], ["BULLYING"], 0)
    from app.db.quote_pool import gap_focus

    assert set(gap_focus(env.pool)) == {"SELF", "FRIEND"}
    gap = env.pool.fetch_one("SELECT * FROM recommendation_gaps ORDER BY gap_id DESC LIMIT 1")
    assert set(json.loads(gap["topics"])) == {"SELF", "FRIEND"} and "summary" not in gap  # 학생 글 없음


def test_people_approve_and_reject_and_the_pool_follows(env):
    from app.db.store import MySQLStore
    from crawler.curation.store import CurationRepository

    repo = CurationRepository(env.pool)
    store = MySQLStore(env.pool)
    before = store.pool_version("screened")
    assert repo.approve("Q10001", "pytest")
    row = env.pool.fetch_one("SELECT review_status, source_detail FROM quotes WHERE quote_id='Q10001'")
    assert row["review_status"] == "human_reviewed" and "사람 검토 완료" in row["source_detail"]
    assert [r["quote_id"] for r in store.pool_quotes("reviewed")] == ["Q10001"]
    ids = [r["quote_id"] for r in store.pool_quotes("screened")]
    if len(ids) > 1:
        assert repo.reject(ids[-1], "pytest", "맥락 없으면 오해")
        assert ids[-1] not in [r["quote_id"] for r in store.pool_quotes("screened")]
    assert store.pool_version("screened") != before
    assert store.pool_quotes("screened", ["Q10001"])[0]["quote_id"] == "Q10001"  # 지난 기록 조회


def test_crawler_board_and_public_board_show_the_same_data_use_names(env):
    from app.public_data.dashboard import PublicDataDashboard
    from app.public_data.repository import PublicDataRepository
    from app.services.crawler_dashboard import CrawlerDashboard

    kst = timezone(timedelta(hours=9))
    board = CrawlerDashboard(env.pool, kst)
    page = board.posts(1, 15, None, None, None)
    mine = next(p for p in page["items"] if p["id"] == env.page_id)
    assert mine["usage_labels"] == ["오늘의 문장 - AI 답변", "오늘의 문장 - 추천 후보"]
    other = next(p for p in page["items"] if p["id"] == env.licensed_id)
    assert other["usage_type"] == [] and other["title"]
    only = board.posts(1, 15, None, None, None, usage_type="quote_answer")
    assert [p["id"] for p in only["items"]] == [env.page_id]
    detail = board.post(env.page_id)
    assert "Q10001" in detail["curation"]["quotes"] and detail["usage_type"]
    summary = board.curation_counts()
    assert summary["pool"] == 1 and summary["answered_pages"] == 1  # 실제로 추천에 쓰는 것 = 승인한 1건
    assert CrawlerDashboard(env.pool, kst, "screened").curation_counts()["pool"] >= 1
    assert CrawlerDashboard(env.pool, kst, "off").curation_counts()["pool"] == 0

    env.pool.execute(
        "INSERT INTO openapi_items (source, dataset, item_key, content_hash, title, url, url_hash, payload, first_caller, "
        "first_seen_at_utc, last_seen_at_utc) VALUES ('mofa_speech','mofa_speech','k1',%s,'연설',%s,%s,'{}','crawler',%s,%s)",
        ("0" * 40, env.url, hashlib.sha1(env.url.encode()).hexdigest(), NOW, NOW))
    item_id = int(env.pool.fetch_one("SELECT item_id FROM openapi_items WHERE item_key='k1'")["item_id"])
    pub = PublicDataDashboard(env.pool, kst)
    first = next(i for i in pub.items(1, 50, None, None, None)["items"] if i["id"] == item_id)
    assert first["usage_labels"] == ["웹크롤러 - 출처 찾기"] and first["collected_at"] and first["source_type"] == "speech"
    from app.db.data_usage import DataUsageRepository

    DataUsageRepository(env.pool).record_page_and_items(env.page_id, env.url, "quote_answer")  # 같은 주소 → 공공데이터 항목도
    after = next(i for i in pub.items(1, 50, None, None, None)["items"] if i["id"] == item_id)
    assert after["usage_labels"] == ["오늘의 문장 - AI 답변"]  # (기존) 웹크롤러 → (변경) 오늘의 문장 - AI 답변
    assert [i["id"] for i in pub.items(1, 50, None, None, None, usage_type="quote_answer")["items"]] == [item_id]
    PublicDataRepository(env.pool).record_usage("quote_reference", keys=[("mofa_speech", "k1")])
    assert "오늘의 문장 - '참고'" in pub.item(item_id)["usage_labels"]
    assert {u["usage_type"] for u in pub.item(item_id)["usage_detail"]} == {"quote_answer", "quote_reference"}


def test_scheduler_counts_curation_backlog_and_tonights_discoveries(env):
    from app.services.crawl_scheduler import CrawlRepository

    repo = CrawlRepository(env.pool, env.settings)
    assert repo.curation_backlog() == 1  # 운영 시험에서 남겨 둔 1건
    start = NOW - timedelta(hours=1)
    for minutes, status, saved in ((50, "done", 15), (20, "done", 0), (5, "skipped", 0)):
        at = NOW - timedelta(minutes=minutes)
        env.pool.execute(
            "INSERT INTO crawl_runs (slot_key, trigger_type, task, status, host, started_at_utc, finished_at_utc, saved) "
            "VALUES (%s,'schedule','discover',%s,'pytest',%s,%s,%s)",
            (f"pytest:{minutes}", status, at, at + timedelta(minutes=9), saved))
    runs = repo.discover_runs_since(start.replace(tzinfo=timezone.utc))
    assert [(r.status, r.pages) for r in runs] == [("done", 15), ("done", 0)]  # 건너뜀은 세지 않음
    last = repo.last_discover_run()
    assert last and last.pages == 0
    asyncio.run(asyncio.sleep(0))
