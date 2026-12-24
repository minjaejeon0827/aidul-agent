"""수집 문장 활용(2026-12-20) — error.png 재현·맥락 규칙·다시 보기·수집 문장 묶음·활용 기록·결과 없음 기록.

error.png: "친구가 나보고 뚱뚱하다고 놀렸어" + 이번에 본 문장 Q025·Q035 → "꼭 맞는 문장을 찾지 못했어요"(no_result).
원인: ① '뚱뚱'이 외모(SELF) 주제로, '놀렸어'가 따돌림(BULLYING) 주의로 잡히지 않음 → 피해 학생에게 탓·인내를 요구하는
Q023·Q063 이 후보에 남아 LLM 이 '맞는 문장 없음'을 고름 ② 외모 문장이 Q035 하나뿐(65건 중) ③ 이번에 본 문장은 무조건 뺌.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db.store import MemoryStore
from app.graphs.common import EventBus
from app.guards.factory import GuardFactory
from app.llm.offline_provider import OfflineProvider
from app.rag.context import analyze_context
from app.rag.embeddings import create_embedding_strategy
from app.schemas.quotes import RecommendRequest
from app.services.quote_service import QuoteService
from tests.conftest import make_settings

ERROR_PNG = "친구가 나보고 뚱뚱하다고 놀렸어"
UNSAFE_FOR_BULLYING = {"Q023", "Q063"}  # 피해 학생에게 탓('남에게 하지 말라')·인내('비 온 뒤 땅이 굳는다')로 들림


def pool_row(qid: str = "Q10001", text: str = "남이 뭐라 해도 너는 너대로 충분히 고운 사람이다.", **over) -> dict:
    """수집 문장 한 행(quote_pool.load_pool_rows 와 같은 모양)."""
    row = {"quote_id": qid, "text": text, "original_text": None, "original_language": "ko", "author": "수집 작가",
           "author_death_year": 1940, "work_title": "수집 작품", "source_type": "문학",
           "source_detail": "위키문헌 원문 · 웹크롤러 수집 · AI 1차 선별(사람 검토 전)",
           "source_url": "https://ko.wikisource.org/wiki/example", "translator": None, "translation_type": "none",
           "meaning": "다른 사람의 말보다 나 자신의 가치를 믿으라는 말.",
           "suitable_situations": ["외모로 놀림받아 속상할 때", "친구가 내 몸을 두고 놀릴 때"],
           "caution_note": None, "difficulty": "easy", "rights_basis": "저작자 사망 1940 — 보호기간 만료",
           "usage_status": "pd_expired_candidate", "review_status": "ai_screened", "servable": True,
           "collected_at": "2026-12-20", "topic_tags": ["SELF", "FRIEND"], "message_tags": ["SELF_ACCEPT", "COMFORT"],
           "caution_tags": [], "page_id": 41}
    row.update(over)
    return row


def service(tmp_path: Path, store: MemoryStore | None = None, **over) -> QuoteService:
    """오프라인(규칙 선택·해시 임베딩) QuoteService."""
    settings = make_settings(index_dir=tmp_path / "index", **over)
    return QuoteService(settings, store or MemoryStore(), OfflineProvider(), create_embedding_strategy(settings),
                        GuardFactory(settings), EventBus())


async def ask(qs: QuoteService, summary: str, recent: list[str] | None = None):
    """추천 1회."""
    return await qs.recommend(RecommendRequest(summary=summary, recent_quote_ids=recent or []), "req-test")


# ── CASE 3: 맥락 규칙 ──
def test_error_png_input_is_now_read_as_appearance_teasing():
    signals = analyze_context(ERROR_PNG)
    assert {"FRIEND", "SELF"} <= set(signals.topic_hints)
    assert "BULLYING" in signals.caution_flags and "BULLYING" in signals.excluded_cautions


@pytest.mark.parametrize("text", ["어제 친구랑 놀았어", "놀이터에서 친구를 만났어", "주말에 놀려고 했는데 비가 와서 속상해"])
def test_playing_is_not_mistaken_for_teasing(text):
    """근접 오탐: '놀다'(놀았어·놀이터·놀려고)는 따돌림이 아님."""
    assert "BULLYING" not in analyze_context(text).caution_flags


@pytest.mark.parametrize("text", ["반 애들이 내 별명으로 불러서 싫어", "친구들이 나를 비웃어", "애들이 자꾸 놀려서 학교 가기 싫어"])
def test_other_teasing_words_are_caught(text):
    assert "BULLYING" in analyze_context(text).caution_flags


# ── error.png 재현(quotes.json 만 — 수집 문장 없음) ──
def test_error_png_case_gets_a_safe_quote_instead_of_no_result(tmp_path):
    qs = service(tmp_path, quote_pool="off")
    body = asyncio.run(ask(qs, ERROR_PNG, ["Q025", "Q035"]))
    assert body.status == "ok", body.reason
    assert body.quote.quote_id not in UNSAFE_FOR_BULLYING
    assert body.quote.quote_id not in {"Q025", "Q035"} or body.reason.startswith("아까 본 문장")


def test_unsafe_quotes_are_never_offered_for_teasing(tmp_path):
    qs = service(tmp_path, quote_pool="off")
    seen: list[str] = []
    for _ in range(6):
        body = asyncio.run(ask(qs, ERROR_PNG, seen))
        if body.status != "ok":
            break
        assert body.quote.quote_id not in UNSAFE_FOR_BULLYING
        seen.insert(0, body.quote.quote_id)


def _all_retrieved(qs: QuoteService, summary: str) -> list[str]:
    """그 고민으로 검색되는 문장 전부(안전 규칙 통과분) — '모두 이미 봄' 상황을 만들기 위해."""
    signals = analyze_context(summary)
    hits = qs.retriever.retrieve(summary, signals, k=qs.settings.retrieval_top_k)
    excluded = set(signals.excluded_cautions)
    return [h.quote_id for h in hits if not excluded & set(qs.quotes[h.quote_id].caution_tags)]


def test_when_only_seen_quotes_fit_the_oldest_one_comes_back_honestly(tmp_path):
    """맞는 문장이 이번에 본 문장뿐이면 결과 없음 대신 '아까 본 문장인데…'으로 다시 보여 줌(가장 오래전에 본 것부터)."""
    qs = service(tmp_path, quote_pool="off")
    seen = _all_retrieved(qs, ERROR_PNG)  # 화면 순서: 최근 본 것이 앞
    body = asyncio.run(ask(qs, ERROR_PNG, seen))
    assert body.status == "ok" and body.reason.startswith("아까 본 문장인데")
    assert body.quote.quote_id in seen[-3:]  # 가장 오래전에 본 3개 중에서
    assert body.quote.quote_id not in UNSAFE_FOR_BULLYING  # 안전 규칙은 다시 보기에도 같음
    off = service(tmp_path, quote_pool="off", quote_recent_fallback=False)
    assert asyncio.run(ask(off, ERROR_PNG, seen)).status == "no_result"  # 끄면 예전 동작


def test_crisis_still_returns_help_not_a_quote(tmp_path):
    qs = service(tmp_path, quote_pool="off")
    body = asyncio.run(ask(qs, "친구들이 놀려서 죽고 싶어", []))
    assert body.status == "no_result" and body.safety_notice is not None and body.quote is None


# ── CASE 1: 수집 문장 묶음 ──
def test_screened_crawl_quotes_join_the_pool_and_are_recommended(tmp_path):
    store = MemoryStore()
    store.pool_rows = [pool_row()]
    qs = service(tmp_path, store, quote_pool="screened")
    assert "Q10001" in qs.quotes and qs.pool_info["size"] == 1
    body = asyncio.run(ask(qs, ERROR_PNG, ["Q025", "Q035"]))
    assert body.status == "ok"
    if body.quote.quote_id == "Q10001":
        assert "AI 1차 선별(사람 검토 전)" in body.quote.source  # 사람 검토 전임을 출처에 밝힘
        assert body.quote.text == pool_row()["text"]  # 원문 그대로


def test_pool_off_or_reviewed_only_keeps_ai_screened_quotes_out(tmp_path):
    store = MemoryStore()
    store.pool_rows = [pool_row()]
    assert "Q10001" not in service(tmp_path, store, quote_pool="off").quotes
    assert "Q10001" not in service(tmp_path, store, quote_pool="reviewed").quotes
    store.pool_rows = [pool_row(review_status="human_reviewed")]
    assert "Q10001" in service(tmp_path, store, quote_pool="reviewed").quotes


def test_invalid_pool_rows_are_skipped_not_fatal(tmp_path):
    store = MemoryStore()
    store.pool_rows = [pool_row("Q10001", topic_tags=[]), pool_row("Q10002", usage_status="weird"), pool_row("Q10003")]
    qs = service(tmp_path, store, quote_pool="screened")
    assert "Q10001" not in qs.quotes and "Q10002" not in qs.quotes and "Q10003" in qs.quotes


def test_refresh_swaps_in_new_quotes_without_rebuilding_unchanged_vectors(tmp_path, caplog):
    store = MemoryStore()
    qs = service(tmp_path, store, quote_pool="screened")
    assert qs.pool_info["size"] == 0
    store.pool_rows = [pool_row(), pool_row("Q10002", "오늘 하루도 너는 네 걸음으로 걸으면 된다.")]
    caplog.set_level("INFO")
    assert asyncio.run(qs.refresh_pool()) is True
    assert {"Q10001", "Q10002"} <= set(qs.quotes) and qs.pool_info["size"] == 2
    assert any("새로 임베딩 2건" in r.getMessage() for r in caplog.records)  # 65건은 재사용
    assert asyncio.run(qs.refresh_pool()) is False  # 버전이 같으면 다시 만들지 않음


def test_answer_records_data_usage_and_no_result_records_only_codes(tmp_path):
    store = MemoryStore()
    store.pool_rows = [pool_row()]
    qs = service(tmp_path, store, quote_pool="screened")

    async def scenario():
        bodies = []
        seen: list[str] = []
        for _ in range(4):
            body = await ask(qs, ERROR_PNG, seen)
            bodies.append(body)
            if body.quote:
                seen.insert(0, body.quote.quote_id)
        await asyncio.gather(*list(qs._tasks))  # 뒤 작업 끝까지
        return bodies, seen

    _bodies, seen = asyncio.run(scenario())
    if "Q10001" in seen:
        assert ("crawl_page", 41, "quote_answer") in store.usage
    for gap in store.gaps:
        assert set(gap) == {"kind", "topics", "modes", "cautions", "candidates"}  # 학생 글·요약 없음
        assert ERROR_PNG not in str(gap)
