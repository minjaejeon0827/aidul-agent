"""E2E 2차 테스트(2026-12-18, GCP Cloud Run) 결함 회귀 테스트 — 2026-12-22.

보고서 ID 와 같은 이름으로 묶었습니다(docs/E2E_ROUND2_FIXES.md 의 'F-번호 → 조치 → 시험' 표와 짝).
새 기능은 넣지 않고, 이미 있던 기능이 보고서대로 동작하는지만 확인합니다.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.graphs.common import EventBus
from app.graphs.drawing_graph import DrawingGraphBuilder
from app.graphs.reference_graph import card_of
from app.guards.factory import GuardFactory
from app.llm.base import GuessContext, LLMProvider
from app.llm.offline_provider import OfflineProvider
from app.llm.vision_features import DrawingFeatures, _plain_color_clue
from app.public_data import catalog
from app.public_data.dashboard import fold_period
from app.public_data.references import RefPlan, plans_for_recommendation
from app.rag.context import analyze_context
from app.schemas.drawing import LLMGuess
from app.services.drawing_phrases import SAFETY_REPLY
from app.services.drawing_service import _drop_repeated_interjection
from app.services.integration_check import _source_match
from crawler.run_crawl import _with_subpages, subpage_links
from crawler.signals import CrawlStopped
from crawler.verify_sources import match_score, verification_url
from tests.conftest import make_settings

# frontend/src/labels.ts 의 EXAMPLES 와 같은 문장(화면 '예시 상황으로 해 보기')
SCREEN_EXAMPLES = {
    "노력했지만 실망": ("기말고사를 정말 열심히 준비했는데 성적이 기대만큼 안 나와서 실망했다고 함.", "ok"),
    "시작이 망설여짐": ("수행평가가 세 개나 겹쳐서 어디서부터 해야 할지 몰라 며칠째 미루고 있다고 함. 작게라도 시작할 방법을 원함.", "ok"),
    "조언보다 위로": ("요즘 공부가 너무 힘든데 조언은 듣고 싶지 않고 그냥 위로받고 싶다고 함.", "ok"),
    "진로와 가족": ("하고 싶은 게 없어서 진로가 막막한데 부모님은 자꾸 정해 주려고 해서 답답하다고 함.", "ok"),
    "범위 밖 질문": ("내일 서울 날씨 알려 줘.", "no_result"),
}


# ── F-01 '조언보다 위로' 결과 없음 ───────────────────────────────────
@pytest.mark.parametrize("title", list(SCREEN_EXAMPLES))
def test_f01_every_screen_example_gets_its_expected_status(client, api_headers, title):
    summary, expected = SCREEN_EXAMPLES[title]
    body = client.post("/api/v1/quotes/recommend", json={"summary": summary, "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == expected, (title, body.get("reason"))


def test_f01_comfort_request_is_read_as_comfort_and_skips_the_lecturing_quote(client, api_headers):
    summary = SCREEN_EXAMPLES["조언보다 위로"][0]
    assert "COMFORT_ONLY" in analyze_context(summary).modes  # 붙여 쓴 '위로받고'·'듣고 싶지 않'
    for topics in (None, ["EMOTION"]):  # 보고서: '감정' 주제를 더하면 Q022(훈계처럼 읽힘)가 나왔음
        body = client.post("/api/v1/quotes/recommend", json={"summary": summary, "recent_quote_ids": [],
                                                             "topic_tags": topics}, headers=api_headers).json()
        assert body["status"] == "ok" and body["quote"]["quote_id"] != "Q022"


# ── F-02 원문 대조 일치 0건인데 '정상' ─────────────────────────────────
def test_f02_match_rate_drives_the_status_not_just_the_run():
    status, text = _source_match({"no_source": 24, "mismatch": 41})
    assert status == "warn" and "일치율 0/41" in text and "불일치 41" in text
    assert _source_match({"no_source": 24, "verified": 41})[0] == "ok"  # 출처 주소 없음(속담 등)은 주의가 아님
    assert _source_match({})[0] == "off"


def test_f02_spacing_punctuation_variants_and_ebook_pages_no_longer_mismatch():
    assert match_score("學而時習之 不亦說乎", "<p>子曰：「學而時習之，不亦說乎？」</p>") >= 90
    assert match_score("德不孤 必有隣", "<td>子曰：「德不孤，必有鄰。」</td>") >= 90  # 이체자
    assert match_score("Our doubts are traitors, / And make us lose", "Our doubts are traitors,\nAnd make us lose") >= 90
    assert match_score("Slow but steady wins the race.", "<p>totally different</p>") < 90
    assert verification_url("https://www.gutenberg.org/ebooks/45") == "https://www.gutenberg.org/cache/epub/45/pg45.txt"
    assert verification_url("https://ctext.org/analects/xue-er") == "https://ctext.org/analects/xue-er"


# ── F-03 법령 카드 제목에 내부 이름 ────────────────────────────────────
def test_f03_internal_group_name_never_becomes_a_title():
    row = {"category": "MaskMAnswerLawName", "lawNm": "학교폭력예방및대책에관한법률", "ctgry": "어린이"}
    title, subtitle, _ = catalog.describe("easylaw_search", row)
    assert "MaskMAnswerLawName" not in title and "MaskMAnswerLawName" not in subtitle
    assert title.startswith("백문백답 관련 법령")
    assert not catalog.has_title("easylaw_search", row)
    assert catalog.has_title("easylaw_search", {"category": "SearchLifeArea", "csmTtl": "학교폭력"})


def test_f03_bullying_card_picks_only_rows_with_a_readable_title():
    plan = next(p for p in plans_for_recommendation({"status": "ok"}, None, analyze_context("친구들이 놀렸어"))
                if p.key == "bullying_law")
    rows = [{"category": "MaskMAnswerLawName", "lawNm": "법"}] * 3 + [{"category": "SearchLifeArea", "csmTtl": "학교폭력"}]
    assert [r.get("csmTtl") for r in plan.select(rows)] == ["학교폭력"]


# ── F-04 그림 놀이 엉뚱한 추측 ─────────────────────────────────────────
def _guess(hints: list[str], prev: list[str], feats: DrawingFeatures) -> LLMGuess:
    ctx = GuessContext(image_png=b"", round=2, max_rounds=3, hints=hints, features=feats, previous_subjects=prev)
    return asyncio.run(OfflineProvider().guess_drawing(ctx))


def test_f04_confirmed_subject_is_kept_when_the_child_asks_what_it_is_doing():
    one_color = DrawingFeatures(clues=["까만 선으로 그린 모양"], scenes=["재미있는 장면"], generic=True)
    out = _guess(["고래는 맞아! 고래가 지금 뭐 하고 있게?"], ["고래"], one_color)
    assert out.guess.startswith("고래가") and "친구들" not in out.guess and "여러 가지 색" not in out.guess


def test_f04_insect_hint_guesses_an_insect_not_an_abstract_noun():
    out = _guess(["힘이 세고 뿔이 있는 곤충들이야"], ["무지개 아래 작은 벌레들"],
                 DrawingFeatures(clues=["초록 풀밭"], scenes=["공원"], total={"brown": 0.3, "white": 0.5}))
    assert "힘 그림" not in out.guess and ("곤충" in out.guess or "장수풍뎅이" in out.guess)


def test_f04_one_color_drawing_is_not_called_colorful():
    assert _plain_color_clue(DrawingFeatures(total={"white": 0.9, "dark": 0.1})) == "까만 선으로 그린 모양"
    assert _plain_color_clue(DrawingFeatures(total={"red": 0.2, "blue": 0.2, "green": 0.2})) == "여러 가지 색"


class SameSubjectLLM(LLMProvider):
    """아이가 맞다고 한 대상(고래)을 그대로 두고 활동을 추측하는 LLM."""

    name = "same-subject"

    async def select_quote(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def guess_drawing(self, ctx: GuessContext) -> LLMGuess:
        return LLMGuess(guess="고래가 쿨쿨 자는 걸까?", subject="고래", ack="아~ 고래구나!")

    async def connect_answer(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def reflect_reply(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError


def test_f04_same_subject_confirmed_by_the_child_is_not_rejected_as_a_repeat():
    graph = DrawingGraphBuilder(GuardFactory(make_settings()).drawing_hint_chain(), SameSubjectLLM(), EventBus()).build()
    state = asyncio.run(graph.ainvoke({"intent": "guess", "round": 2, "max_rounds": 3, "image_png": b"x",
                                       "child_text": "고래는 맞아! 고래가 지금 뭐 하고 있게?", "previous_guesses": ["고래일까?"],
                                       "previous_subjects": ["고래"], "hints": [], "attempts": 0}))
    assert state["engine"] == "same-subject" and state["guess"] == "고래가 쿨쿨 자는 걸까?"


def test_f04_fallback_is_recorded_as_a_guard_event_with_the_reason_only():
    class Broken(SameSubjectLLM):
        name = "broken"

        async def guess_drawing(self, ctx):
            raise TimeoutError

    events, seen = EventBus(), []
    events.subscribe("guard", seen.append)
    graph = DrawingGraphBuilder(GuardFactory(make_settings()).drawing_hint_chain(), Broken(), events).build()
    asyncio.run(graph.ainvoke({"intent": "guess", "round": 1, "max_rounds": 3, "image_png": b"x",
                               "previous_guesses": [], "hints": [], "attempts": 0}))
    assert any(e["guard"] == "guess_fallback" and e["category"] == "LLM_ERROR:TimeoutError" for e in seen)


def test_f12_interjection_is_not_doubled():
    assert _drop_repeated_interjection("아~ 그렇구나!", "아~ 숲에서 노는 걸까?") == "숲에서 노는 걸까?"
    assert _drop_repeated_interjection("음~ 다시 잘 볼게!", "아~ 바다일까?") == "아~ 바다일까?"


# ── F-05 문장 0개인데 '수집 완료' ──────────────────────────────────────
INDEX = """<div class="mw-parser-output"><p>시집 소개</p><ul>
<li><a href="/wiki/%EC%A7%84%EB%8B%AC%EB%9E%98%EA%BD%83_(%EC%8B%9C%EC%A7%91)/%EB%A8%BC_%ED%9B%84%EC%9D%BC">먼 후일</a></li>
<li><a href="/wiki/진달래꽃_(시집)/산유화#a">산유화</a></li>
<li><a href="/wiki/진달래꽃_(시집)/산유화">산유화(중복)</a></li>
<li><a href="/wiki/저자:김소월">저자</a></li><li><a href="https://example.org/진달래꽃_(시집)/x">외부</a></li>
<li><a href="/w/index.php?title=진달래꽃_(시집)/x&action=edit">편집</a></li></ul></div>"""


def test_f05_only_subpages_of_the_same_collection_are_followed():
    links = subpage_links(INDEX, "https://ko.wikisource.org/wiki/진달래꽃_(시집)", limit=30)
    assert len(links) == 2 and all("/wiki/" in u and "#" not in u for u in links)
    assert subpage_links(INDEX, "https://ko.wikisource.org/wiki/진달래꽃_(시집)", limit=1)[:1] == links[:1]


class FakeFetcher:
    def __init__(self, pages: dict[str, str], stop_on: str | None = None) -> None:
        self.pages, self.stop_on, self.seen = pages, stop_on, []

    def fetch(self, url: str) -> str:
        self.seen.append(url)
        if url == self.stop_on:
            raise CrawlStopped()
        return self.pages.get(url, "<div class='mw-parser-output'><p>먼 훗날 당신이 찾으시면 그때에 내 말이 잊었노라</p></div>")


def test_f05_subpage_paragraphs_replace_the_empty_index_and_stop_signal_propagates():
    src = {"id": "w", "url": "https://ko.wikisource.org/wiki/진달래꽃_(시집)"}
    report = {"fetchers": {"static": {"pages": 0}}}
    out = _with_subpages(FakeFetcher({}), INDEX, src, "div.mw-parser-output p", 30, ["시집 소개"], report, "static")
    assert out and all("먼 훗날" in p for p in out) and src["_subpages"] == 2 and report["fetchers"]["static"]["pages"] == 2
    links = subpage_links(INDEX, src["url"], 30)
    with pytest.raises(CrawlStopped):
        _with_subpages(FakeFetcher({}, stop_on=links[0]), INDEX, dict(src), "p", 30, [], report, "static")


# ── F-07 받은 항목의 행방(624건) ─────────────────────────────────────
def test_f07_received_items_always_add_up():
    rows = [{"source": "youth_center", "caller": "integration", "status": "success", "reason": None, "response_format": "json",
             "n": 18, "stale_n": 0, "items": 600, "new_items": 0, "changed_items": 0, "dup_items": 0},
            {"source": "careernet", "caller": "reference", "status": "success", "reason": None, "response_format": "json",
             "n": 5, "stale_n": 0, "items": 151, "new_items": 127, "changed_items": 0, "dup_items": 0}]
    day = datetime(2026, 12, 18, tzinfo=timezone.utc).date()
    out = fold_period("day", day, day, day + timedelta(days=1), rows)
    assert out["items"] == out["new_items"] + out["changed_items"] + out["dup_items"] + out["unstored_items"] == 751
    callers = {c["caller"]: c for c in out["callers"]}
    assert callers["integration"]["unstored"] == 600 and callers["reference"]["unstored"] == 24


# ── F-10·F-12 전화번호·중복 ─────────────────────────────────────────
def test_f10_center_card_writes_the_number_in_the_sentence():
    plan = next(p for p in plans_for_recommendation({"status": "ok"}, None, analyze_context("혼자서 너무 외로워"))
                if p.key == "youth_center")
    assert "위 전화" not in plan.description and "1388" in plan.description and "24시간" in plan.description


def test_f12_center_rows_show_address_and_phone():
    _, subtitle, _ = catalog.describe("youth_center", {"cnterNm": "서울센터", "ctpvNm": "서울특별시", "sggNm": "중구",
                                                       "addr": "서울 중구 어딘가 1", "telno": "02-2285-1318"})
    assert "전화 02-2285-1318" in subtitle and "서울 중구 어딘가 1" in subtitle


def test_f12_same_test_is_shown_once():
    plan = RefPlan("career_tests", "진로심리검사", "설명", "careernet")
    card = card_of(plan, "careernet", [{"name": "직업흥미검사(H)"}, {"name": "직업흥미검사(H)"}, {"name": "직업가치관검사"}],
                   as_of=None, stale=False)
    assert [r["title"] for r in card["items"]] == ["직업흥미검사(H)", "직업가치관검사"]


# ── F-13 아동 보호 안내 ────────────────────────────────────────────
def test_f13_child_safety_reply_names_112_and_lets_the_child_call():
    assert "112" in SAFETY_REPLY and "1388" in SAFETY_REPLY and "보호자 분은" not in SAFETY_REPLY
