"""웹크롤러 자동 발견(1~3단계)·대기열 수집(4~5단계)·스케줄러 계획 — MySQL 없이 도는 단위 테스트.

외부 API(OpenAI·MediaWiki·Wikidata·Gutendex)는 부르지 않습니다:
    - 위키미디어·Gutendex: crawler/discovery/fixtures.py 의 가짜 전송기(tests/fixtures/crawler/discovery/catalog.json)
    - OpenAI: httpx2.MockTransport 로 Structured Outputs 응답을 흉내
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from app.services import crawl_scheduler as cs
from app.services.crawl_scheduler import (
    CrawlPlan,
    CrawlPlanner,
    ProcessOutcome,
    SourceState,
    summarize,
)
from crawler.discover import gather_suggestions, resolve_all, summarize_outcomes
from crawler.discovery.fixtures import FixtureTransport, load_catalog
from crawler.discovery.http import ApiCall, PoliteApiClient, normalize_mediawiki_xml
from crawler.discovery.models import SuggestedWork, make_source_id, url_hash, work_key
from crawler.discovery.registry import KnownCatalog, crawl_failure_reason
from crawler.discovery.resolvers import create_resolvers
from crawler.discovery.rights import korean_copyright_decision
from crawler.discovery.suggesters import (
    OpenAIWorkSuggester,
    SeedWorkSuggester,
    SuggestionError,
    WorkSuggester,
    create_suggesters,
    pick,
    user_prompt,
)

FIXTURES = Path(__file__).parent / "fixtures" / "crawler"
TODAY = date(2026, 12, 9)


def work(title: str, author: str, region: str = "kr", death: int | None = None) -> SuggestedWork:
    return SuggestedWork(title=title, author=author, region=region, author_death_year=death, genre="소설",
                         why_for_teens="테스트")


def fixture_client() -> PoliteApiClient:
    return PoliteApiClient("pytest-agent/1.0", interval_s=0.0, transport=FixtureTransport(load_catalog(FIXTURES)))


# ── 국내 저작권 판정(코드가 결정, LLM 은 믿지 않음) ───────────────
def test_korean_copyright_rule_uses_the_1962_boundary_and_70_years():
    assert korean_copyright_decision(1962, TODAY).expired
    assert korean_copyright_decision(1943, TODAY).expired
    protected = korean_copyright_decision(1968, TODAY)  # 예: 미국은 퍼블릭 도메인이어도 국내는 2038년까지 보호
    assert not protected.expired and protected.reason_code == "rights_protected"
    assert korean_copyright_decision(1955, date(2026, 1, 1)).expired is True
    unknown = korean_copyright_decision(None, TODAY)
    assert not unknown.expired and unknown.reason_code == "rights_unverified"


# ── XML → JSON ──────────────────────────────────────────────────
def test_mediawiki_xml_becomes_the_same_shape_as_json():
    from app.openapi_clients.xml_json import xml_to_json

    raw = ('<?xml version="1.0"?><api batchcomplete=""><query><searchinfo totalhits="2"/><search>'
           '<p ns="0" title="봄봄" size="21544"/><p ns="0" title="봄봄/1" size="900"/></search></query></api>')
    data = normalize_mediawiki_xml(xml_to_json(raw))
    assert data["batchcomplete"] is True
    assert [p["title"] for p in data["query"]["search"]] == ["봄봄", "봄봄/1"]
    single = normalize_mediawiki_xml(xml_to_json('<api><query><pages><page title="X" missing=""/></pages></query></api>'))
    assert single == {"query": {"pages": [{"title": "X", "missing": True}]}}
    assert normalize_mediawiki_xml(xml_to_json('<api><error code="maxlag" info="lag"/></api>'))["error"]["code"] == "maxlag"


def test_xml_response_is_converted_and_counted():
    client = fixture_client()
    hits = create_resolvers(client, 2, TODAY)["kr"].wiki.search("봄봄 김유정")
    assert hits and hits[0]["title"] == "봄봄"
    assert client.calls[-1].response_format == "xml" and client.calls[-1].status == "success"


def test_dangerous_xml_is_refused_as_a_parse_error():
    bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
            '<api><query>&lol2;</query></api>')
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=bomb, headers={"Content-Type": "text/xml"}))
    client = PoliteApiClient("pytest", interval_s=0, transport=transport)
    assert client.get_json("mediawiki", "search", "https://ko.wikisource.org/w/api.php", {}, "x") is None
    assert client.calls[0].status == "failure" and client.calls[0].reason == "parse_error"


# ── 예의 있는 호출기 ────────────────────────────────────────────
def test_polite_client_waits_between_calls_and_retries_once_after_retry_after():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["User-Agent"])
        if len(seen) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, request=request)
        return httpx.Response(200, json={"results": [1]}, request=request)

    sleeps: list[float] = []
    client = PoliteApiClient("AidulQuoteCollector/1.0 (+contact)", interval_s=1.0,
                             transport=httpx.MockTransport(handler), sleep=sleeps.append)
    data = client.get_json("gutendex", "verify", "https://gutendex.com/books/", {"search": "x"}, "x")
    client.get_json("gutendex", "verify", "https://gutendex.com/books/", {"search": "y"}, "y")
    assert data == {"results": [1]} and len(seen) == 3 and seen[0].startswith("AidulQuoteCollector")
    assert 2.0 in sleeps and any(0 < s <= 1.0 for s in sleeps)  # Retry-After 2초 + 호출 간격
    assert [c.status for c in client.calls] == ["success", "success"]


def test_maxlag_error_is_retried_then_recorded_as_server_busy():
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"error": {"code": "maxlag"}}, request=req))
    client = PoliteApiClient("pytest", interval_s=0, transport=transport, sleep=lambda s: None)
    assert client.get_json("mediawiki", "search", "https://en.wikisource.org/w/api.php", {}, "x") is None
    assert client.calls[0].reason == "server_busy"


@pytest.mark.parametrize(("status", "error", "reason"), [
    ("blocked", "", "robots_blocked"), ("stopped", "", "stopped"), ("failed", "ReadTimeout: x", "timeout"),
    ("failed", "HTTPStatusError: Client error '404 Not Found'", "http_4xx"), ("failed", "boom", "error")])
def test_crawl_failures_get_reason_codes(status, error, reason):
    assert crawl_failure_reason({"status": status, "error": error}) == reason


# ── 1단계: 작품 제안 ────────────────────────────────────────────
def test_prompt_is_the_users_question_and_exclusions_are_data():
    text = user_prompt(10, ["현진건 — 운수 좋은 날"])
    assert "저작권 만료된 문학 작품 20권(영어권 국가 10권, 대한민국 10권)" in text and "운수 좋은 날" in text


def test_pick_keeps_per_region_limits_and_skips_known_works():
    works = [work("A", "갑"), work("A", "갑"), work("B", "을"), work("C", "병"), work("X", "Y", "en")]
    picked = pick(works, 2, {work_key("을", "B")})
    assert [(w.title, w.region) for w in picked] == [("A", "kr"), ("C", "kr"), ("X", "en")]


class OneKorean(WorkSuggester):
    name = "openai"

    def suggest(self, per_region, exclude, exclude_keys):
        return [work("운수 좋은 날", "현진건"), work("새 작품", "새 작가")]


class Broken(WorkSuggester):
    name = "openai"

    def suggest(self, per_region, exclude, exclude_keys):
        raise SuggestionError("down")


def test_seed_list_tops_up_what_the_llm_left_out():
    known = KnownCatalog(keys={work_key("현진건", "운수 좋은 날")})
    works, origin, used = gather_suggestions([OneKorean(), SeedWorkSuggester()], 2, known)
    assert next(w.title for w in works if w.region == "kr") == "새 작품"
    assert sum(w.region == "kr" for w in works) == 2 and sum(w.region == "en" for w in works) == 2
    assert origin[work_key("새 작가", "새 작품")] == "openai" and used == ["openai", "seed"]
    assert work_key("현진건", "운수 좋은 날") not in origin  # 이미 수집한 작품은 다시 고르지 않음


def test_a_failing_llm_falls_back_to_the_seed_list():
    works, _, used = gather_suggestions([Broken(), SeedWorkSuggester()], 3, KnownCatalog())
    assert used == ["seed"] and len(works) == 6


def openai_settings(**over):
    base = {"openai_api_key": SecretStr("sk-test-not-real"), "openai_model": "gpt-6-luna",
            "openai_reasoning_effort": "low", "openai_timeout_s": 5, "openai_base_url": None,
            "crawl_discovery_llm": "auto", "effective_llm_provider": "openai"}
    base.update(over)
    return SimpleNamespace(**base)


def chat_response(content: str | None, refusal: str | None = None) -> dict:
    return {"id": "chatcmpl-1", "object": "chat.completion", "created": 1, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": content, "refusal": refusal}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def openai_with(handler):
    import httpx2

    recorder = PoliteApiClient("pytest", interval_s=0)
    return OpenAIWorkSuggester(openai_settings(), recorder, httpx2.Client(transport=httpx2.MockTransport(handler))), recorder


def test_openai_structured_outputs_are_sent_automatically_and_parsed():
    import httpx2

    bodies: list[dict] = []

    def handler(request):
        bodies.append(json.loads(request.content))
        works = {"works": [
            {"title": "메밀꽃 필 무렵", "author": "이효석", "region": "kr", "author_death_year": 1942, "genre": "소설",
             "why_for_teens": "짧고 아름다운 문장"},
            {"title": "Pollyanna", "author": "Eleanor H. Porter", "region": "en", "author_death_year": 1920,
             "genre": "novel", "why_for_teens": "positive"}]}
        return httpx2.Response(200, json=chat_response(json.dumps(works, ensure_ascii=False)))

    suggester, recorder = openai_with(handler)
    works = suggester.suggest(10, ["현진건 — 운수 좋은 날"], set())
    assert [w.title for w in works] == ["메밀꽃 필 무렵", "Pollyanna"]
    body = bodies[0]
    assert body["response_format"]["type"] == "json_schema" and body["response_format"]["json_schema"]["strict"]
    assert body["messages"][1]["content"].startswith("영어권 국가, 대한민국 저작권법 기준")
    assert recorder.calls[0].api == "openai" and recorder.calls[0].status == "success"
    assert "sk-test" not in json.dumps([c.__dict__ for c in recorder.calls], default=str)


@pytest.mark.parametrize(("response", "reason"), [
    (lambda httpx2: httpx2.Response(200, json=chat_response(None, refusal="no")), "llm_refusal"),
    (lambda httpx2: httpx2.Response(200, json=chat_response('{"works": [{"title": 1}]}')), "llm_invalid"),
    (lambda httpx2: httpx2.Response(500, json={"error": {"message": "x"}}), "http_5xx"),
])
def test_openai_failures_are_recorded_with_a_reason(response, reason):
    import httpx2

    suggester, recorder = openai_with(lambda request: response(httpx2))
    with pytest.raises(SuggestionError):
        suggester.suggest(10, [], set())
    assert recorder.calls[-1].status == "failure" and recorder.calls[-1].reason == reason


def test_without_a_key_the_seed_list_is_used_and_the_reason_is_recorded():
    recorder = PoliteApiClient("pytest", interval_s=0)
    chain = create_suggesters(openai_settings(openai_api_key=SecretStr(""), effective_llm_provider="offline"), recorder)
    assert [s.name for s in chain] == ["seed"]
    assert recorder.calls[0].status == "skipped" and recorder.calls[0].reason == "llm_unavailable"
    seed_only = PoliteApiClient("pytest", interval_s=0)
    assert [s.name for s in create_suggesters(openai_settings(crawl_discovery_llm="seed"), seed_only)] == ["seed"]
    assert seed_only.calls == []


# ── 2·3단계: 실제 확인 ─────────────────────────────────────────
def test_resolvers_verify_rights_and_find_wikisource_pages():
    client = fixture_client()
    known = KnownCatalog()
    works = [work("운수 좋은 날", "현진건"), work("동백꽃", "김유정"), work("메밀꽃 필 무렵", "이효석"),
             work("The Secret Garden", "Frances Hodgson Burnett", "en"),
             work("The Wind in the Willows", "Kenneth Grahame", "en"),
             work("Alice's Adventures in Wonderland", "Lewis Carroll", "en")]
    outcomes = resolve_all(works, {}, create_resolvers(client, 2, TODAY), known)
    by = {o.work.title: o for o in outcomes}
    assert by["운수 좋은 날"].status == "queued" and by["운수 좋은 날"].death_year == 1943
    assert by["운수 좋은 날"].pages[0].id == make_source_id("kr", "ko.wikisource.org/운수 좋은 날")
    assert (by["동백꽃"].status, by["동백꽃"].reason) == ("rejected", "not_found")
    # Wikidata 시간 초과는 '저작권 확인 불가'(30일 묶음)가 아니라 '일시 장애'(30분 뒤 다시 확인) — 12-09 실행 로그 개선
    assert (by["메밀꽃 필 무렵"].status, by["메밀꽃 필 무렵"].reason) == ("rejected", "verify_unavailable")
    assert by["메밀꽃 필 무렵"].transient is True
    garden = by["The Secret Garden"]
    assert [p.url.rsplit("/", 1)[-1] for p in garden.pages] == ["Chapter_1", "Chapter_2"]  # 자연 정렬·작품당 2쪽
    assert "미국 퍼블릭 도메인" in garden.rights and garden.verified_by == "gutendex+mediawiki"
    # E2E 3차 N-05: Wikidata 를 먼저 — 아는 작가면 느린 Gutendex 를 아예 부르지 않음(위 비밀의 화원은 Wikidata 에 없어 Gutendex 로)
    willows = by["The Wind in the Willows"]
    assert willows.status == "queued" and willows.verified_by == "wikidata+mediawiki"
    assert (by["Alice's Adventures in Wonderland"].reason) == "no_text"  # 짧은 안내 문서뿐
    summary = summarize_outcomes(outcomes)
    assert summary["queued_works"] == 3 and summary["queued_pages"] == 4
    assert summary["rejected"] == {"not_found": 1, "verify_unavailable": 1, "no_text": 1}
    assert summary["transient"] == 1
    reasons = {(c.api, c.reason) for c in client.calls if c.status == "failure"}
    assert ("wikidata", "timeout") in reasons
    assert "The Wind in the Willows" not in {c.target for c in client.calls if c.api == "gutendex"}


def test_llm_death_year_is_never_trusted():
    client = fixture_client()
    outcome = create_resolvers(client, 2, TODAY)["kr"].resolve(work("운수 좋은 날", "현진건", death=1999))
    assert outcome.death_year == 1943 and outcome.evidence["llm_death_year"] == 1999 and outcome.status == "queued"


def test_pages_already_registered_are_dropped_as_duplicates():
    client = fixture_client()
    url = "https://ko.wikisource.org/wiki/운수_좋은_날"
    known = KnownCatalog(urls={url_hash(url)})
    outcome = resolve_all([work("운수 좋은 날", "현진건")], {}, create_resolvers(client, 2, TODAY), known)[0]
    assert outcome.status == "duplicate" and outcome.pages == []


def test_every_fixture_page_has_html_for_the_offline_crawl():
    pages = json.loads((FIXTURES / "discovery" / "pages.json").read_text(encoding="utf-8"))
    for sid, key in pages.items():
        region = "kr" if key.startswith("ko.") else "en"
        assert make_source_id(region, key) == sid and (FIXTURES / f"{sid}.html").is_file()


# ── 4단계: 수집기 본문 파일·소스별 저장 수 ──────────────────────
def test_run_crawl_keeps_body_text_and_saved_count_per_source(tmp_path, monkeypatch):
    from crawler import run_crawl

    config = tmp_path / "queue.yaml"
    config.write_text(
        "user_agent: pytest\nrequest_interval_seconds: 0\nallowed_hosts: [ko.wikisource.org]\nsources:\n"
        "  - {id: auto_kr_4d66814a3b, name: 운수, url: 'https://ko.wikisource.org/wiki/x', language: ko, "
        "author: 현진건, work: 운수 좋은 날, rights: x, mode: static, selector: 'div.mw-parser-output p'}\n",
        encoding="utf-8")
    saved_groups: list[int] = []
    monkeypatch.setattr(run_crawl, "save_to_mysql", lambda group: saved_groups.append(len(group)) or len(group))
    code = run_crawl.main(["--config", str(config), "--fixtures", str(FIXTURES), "--out", str(tmp_path / "out"),
                           "--mysql", "--result-file", str(tmp_path / "result.json"),
                           "--texts-dir", str(tmp_path / "texts"), "--only", "auto_kr_4d66814a3b"])
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert code == 0 and saved_groups == [3]
    assert result["by_source"]["auto_kr_4d66814a3b"]["saved"] == 3
    body = (tmp_path / "texts" / "auto_kr_4d66814a3b.txt").read_text(encoding="utf-8")
    assert body.startswith("새침하게 흐린 품이") and json.loads(
        (tmp_path / "texts" / "auto_kr_4d66814a3b.json").read_text())["chars"] == len(body)


# ── 스케줄러: 실행 순서 ─────────────────────────────────────────
NOW = datetime(2026, 12, 8, 15, 10, tzinfo=timezone.utc)  # 한국 12-09 00:10


def ok_state(sid: str, hours_ago: float) -> SourceState:
    at = NOW - timedelta(hours=hours_ago)
    return SourceState(sid, "ok", 0, at, at, at + timedelta(hours=20))


def test_plan_order_curated_then_queue_then_discover_then_verify():
    planner = CrawlPlanner(["a", "b"], 2, timedelta(hours=20), recrawl_completed=False)
    fresh = {"a": ok_state("a", 1), "b": ok_state("b", 1)}
    assert planner.plan(NOW, {}, None, ["q1"], "찾기").sources == ("a", "b")  # ① 기본 수집처 먼저
    queue = planner.plan(NOW, fresh, None, ["q1", "q2", "q3"], "찾기")
    assert (queue.task, queue.config, queue.sources) == ("crawl", "queue", ("q1", "q2"))  # ② 대기열
    assert planner.plan(NOW, fresh, None, [], "찾기").task == "discover"  # ③ 새 작품 찾기
    assert planner.plan(NOW, fresh, None, [], None).task == "verify"  # ④ 원문 대조
    idle = planner.plan(NOW, fresh, NOW, [], None, note="검토 대기 후보 600건")
    assert idle.task == "idle" and "검토 대기 후보 600건" in idle.reason


def test_completed_sources_are_not_crawled_again_unless_asked():
    old = {"a": ok_state("a", 30)}
    assert CrawlPlanner(["a"], 2, None, recrawl_completed=False).plan(NOW, old, None).task == "idle"
    assert CrawlPlanner(["a"], 2, None, recrawl_completed=True).plan(NOW, old, None).sources == ("a",)
    failed = SourceState("q1", "failed", 1, NOW - timedelta(minutes=10), None, NOW + timedelta(minutes=20))
    assert CrawlPlanner([], 2, None, recrawl_completed=False).plan(NOW, {"q1": failed}, None, ["q1"]).task == "idle"


def discovery_config(tmp_path: Path, policy: str = "budget") -> cs.DiscoveryConfig:
    return cs.DiscoveryConfig(find_new=True, every=timedelta(hours=20), retry=timedelta(minutes=30),
                              per_region=10, out_dir=tmp_path / "data", curated_path=tmp_path / "sources.yaml",
                              max_attempts=3, text_max_chars=50_000, review_pages=40, review_window=timedelta(days=7),
                              policy=policy, per_night=3, empty_backoff=timedelta(minutes=30))


class DiscoveryRepo:
    """CrawlRepository 의 자동 발견 메서드까지 흉내 낸 메모리 저장소."""

    def __init__(self, queued=(), last=None, backlog=0, recent=0, oldest=None, tonight=(), states=None):
        self.queued, self.last, self.backlog = list(queued), last, backlog
        self.recent, self.oldest = recent, oldest
        self.tonight = list(tonight)  # 이번 수집 시간대의 작품 찾기 (상태, 끝난 시각, 올린 쪽 수)
        self.states = states
        self.claims, self.finished, self.completed, self.exports, self.ranks = [], [], [], [], []

    def source_states(self):
        return self.states if self.states is not None else {"a": ok_state("a", 1)}

    def last_discover_run(self):
        if self.last is None:
            return None
        status, at, *rest = self.last
        return cs.DiscoveryRun(status, at, int(rest[0]) if rest else 5)

    def discover_runs_since(self, since):
        return [cs.DiscoveryRun(st, at, pages) for st, at, pages in self.tonight]

    def last_finished_at(self, task):
        return NOW

    def queued_pages(self):
        return list(self.queued)

    def last_attempt(self, task):
        return self.last

    def review_backlog(self):
        return self.backlog

    def recent_collected_pages(self, since):
        return self.recent

    def collected_at_rank(self, since, offset):
        self.ranks.append((since, offset))
        return self.oldest

    def export_queue(self, discovery):
        self.exports.append(discovery.out_dir)
        return {"queued": len(self.queued), "completed": 0}

    def claim_run(self, slot_key, trigger, task, sources, host, started_at):
        self.claims.append((task, tuple(sources)))
        return len(self.claims)

    def try_lock(self):
        return SimpleNamespace(release=lambda: None)

    def finish_run(self, run_id, status, finished_at, duration_ms, candidates, saved, stats, message):
        self.finished.append((status, candidates, saved, message))

    def record_sources(self, *args):
        pass

    def complete_crawl(self, run_id, plan, outcomes, texts_dir, now, discovery, process_status):
        self.completed.append((plan.config, tuple(plan.sources), outcomes))
        return {"collected": 1}

    def mark_stale_running(self, older_than, now):
        return 0


class Runner:
    grace_s = 0.1

    def __init__(self, result):
        self.result, self.args = result, []

    def run(self, module_args, deadline, log_path, result_path, stop):
        self.args.append(module_args)
        (log_path.parent / "texts").mkdir(parents=True, exist_ok=True)
        return ProcessOutcome("exited", 0, 500, self.result)


def scheduler(tmp_path, repo, runner, policy: str = "budget", clock=None, curation=None):
    window = cs.CrawlWindow(cs.resolve_timezone("Asia/Seoul"), cs.parse_hhmm("00:00"), cs.parse_hhmm("06:00"),
                            timedelta(minutes=10))
    cfg = cs.SchedulerConfig(window=window, sources=["a"], per_run=2, refresh=timedelta(hours=20),
                             retry=timedelta(minutes=30), verify_every=timedelta(hours=20),
                             run_timeout=timedelta(minutes=9), on_startup="never", startup_delay_s=0, keep_runs=3,
                             runs_dir=tmp_path / "runs", reports_dir=tmp_path, quotes_path=tmp_path / "q.json",
                             discovery=discovery_config(tmp_path, policy), recrawl_completed=False,
                             curation=curation)
    return cs.CrawlScheduler(cfg, repo, runner, clock=clock or (lambda: NOW), host="pytest:1")


def test_empty_queue_runs_discovery_as_a_separate_process(tmp_path):
    repo = DiscoveryRepo()
    runner = Runner({"suggested": 20, "queued_works": 8, "queued_pages": 14, "rejected": {"rights_unverified": 3},
                     "duplicates": 2, "suggesters": ["openai", "seed"]})
    tick = asyncio.run(scheduler(tmp_path, repo, runner).run_once("schedule", NOW))
    assert tick["task"] == "discover" and repo.claims == [("discover", ())]
    args = runner.args[0]
    assert args[:2] == ["crawler.discover", "--mysql"] and args[args.index("--run-id") + 1] == "1"
    assert args[args.index("--per-region") + 1] == "10"
    assert "--ignore-backlog" in args  # 2026-12-18: 검토 속도는 스케줄러가 판단 — 문장 기준(500)을 두 번 적용하지 않음
    status, candidates, saved, message = repo.finished[0]
    assert (status, candidates, saved) == ("done", 20, 14)
    assert "대기열 등록 8건(14쪽)" in message and "사망 연도 확인 불가 3" in message


def test_queued_pages_are_crawled_with_the_queue_config_then_completed(tmp_path):
    repo = DiscoveryRepo(queued=["auto_kr_1", "auto_kr_2", "auto_kr_3"])
    result = {"candidates": 5, "mysql": {"saved": 4}, "by_source": {
        "auto_kr_1": {"status": "ok", "fetcher": "static", "candidates": 3, "saved": 3},
        "auto_kr_2": {"status": "failed", "fetcher": "static", "candidates": 0, "error": "ReadTimeout"}}}
    runner = Runner(result)
    sched = scheduler(tmp_path, repo, runner)
    tick = asyncio.run(sched.run_once("schedule", NOW))
    assert tick["task"] == "crawl" and tick["config"] == "queue" and tick["sources"] == ["auto_kr_1", "auto_kr_2"]
    args = runner.args[0]
    assert args[args.index("--config") + 1] == str(tmp_path / "data" / "sources.yaml")
    assert "--texts-dir" in args and args[-3:] == ["--only", "auto_kr_1", "auto_kr_2"]
    config, sources, outcomes = repo.completed[0]
    assert config == "queue" and sources == ("auto_kr_1", "auto_kr_2") and outcomes["auto_kr_2"]["status"] == "failed"
    assert repo.exports == [tmp_path / "data"]  # 2026-12-18: 수집 직전에 DB 원본에서 대기열 YAML 을 다시 만듦(새 컨테이너 대비)
    assert not any((tmp_path / "runs").glob("*/texts"))  # 본문 파일은 DB 로 옮긴 뒤 지움


@pytest.mark.parametrize(("last", "recent", "expect"), [
    (("done", NOW - timedelta(hours=2)), 0, "다음 작품 찾기"),   # 20시간이 안 지남
    (("failed", NOW - timedelta(minutes=40)), 0, None),        # 실패는 30분 뒤 다시
    (None, 45, "최근 7일 동안 새로 모은 글 45편"),               # 사람 검토 속도(최근 7일 새 글 40편 이상)면 쉼
])
def test_nightly_policy_keeps_the_old_once_a_night_rule(tmp_path, last, recent, expect):
    """CRAWL_DISCOVERY_POLICY=nightly(예전 방식)는 그대로 — 성공하면 20시간 쉼."""
    sched = scheduler(tmp_path, DiscoveryRepo(last=last, recent=recent), Runner({}), policy="nightly")
    _queued, reason, note = sched._discovery_inputs(NOW)
    if expect is None:
        assert reason and not note
    else:
        assert reason is None and expect in note


def test_many_unreviewed_sentences_no_longer_starve_discovery(tmp_path):
    """운영 12-18 재현: 책 3권 문장 12,661건이 '검토 대기'여도(예전 기준 500 → 밤새 쉼) 최근 새 글이 7편이면 찾음."""
    repo = DiscoveryRepo(backlog=12_661, recent=7)
    _queued, reason, note = scheduler(tmp_path, repo, Runner({}))._discovery_inputs(NOW)
    assert reason and "최근 7일 새 글 7편/기준 40편" in reason and "검토 대기 문장 12661건" in reason and not note


def test_review_pace_rest_says_when_discovery_resumes_on_its_own(tmp_path):
    """기준 이상이면 쉬되, 가장 오래된 글이 기간 밖으로 빠지는 시각(저절로 풀리는 때)을 알려 줌 — 기아 상태 방지."""
    oldest = NOW - timedelta(days=6, hours=23)
    repo = DiscoveryRepo(recent=57, oldest=oldest)
    _queued, reason, note = scheduler(tmp_path, repo, Runner({}))._discovery_inputs(NOW)
    assert reason is None and "57편" in note and "기준 40편" in note
    assert repo.ranks == [(NOW - timedelta(days=7), 17)]  # 57-40=17번째(0부터)가 빠지면 39편 → 다시 찾음
    resume = (oldest + timedelta(days=7)).astimezone(cs.resolve_timezone("Asia/Seoul"))
    assert f"{resume:%m-%d %H:%M} 이후 다시 찾음" in note


def test_queue_export_failure_does_not_stop_the_crawl(tmp_path):
    repo = DiscoveryRepo(queued=["auto_kr_1"])

    def broken(_discovery):
        raise OSError("bucket not mounted")

    repo.export_queue = broken
    runner = Runner({"candidates": 1, "by_source": {"auto_kr_1": {"status": "ok", "candidates": 1}}})
    tick = asyncio.run(scheduler(tmp_path, repo, runner).run_once("schedule", NOW))
    assert tick["task"] == "crawl" and tick["status"] == "done" and runner.args  # 수집기는 그대로 실행


def test_discover_summary_when_skipped_for_backlog():
    out = summarize(CrawlPlan("discover"), ProcessOutcome("exited", 0, 10, {"skipped": "검토 대기 후보가 600건이라 쉬어요."}))
    assert out[0] == "done" and out[4].startswith("검토 대기 후보가 600건")


def test_run_folders_for_discovery_are_pruned_too():
    assert cs.RUN_DIR_PATTERN.match("20261209T001000_7_discover")


def test_api_call_records_hold_no_secrets():
    call = ApiCall("openai", "suggest", "skipped", "llm_unavailable", target="OPENAI_API_KEY 없음")
    assert "sk-" not in json.dumps(call.__dict__, default=str)


# ── 2026-12-20: 01:20~01:30 이후 밤새 '쉼'만 하던 문제(하룻밤 예산 정책) ──
def at_kst(h: int, mi: int) -> datetime:
    return datetime(2026, 12, 20, h, mi, tzinfo=cs.resolve_timezone("Asia/Seoul")).astimezone(timezone.utc)


def test_budget_policy_refills_the_queue_again_the_same_night(tmp_path):
    """운영 12-20 재현: 00:00 찾기(15쪽) → 01:20 대기열 비움 → 01:30 예전엔 원문 대조 뒤 05:50 까지 쉼. 이제 다시 찾음."""
    now = at_kst(1, 30)
    repo = DiscoveryRepo(last=("done", at_kst(0, 9), 15), tonight=[("done", at_kst(0, 9), 15)])
    _queued, reason, note = scheduler(tmp_path, repo, Runner({}), clock=lambda: now)._discovery_inputs(now)
    assert reason and "오늘 밤 2/3회" in reason and not note
    old = scheduler(tmp_path, repo, Runner({}), policy="nightly", clock=lambda: now)._discovery_inputs(now)
    assert old[1] is None and "다음 작품 찾기" in old[2]  # 예전 방식이면 20시간 쉼 → 05:50 까지 빈 칸


def test_budget_policy_stops_after_the_nightly_cap(tmp_path):
    now = at_kst(4, 0)
    runs = [("done", at_kst(0, 9), 15), ("done", at_kst(1, 39), 12), ("done", at_kst(3, 9), 9)]
    repo = DiscoveryRepo(last=runs[-1], tonight=runs)
    _queued, reason, note = scheduler(tmp_path, repo, Runner({}), clock=lambda: now)._discovery_inputs(now)
    assert reason is None and "3/3회를 다 했어요" in note


@pytest.mark.parametrize(("last", "minutes_after", "expect_rest"), [
    (("done", 0), 20, True),     # 0쪽: 30분 백오프(같은 질문을 10분마다 반복하지 않음)
    (("done", 0), 40, False),    # 30분이 지나면 다시
    (("failed", 5), 20, True),   # 실패·일시 장애: 30분 뒤 다시
    (("done", 7), 0, False),     # 새 쪽을 올렸으면 바로 다음 찾기 가능
])
def test_budget_policy_backs_off_after_an_empty_or_failed_search(tmp_path, last, minutes_after, expect_rest):
    finished = at_kst(1, 0)
    now = finished + timedelta(minutes=minutes_after)
    status, pages = last
    repo = DiscoveryRepo(last=(status, finished, pages), tonight=[(status, finished, pages)])
    _queued, reason, note = scheduler(tmp_path, repo, Runner({}), clock=lambda: now)._discovery_inputs(now)
    assert (reason is None) is expect_rest
    if expect_rest:
        assert "다음 작품 찾기" in note


def test_pages_waiting_for_a_retry_no_longer_block_discovery(tmp_path):
    """재시도 시각(30분·1시간·2시간 뒤)을 기다리는 대기열 쪽이 남아도 그동안 새 작품을 찾음(예전: '대기열 n쪽 재시도 대기')."""
    now = at_kst(2, 0)
    waiting = SourceState("auto_kr_9", "failed", 1, now - timedelta(minutes=10), None, now + timedelta(minutes=50))
    repo = DiscoveryRepo(queued=["auto_kr_9"], states={"a": ok_state("a", 1), "auto_kr_9": waiting},
                         last=("done", at_kst(0, 9), 15), tonight=[("done", at_kst(0, 9), 15)])
    queued, reason, _note = scheduler(tmp_path, repo, Runner({}), clock=lambda: now)._discovery_inputs(now)
    assert queued == ["auto_kr_9"] and reason and "재시도 시각을 기다리는 중" in reason
    old = scheduler(tmp_path, repo, Runner({}), policy="nightly", clock=lambda: now)._discovery_inputs(now)
    assert old[1] is None and "재시도 대기" in old[2]


def test_idle_slots_go_to_curation_after_discovery_and_verify(tmp_path):
    """찾기 예산을 다 쓰고 원문 대조도 끝났으면 남는 칸은 후보 문장 AI 1차 선별(crawler.curate)."""
    now = at_kst(4, 40)
    runs = [("done", at_kst(0, 9), 15), ("done", at_kst(1, 39), 12), ("done", at_kst(3, 9), 9)]
    repo = DiscoveryRepo(last=runs[-1], tonight=runs)
    repo.curation_backlog = lambda: 18_400
    repo.last_finished_at = lambda task: at_kst(4, 30)  # 04:30 원문 대조를 이미 함
    runner = Runner({"screened": 120, "rule_rejected": 70, "judged": 50, "passed": 9, "rejected": 38,
                     "needs_human": 3, "promoted": 9, "engine": "openai"})
    sched = scheduler(tmp_path, repo, runner, clock=lambda: now, curation=cs.CurationSchedule(True, 120))
    tick = asyncio.run(sched.run_once("schedule", now))
    assert tick["task"] == "curate" and "18400건" in tick["reason"]
    args = runner.args[0]
    assert args[:2] == ["crawler.curate", "--mysql"] and args[args.index("--limit") + 1] == "120"
    status, candidates, saved, message = repo.finished[0]
    assert (status, candidates, saved) == ("done", 120, 9) and "추천 후보 등록 9건" in message


def test_curation_is_off_or_idle_without_candidates(tmp_path):
    now = at_kst(4, 40)
    runs = [("done", at_kst(0, 9), 15), ("done", at_kst(1, 39), 12), ("done", at_kst(3, 9), 9)]
    repo = DiscoveryRepo(last=runs[-1], tonight=runs)
    repo.curation_backlog = lambda: 0
    repo.last_finished_at = lambda task: at_kst(4, 30)
    tick = asyncio.run(scheduler(tmp_path, repo, Runner({}), clock=lambda: now,
                                 curation=cs.CurationSchedule(True, 120)).run_once("schedule", now))
    assert tick["task"] == "idle"
    repo.curation_backlog = lambda: 50
    tick = asyncio.run(scheduler(tmp_path, repo, Runner({}), clock=lambda: now,
                                 curation=cs.CurationSchedule(False, 120)).run_once("schedule", now))
    assert tick["task"] == "idle"


def test_a_whole_night_uses_every_slot(tmp_path):
    """00:00~05:50 36칸 시뮬레이션: 찾기 3번 · 수집 · 원문 대조 1번 · 남는 칸은 선별 — '쉼'이 없어야 함(예전 26칸 쉼)."""
    tz = cs.resolve_timezone("Asia/Seoul")
    window = cs.CrawlWindow(tz, cs.parse_hhmm("00:00"), cs.parse_hhmm("06:00"), timedelta(minutes=10))
    d = discovery_config(tmp_path)
    planner = CrawlPlanner([], 2, timedelta(hours=20), recrawl_completed=False)
    states: dict[str, SourceState] = {}
    queue: list[str] = []
    runs: list[tuple[str, datetime, int]] = []
    last_verify = at_kst(1, 30) - timedelta(days=1)
    tasks = []
    for i in range(36):
        now = at_kst(0, 0) + timedelta(minutes=10 * i)
        due = planner.due_sources(now, states, queue)
        facts = cs.DiscoveryFacts(now, len(queue), len(due),
                                  cs.DiscoveryRun(*runs[-1]) if runs else None,
                                  tuple(cs.DiscoveryRun(*r) for r in runs), tz)
        rest = cs.discovery_policy(d.policy).gate(facts, d)
        plan = planner.plan(now, states, last_verify, queue, None if rest else "찾기", rest or "", "선별")
        tasks.append(plan.task)
        if plan.task == "discover":
            pages = 15 if len(runs) < 2 else 9
            queue += [f"p{len(runs)}_{n}" for n in range(pages)]
            runs.append(("done", now + timedelta(minutes=9), pages))
        elif plan.task == "crawl":
            for sid in plan.sources:
                states[sid] = SourceState(sid, "ok", 0, now, now, None)
            queue = [q for q in queue if q not in plan.sources]
        elif plan.task == "verify":
            last_verify = now
    assert window.contains(at_kst(5, 50))
    assert tasks.count("idle") == 0 and tasks.count("discover") == 3 and tasks.count("verify") == 1
    assert tasks.count("curate") >= 1 and tasks[-1] == "curate"
