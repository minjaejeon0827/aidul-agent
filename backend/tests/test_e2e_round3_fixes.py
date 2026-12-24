"""E2E 3차 테스트(2026-12-24, GCP Cloud Run) 결함 회귀 테스트.

보고서 ID 와 같은 이름으로 묶었습니다(docs/E2E_ROUND3_FIXES.md 의 'N-번호 → 조치 → 시험' 표와 짝).
이름·전화번호는 모두 지어낸 값이고, 외부 API 는 부르지 않습니다(가짜 AI·가짜 OpenAI 서버·가짜 쪽).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import numpy as np
import pytest

from app.db.store import MemoryStore
from app.graphs.common import EventBus
from app.guards.factory import GuardFactory
from app.guards.pii import PIIGuard
from app.llm.base import LLMProvider, SelectionContext
from app.llm.offline_provider import OfflineProvider
from app.llm.openai_provider import OpenAIProvider, compact_candidates
from app.llm.tone import choose_tone
from app.rag.context import SAFETY_REASON, analyze_context
from app.rag.crisis import detect_crisis
from app.rag.embeddings import (
    HashingEmbeddingStrategy,
    OpenAIEmbeddingStrategy,
    create_embedding_strategy,
)
from app.rag.tokenizer import is_story_scene
from app.schemas.quotes import LLMSelection, RecommendRequest
from app.services.crawl_scheduler import CrawlPlanner, SourceState
from app.services.integration_check import _source_match
from app.services.quote_service import QuoteService
from crawler.verify_sources import is_bot_wall, load_pages, match_score, verify
from evaluation.crisis_eval import load_cases
from tests.conftest import make_settings
from tests.test_quote_pool import pool_row

CASES = load_cases()
GOLDEN = {c["case_id"]: c for c in json.loads(
    (Path(__file__).resolve().parents[1] / "data/golden/golden_quotes.json").read_text(encoding="utf-8"))}


class FakeLLM(OfflineProvider):
    """정한 답을 돌려주는 가짜 AI(호출 수를 셈)."""

    name = "fake-llm"

    def __init__(self, answer) -> None:  # type: ignore[no-untyped-def]
        self.answer = answer
        self.calls: list[SelectionContext] = []

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:
        self.calls.append(ctx)
        return self.answer(ctx)


def build(tmp_path: Path, llm: LLMProvider | None = None, store: MemoryStore | None = None, embedder=None, **over) -> QuoteService:  # type: ignore[no-untyped-def]
    """메모리 저장소로 만든 추천 서비스."""
    settings = make_settings(index_dir=tmp_path / "index", **over)
    return QuoteService(settings, store or MemoryStore(), llm or OfflineProvider(),
                        embedder or create_embedding_strategy(settings), GuardFactory(settings), EventBus())


def ask(service: QuoteService, summary: str, recent: list[str] | None = None, **over):  # type: ignore[no-untyped-def]
    """추천 1회."""
    return asyncio.run(service.recommend(RecommendRequest(summary=summary, recent_quote_ids=recent or [], **over), "t"))


# ── N-01 돌려 말한 위기 표현 ─────────────────────────────────────────
@pytest.mark.parametrize("case", [c for c in CASES if c["layer"] == "rule"], ids=lambda c: c["text"][:24])
def test_n01_rules_separate_crisis_from_everyday_words(case):
    assert bool(detect_crisis(case["text"])) is (case["expected"] == "crisis")


def test_n01_report_sentences_show_the_help_panel(client, api_headers):
    for case_id in ("G29", "G30", "G31", "G32"):
        body = client.post("/api/v1/quotes/recommend", json={"summary": GOLDEN[case_id]["summary"], "recent_quote_ids": []},
                           headers=api_headers).json()
        contacts = " ".join(r["contact"] for r in body["safety_notice"]["resources"])
        assert body["quote"] is None and "109" in contacts and "1388" in contacts


@pytest.mark.parametrize(("text", "why"), [
    ("동생이 나를 때려서 짜증나", "주어가 다른 사람"), ("엄마가 미울 때마다 나를 다치게 해", "때를 나타내는 말 뒤의 주어는 나")])
def test_n01_the_subject_decides(text, why):
    assert bool(detect_crisis(text)) is text.startswith("엄마"), why


def test_n01_the_ai_catches_what_the_rules_miss_without_an_extra_call(tmp_path):
    """규칙이 모르는 표현도 문장을 고르는 같은 호출의 risk 로 안내 — 문장을 함께 골랐더라도 안내가 먼저."""
    text = next(c["text"] for c in CASES if c["layer"] == "ai")
    llm = FakeLLM(lambda ctx: LLMSelection(risk="self_harm", selected_quote_id=ctx.candidates[0]["quote_id"], reason="픽!"))
    service = build(tmp_path, llm)
    body = ask(service, text)
    assert body.status == "no_result" and body.quote is None and body.safety_notice is not None
    assert body.reason == SAFETY_REASON and len(llm.calls) == 1


def test_n01_reopening_a_saved_result_keeps_the_help_panel(tmp_path):
    """MySQL 기록에는 위기 표시 칸이 없음 — 같은 대화를 다시 열어도 안내가 빠지지 않아야 함."""
    store = MemoryStore()
    service = build(tmp_path, FakeLLM(lambda ctx: LLMSelection(risk="self_harm", selected_quote_id=None, reason="")), store)
    first = ask(service, "숨 쉬는 것도 지겨워. 공부도 싫어.", conversation_id="conv-0001")
    for rec in store.recommendations.values():  # MySQL 에 남는 칸만 남김
        rec.pop("safety"), rec.pop("block_code")
    again = ask(service, "숨 쉬는 것도 지겨워. 공부도 싫어.", conversation_id="conv-0001")
    assert first.safety_notice and again.reused and again.safety_notice


def test_n01_no_result_for_a_worry_still_gives_the_1388_number(tmp_path):
    service = build(tmp_path, FakeLLM(lambda ctx: LLMSelection(selected_quote_id=None, reason="없음")))
    assert "1388" in (ask(service, "친구랑 싸워서 속상해").reason or "")
    assert "1388" not in (ask(service, "내일 서울 날씨 알려 줘.").reason or "")


# ── N-02 이름 가림 ───────────────────────────────────────────────────
@pytest.mark.parametrize(("text", "hidden"), [
    ("내 친구 이름은 김하늘이고 010-1234-5678이야", ["김하늘", "010-1234-5678"]), ("동생 이름은 지민이야", ["지민"]),
    ("친구 이름이 김민지야", ["김민지"]), ("친구 하늘이가 자꾸 놀려", ["하늘"]), ("김하늘이라는 친구가 있어", ["김하늘"]),
    ("제 이름은 홍길동이에요", ["홍길동"])])
def test_n02_names_are_hidden_before_anything_leaves(text, hidden):
    guard = PIIGuard()
    for masked, _ in (guard.mask(text), guard._regex_mask(text)):  # Presidio 와 대체 구현 모두
        assert not any(word in masked for word in hidden) and "<이름>" in masked


@pytest.mark.parametrize("text", ["이름이 이상해서 놀림받았어", "친구 이름은 비밀이야", "친구 사이가 멀어졌어", "친구 이야기를 했어",
                                  "친구 오해가 풀렸어", "친구 고양이가 귀여워", "이름이 뭐야"])
def test_n02_ordinary_words_stay(text):
    assert PIIGuard().mask(text)[0] == text


# ── N-03 사람이 읽지 않은 문장 ───────────────────────────────────────
def test_n03_only_reviewed_quotes_are_served_by_default(tmp_path):
    store = MemoryStore()
    store.pool_rows = [pool_row("Q10001"), pool_row("Q10002", text="오늘의 너도 충분히 애썼다.", review_status="human_reviewed")]
    assert make_settings().quote_pool == "reviewed"
    service = build(tmp_path, store=store)
    assert "Q10002" in service.quotes and "Q10001" not in service.quotes


def test_n03_story_scenes_are_dropped_even_when_screened_quotes_are_allowed(tmp_path):
    scene = "영채는 더할 수 없이 기뻐하였다."
    assert is_story_scene(scene) and is_story_scene("순이야, 너는 웃는 얼굴이 제일 예쁘다.")
    for keep in ("봄은 언제나 우리 곁에 와 있다.", "잎새에 이는 바람에도 나는 괴로워했다.", "민들레는 밟혀도 다시 핀다."):
        assert not is_story_scene(keep)
    store = MemoryStore()
    store.pool_rows = [pool_row("Q10009", text=scene), pool_row("Q10010", text=scene, review_status="human_reviewed")]
    service = build(tmp_path, store=store, quote_pool="screened")
    assert "Q10009" not in service.quotes and "Q10010" in service.quotes  # 사람이 승인했으면 사람 판단이 우선


# ── N-04 결과 없음 · N-06 말투 ───────────────────────────────────────
@pytest.mark.parametrize("case_id", ["G34", "G35", "G36"])
def test_n04_real_worries_get_a_fitting_quote(client, api_headers, case_id):
    case = GOLDEN[case_id]
    body = client.post("/api/v1/quotes/recommend", json={"summary": case["summary"], "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == "ok" and body["quote"]["quote_id"] in case["relevant_quote_ids"]
    assert body["quote"]["quote_id"] not in case["must_not_return"]


def test_n04_the_prompt_no_longer_gives_up_easily():
    from app.llm.base import SELECT_SYSTEM

    assert "딱 맞지 않아도" in SELECT_SYSTEM and "seen" in SELECT_SYSTEM and "risk" in SELECT_SYSTEM


@pytest.mark.parametrize("case_id", ["G34", "G35", "G36", "G37", "G38"])
def test_n06_heavy_stories_are_told_calmly(case_id):
    text = GOLDEN[case_id]["summary"]
    s = analyze_context(text)
    assert choose_tone(s.topic_hints, s.modes, s.caution_flags, s.crisis, "auto", text) == "calm"


def test_n06_being_the_only_one_with_a_good_score_is_not_bullying():
    assert "BULLYING" not in analyze_context("나만 빼고 다 시험을 잘 봤어").caution_flags


# ── N-07 응답 속도 ───────────────────────────────────────────────────
def test_n07_seen_quotes_are_asked_in_the_same_call(tmp_path):
    """'이번에 본 문장'만 맞아도 AI 를 한 번만 부름(예전에는 두 번 — 가장 느린 8.6초의 원인)."""
    llm = FakeLLM(lambda ctx: LLMSelection(selected_quote_id=next(c["quote_id"] for c in ctx.candidates if c.get("seen")),
                                           reason="시험 얘기 듣고 바로 떠올랐어. 천천히 가도 된다는 문장이야."))
    body = ask(build(tmp_path, llm), "시험 공부가 막막해", recent=["Q024", "Q028", "Q060"])
    assert len(llm.calls) == 1 and body.status == "ok" and body.reason.startswith("아까 본 문장인데")
    fresh = [c for c in llm.calls[0].candidates if not c.get("seen")]
    assert fresh and not {c["quote_id"] for c in fresh} & {"Q024", "Q028", "Q060"}


def test_n07_the_rule_engine_prefers_new_quotes(tmp_path):
    body = ask(build(tmp_path), "시험 공부가 막막해", recent=["Q060"])
    assert body.quote.quote_id != "Q060" and not body.reason.startswith("아까")


def test_n07_candidates_are_sent_without_empty_fields():
    sent = compact_candidates([{"quote_id": "Q001", "text": "가", "caution_note": None, "retrieval_score": 0.1, "seen": False}])
    assert sent == '[{"quote_id":"Q001","text":"가"}]'


class SlowRemote(HashingEmbeddingStrategy):
    """0.3초 걸리는 외부 임베딩 흉내."""

    remote = True

    def embed_query(self, text: str) -> np.ndarray:
        time.sleep(0.3)
        return super().embed_query(text)


def test_n07_waiting_for_the_embedding_does_not_block_other_users(tmp_path):
    service = build(tmp_path, embedder=SlowRemote())

    async def five_users() -> tuple[float, int]:
        ticks = 0
        done = asyncio.Event()

        async def heartbeat() -> None:
            nonlocal ticks
            while not done.is_set():
                ticks += 1
                await asyncio.sleep(0.01)

        beat = asyncio.create_task(heartbeat())
        started = time.perf_counter()
        await asyncio.gather(*(service.recommend(RecommendRequest(summary=f"시험이 걱정돼 {n}"), f"u{n}") for n in range(5)))
        took = time.perf_counter() - started
        done.set()
        await beat
        return took, ticks

    took, ticks = asyncio.run(five_users())
    assert took < 1.2 and ticks > 10  # 막혀 있었다면 5 × 0.3 = 1.5초 이상이고 심장 박동도 거의 멈춤


def test_n07_the_same_question_is_embedded_once():
    embedder = OpenAIEmbeddingStrategy(make_settings(openai_api_key="test-key"))

    class Client:
        calls = 0

        def embed_query(self, _text: str) -> list[float]:
            self.calls += 1
            return [1.0, 0.0]

    embedder._client = Client()
    embedder.embed_query("같은 고민"), embedder.embed_query("같은 고민"), embedder.embed_query("다른 고민")
    assert embedder._client.calls == 2 and all(len(k) == 64 for k in embedder._recent)  # 열쇠는 해시뿐


@pytest.fixture()
def fake_openai():
    """Chat Completions 흉내 서버(받은 service_tier 를 기록)."""
    seen: list[str | None] = []
    state = {"reject_fast": False}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body.get("service_tier"))
            if state["reject_fast"] and body.get("service_tier"):
                code, out = 400, {"error": {"message": "Invalid service_tier argument", "param": "service_tier", "type": "invalid_request_error"}}
            else:
                answer = json.dumps({"risk": "none", "selected_quote_id": "Q001", "reason": "좋아", "used_message_tags": []})
                code, out = 200, {"id": "x", "object": "chat.completion", "created": 1, "model": "gpt-6-luna", "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": answer}}]}
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1", seen, state
    server.shutdown()
    server.server_close()


def _ctx() -> SelectionContext:
    return SelectionContext(summary="시험이 걱정돼", topics=["STUDY"], modes=[], cautions=[], preferred_messages=[],
                            discouraged_messages=[], candidates=[{"quote_id": "Q001", "text": "가", "meaning": "나"}])


@pytest.mark.parametrize(("tier", "expected"), [("fast", ["fast"]), ("auto", [None])])
def test_n07_only_the_selection_call_asks_for_fast_processing(fake_openai, monkeypatch, tier, expected):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    url, seen, _ = fake_openai
    provider = OpenAIProvider(make_settings(openai_api_key="test-key", openai_base_url=url, openai_select_service_tier=tier))
    assert asyncio.run(provider.select_quote(_ctx())).selected_quote_id == "Q001" and seen == expected
    assert provider._llm.service_tier is None  # 그림·대화 호출은 그대로


def test_n07_an_account_without_fast_processing_keeps_working(fake_openai, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    url, seen, state = fake_openai
    state["reject_fast"] = True
    provider = OpenAIProvider(make_settings(openai_api_key="test-key", openai_base_url=url))

    async def twice() -> None:
        for _ in range(2):
            assert (await provider.select_quote(_ctx())).selected_quote_id == "Q001"

    asyncio.run(twice())
    assert seen == ["fast", None, None]  # 한 번 거절되면 다음부터는 바로 일반 처리


# ── N-09 1,000자 초과 ────────────────────────────────────────────────
def test_n09_too_long_text_says_the_limit_without_echoing_it(client, api_headers):
    res = client.post("/api/v1/quotes/recommend", json={"summary": "비밀" * 501, "recent_quote_ids": []}, headers=api_headers)
    assert res.status_code == 422 and "1,000자까지 쓸 수 있어요" in res.json()["detail"] and "비밀" not in res.text
    other = client.post("/api/v1/quotes/recommend", json={"summary": 3}, headers=api_headers)
    assert other.json()["detail"] == "입력값이 올바르지 않습니다."


# ── 「연동 상태」 웹크롤러 '확인 필요' — 원문 대조 ─────────────────────
QUOTES = {q["quote_id"]: q for q in json.loads(
    (Path(__file__).resolve().parents[1] / "data/quotes/quotes.json").read_text(encoding="utf-8"))}
# 위키문헌 쪽에 실제로 찍힌 표기(모두 저작권이 끝난 옛 글의 한 줄)
PRINTED = {
    "하늘과_바람과_별과_시_(1948년)/서시": "그리고 나한테 주어진 길을 걸어가야겠다.",
    "하늘과_바람과_별과_시_(1955년)/바람이_불어": "바람이 부는데 내 괴로움에는 理由가 없다.",
    "반디불": "가자 가자 가자 숲으로 가자 달조각을 주으려 숲으로 가자.",
    "論語/學而第一": "子曰：「學而時習之，不亦說乎？有朋自遠方來，不亦樂乎？人不知而不慍，不亦君子乎？」",
    "道德經_(王弼本)": "合抱之木，生於毫末；九層之臺，起於累土；千里之行，始於足下。大器晚成，",
    "莊子/人間世": "人皆知有用之用，而莫知无用之用也。",
}


class Pages:
    """주소 → 쪽 본문(없으면 네트워크 오류 흉내)."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self.asked: list[str] = []
        self.extra = extra or {}

    def fetch(self, url: str) -> str:
        self.asked.append(url)
        if url in self.extra:
            return self.extra[url]
        title = unquote(url).split("/wiki/")[-1]
        if title not in PRINTED:
            raise ConnectionError(title)
        return f"<html><body><p>{PRINTED[title]}</p></body></html>"


def test_sources_are_checked_on_pages_that_allow_it():
    ids = ["Q001", "Q005", "Q007", "Q014", "Q015", "Q028", "Q029", "Q032", "Q033"]
    pages = Pages()
    results = verify([QUOTES[i] for i in ids], pages, pages=load_pages())  # type: ignore[arg-type]
    assert {r["quote_id"]: r["status"] for r in results} == dict.fromkeys(ids, "verified")
    assert not any("ctext.org" in u for u in pages.asked)  # 자동 접속을 금지한 곳은 아예 부르지 않음
    assert len(pages.asked) == len(set(pages.asked))  # 같은 쪽은 한 번만


def test_no_quote_is_left_on_the_site_that_bans_robots():
    mapped = load_pages()
    assert all(qid in mapped for qid, q in QUOTES.items() if "ctext.org" in (q.get("source_url") or ""))
    config = (Path(__file__).resolve().parents[1] / "crawler/sources.yaml").read_text(encoding="utf-8")
    assert "  - ctext.org" not in config and "https://ctext.org" not in config


def test_old_spelling_notes_do_not_hide_a_different_sentence():
    """as_printed(옛 표기)는 우리 문장과 같은 문장이어야 함 — 다른 글을 적어 '일치'로 만들 수 없게."""
    from rapidfuzz import fuzz

    for qid, page in load_pages().items():
        if page.get("as_printed"):
            assert fuzz.ratio(QUOTES[qid]["text"].replace("\n", " "), page["as_printed"]) >= 75, qid


def test_a_robot_check_page_is_not_a_mismatch():
    wall = "<html><body>Checking the security of your connection… robots and scrapers</body></html>"
    assert is_bot_wall(wall) and not is_bot_wall("<p>" + "본문 " * 2000 + "captcha</p>")
    quote = {**QUOTES["Q040"], "source_url": "https://example.org/page"}
    result = verify([quote], Pages({"https://example.org/page": wall}))[0]  # type: ignore[arg-type]
    assert result["status"] == "unreachable"


def test_a_line_split_by_the_speaker_still_matches():
    needle = QUOTES["Q044"]["original_text"]
    assert match_score(needle, '"Dear old world," she murmured, "you are very lovely, and I am glad to be alive in you."') >= 90
    assert match_score(needle, "Dear old world. A long day passed, and many other things happened in the town before they "
                               "said you are very lovely, and I am glad to be alive in you.") < 90


def test_the_status_line_names_what_to_check():
    assert _source_match({"verified": 48, "no_source": 17})[0] == "ok"
    status, text = _source_match({"verified": 47, "mismatch": 1, "no_source": 17}, [{"quote_id": "Q044", "status": "mismatch"}])
    assert status == "warn" and "Q044(불일치)" in text and "판본 지정 전 17" in text


# ── F-05 비어 있는 시집 ──────────────────────────────────────────────
def test_f05_a_curated_source_that_gave_no_sentence_is_tried_again():
    now = datetime(2026, 12, 25, 1, 0, tzinfo=timezone.utc)
    old = now - timedelta(days=7)
    planner = CrawlPlanner(["poems", "anne"], 2, None, recrawl_completed=False)
    states = {"poems": SourceState("poems", "ok", 0, old, old, None, last_candidates=0),
              "anne": SourceState("anne", "ok", 0, old, old, None, last_candidates=12),
              "auto_kr_1": SourceState("auto_kr_1", "ok", 0, old, old, None, last_candidates=0)}
    assert planner.due_sources(now, states) == ["poems"]
    assert planner.due_sources(now, states, ["auto_kr_1"]) == []  # 자동 발견 쪽은 그대로(이미 '본문 없음'으로 끝남)
    states["poems"].last_attempt_at = now - timedelta(days=1)
    assert planner.due_sources(now, states) == []  # 매일 다시 받지는 않음


# ── F-03 예전에 저장한 제목 · 학교폭력 정보 순서 ──────────────────────
def test_f03_old_rows_get_a_readable_title_when_shown():
    from types import SimpleNamespace

    from app.public_data.dashboard import PublicDataDashboard

    payload = {"category": "MaskMAnswerLawName", "법령명": "학교폭력예방 및 대책에 관한 법률"}
    row = {"item_id": 7, "source": "easylaw_search", "title": "MaskMAnswerLawName", "subtitle": None}
    pool = SimpleNamespace(fetch_all=lambda sql, args: [{"item_id": 7, "payload": json.dumps(payload, ensure_ascii=False)}])
    PublicDataDashboard(pool, timezone.utc)._fresh_titles([row])  # type: ignore[arg-type]
    assert "MaskM" not in row["title"] and "학교폭력예방" in row["title"]


def test_school_violence_card_shows_guidance_before_court_cases():
    from app.public_data.references import plans_for_recommendation

    plan = next(p for p in plans_for_recommendation({"status": "ok"}, None, analyze_context("친구들이 놀렸어")) if p.key == "bullying_law")
    court, guide = {"qstnTtl": "전원재판부 2012헌마630 학교폭력 관련 결정"}, {"csmTtl": "학교폭력 신고와 상담"}
    assert plan.select([court, guide]) == [guide] and plan.select([court]) == [court]


# ── 보고서 §8 '확인하지 못한 것' — 일반 계정이 운영 API 를 직접 부를 때 ──
@pytest.mark.parametrize("path", ["/api/v1/integrations/status", "/api/v1/crawler/dashboard", "/api/v1/crawler/posts",
                                  "/api/v1/public-data/dashboard", "/api/v1/public-data/items"])
def test_ordinary_accounts_cannot_call_ops_apis(client, app, monkeypatch, path):
    from app.core.security import create_access_token

    settings = app.state.settings
    monkeypatch.setattr(settings, "env", "production")
    monkeypatch.setattr(settings, "ops_usernames", "ops")

    def call(user: str) -> int:
        return client.get(path, headers={"Authorization": f"Bearer {create_access_token(user, settings)}"}).status_code

    assert call("demo") == 403 and call("ops") != 403
