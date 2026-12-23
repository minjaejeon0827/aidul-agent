"""'이 문장을 고른 이유' 말투 — 또래 친구 반말(발랄·차분), 2026-12-22 · 2026-12-23 개정.

확인하는 것:
    - 말투·연출은 코드가 맥락 신호로 정한다(시험 실망·시작 망설임·수학여행 = 발랄, 놀림·상실·위로만 원함 = 차분).
    - 두 말투 모두 반말이고, 어느 말투든 화면 문장(원문)은 저장 원문 그대로다(제안서 §1 — 원문을 고쳐 쓰지 않음).
    - 출력 가드가 존댓말·훈계 투·결과 장담·유행어 수·이모지 수·웃음 표시·원문 비틀기를 막는다.
    - LLM 이 기준을 어기면 다시 고르고, 그래도 어기면 말투 정책의 대체 문장을 쓴다.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.graphs.common import EventBus
from app.graphs.quote_graph import QuoteGraphBuilder
from app.guards.output_guard import validate_reason
from app.llm.base import SELECT_SYSTEM, LLMProvider, SelectionContext, select_prompt
from app.llm.tone import (
    ANGLE_LABELS,
    CALM,
    HOOK_WORDS,
    PLAYFUL,
    check_reason_tone,
    choose_angle,
    choose_tone,
    hook_of,
    policy_of,
    rewrites_quote,
)
from app.rag.context import analyze_context
from app.schemas.quotes import LLMSelection

ROOT = Path(__file__).resolve().parents[1]
QUOTES = json.loads((ROOT / "data/quotes/quotes.json").read_text(encoding="utf-8"))
STORED = {q["quote_id"]: q["text"] for q in QUOTES}
RED_BOX = "친구가 나보고 못생겼다고 놀렸어."
EXAM = "기말고사를 정말 열심히 준비했는데 성적이 기대만큼 안 나와서 실망했다고 함."
TRIP = "학교에서 제주도로 수학 여행 가는데, 뭐하고 지내는게 재미있을까?"
START = "수행평가가 세 개나 겹쳐서 어디서부터 해야 할지 몰라 며칠째 미루고 있다고 함. 작게라도 시작할 방법을 원함."


def _tone(text: str, setting: str = "auto") -> str:
    s = analyze_context(text)
    return choose_tone(s.topic_hints, s.modes, s.caution_flags, s.crisis, setting, text=text)


def _angle(text: str) -> str:
    s = analyze_context(text)
    return choose_angle(_tone(text), s.topic_hints, s.modes, s.caution_flags)


# ── 말투·연출 결정(코드) ─────────────────────────────────────────
@pytest.mark.parametrize("text", [
    RED_BOX,  # 놀림 + 외모
    "인스타에서 다른 애들 사진을 보면 내 외모가 초라해 보인다고 함.",  # 놀림이 없어도 몸·생김새 이야기
    "요즘 공부가 너무 힘든데 조언은 듣고 싶지 않고 그냥 위로받고 싶다고 함.",
    "키우던 강아지가 무지개다리를 건너서 너무 슬프다고 함.",
    "어제 엄마랑 크게 싸웠는데 엄마가 내 마음을 몰라주는 것 같다고 함.",
    "새 학기에 반 친구들 무리에 끼지 못해 혼자인 것 같다고 함.",
    "요즘 너무 지쳐서 아무것도 하기 싫다고 함.",
    "부모님이 이혼하는 게 나 때문인 것 같다고 함.",  # 자책이라도 공부 이야기가 아니면 차분
    "성적이 떨어져서 부모님께 혼날까 봐 걱정된다고 함.",  # 가족이 얽힌 걱정
])
def test_heavy_contexts_stay_calm(text):
    assert _tone(text) == "calm" and _angle(text) == "comfort"


@pytest.mark.parametrize(("text", "angle"), [
    (EXAM, "pump"),  # before_prompt_tuning.png 의 이야기 — 예전에는 차분이었음
    (START, "clear"),
    (TRIP, "pick"),  # after_prompt_tuning.png 의 이야기
    ("나는 잘하는 게 하나도 없는 것 같다고 함. 내 장점을 찾고 싶다고 말함.", "pump"),
    ("시험을 볼 때마다 나는 왜 이럴까 한심하다고 함.", "pump"),
    ("고2인데 하고 싶은 게 없어서 미래가 막막하다고 함. 다들 꿈이 있는 것 같아 불안하다고 말함.", "clear"),
    ("친구에게 서운한 말을 했는데 사과하고 싶다고 함.", "ally"),
    ("주말에 쉬면 불안하고 죄책감이 든다고 함. 쉬어도 괜찮은지 묻고 있음.", "clear"),
])
def test_everyday_worries_get_the_high_tension_peer_tone(text, angle):
    assert _tone(text) == "playful" and _angle(text) == angle


def test_the_switch_and_crisis_turn_the_tension_down():
    assert _tone(EXAM, setting="calm") == "calm"  # QUOTE_REASON_TONE=calm — 다시 빌드하지 않고 끄기
    assert choose_tone(["STUDY"], [], [], crisis=["SELF_HARM"]) == "calm"
    assert choose_angle("calm", ["STUDY"], ["START"], []) == "comfort"


# ── 출력 검사 ──────────────────────────────────────────────────
@pytest.mark.parametrize("text", [
    "제주 수학여행에선 바깥 풍경을 즐기며 잠깐 일상에서 벗어나는 재미도 있겠어요.",  # after_prompt_tuning.png
    "지금까지의 노력이 작아 보이더라도 성장의 바탕이 될 수 있다는 의미가 맞닿아 있습니다.",  # before_prompt_tuning.png
    "시작 버튼부터 무겁죠. 작게 쪼개도 돼!",
    "마음이 무거울 수 있어요 🙂",
])
def test_polite_speech_is_rejected_in_both_tones(text):
    for tone in ("playful", "calm"):
        report = check_reason_tone(text, tone)
        assert not report.ok and "POLITE" in report.violations


@pytest.mark.parametrize("text", [
    "기말고사 그렇게 달렸는데 속상했겠다. 근데 네가 쌓은 거 어디 안 가거든? 이 문장으로 기세 풀충전하자!",
    "난 네 편이니까, 먼저 건네는 말의 힘을 보여 주는 문장 데려왔어!",  # '니까'는 존댓말이 아님
    "지금 너한테 딱 필요! 올림픽 나가는 마음으로 한 걸음만 가 보자 ✨",  # '필요'·'올림픽'은 오탐하지 않음
    "제주 수학여행이라니 듣는 내가 더 설레는데? 네 여행 바이브랑 찰떡이야 ✨",
])
def test_peer_style_examples_pass_the_playful_check(text):
    assert check_reason_tone(text, "playful").ok, check_reason_tone(text, "playful").violations


def test_hard_rules_for_the_playful_tone():
    def bad(text: str) -> list[str]:
        report = check_reason_tone(text, "playful")
        assert not report.ok, text
        return report.violations

    assert "EMOJI" in bad("가자 🔥🔥")
    assert "PROFANITY" in bad("존나 힘들지? 그래도 한 걸음!")
    assert "LAUGH" in bad("그건 좀 웃기다 ㅋㅋ")
    assert "SLANG_MANY" in bad("갓생 바이브로 텐션 풀충전해서 이 문장 픽했어!")
    assert "STALE_SLANG" in bad("어쩔티비! 그냥 해 보자.")
    assert "PREACHY" in bad("조언하자면 일찍 자는 게 좋아.")
    assert "PROMISE" in bad("다음 시험은 무조건 잘될 거야!")


def test_soft_rules_are_fixed_instead_of_rejected():
    soft = check_reason_tone("진짜 고생했어~~ 이 문장 데려왔어!!! ♥", "playful")
    assert soft.ok and soft.sanitized == "진짜 고생했어 이 문장 데려왔어!"
    calm = check_reason_tone("많이 속상했겠다! 이 문장이 닿았으면 해.", "calm")
    assert calm.ok and "!" not in calm.sanitized


def test_calm_reason_rejects_emoji_slang_and_laughing():
    assert check_reason_tone("친구한테 그런 말 들으면 진짜 속상하지. 지금 너한테 꼭 보여 주고 싶었어.", "calm").ok
    assert "EMOJI" in check_reason_tone("속상했겠다 🙂 이 문장이 힘이 되길.", "calm").violations
    assert "SLANG" in check_reason_tone("텐션 올리자. 이 문장 어때.", "calm").violations
    assert "LAUGH" in check_reason_tone("놀린 친구가 웃기네 ㅋㅋ", "calm").violations


def test_rewriting_the_original_quote_inside_the_reason_is_caught():
    quote = "마음으로 보아야 잘 보여. 가장 중요한 것은 눈에 보이지 않아."
    assert rewrites_quote("가장 중요한 것은 눈에 보이지 않는 법이야, 외모 말고.", quote)
    assert not rewrites_quote("겉모습보다 마음이 중요하다는 뜻이야.", quote)
    assert not rewrites_quote(f"원문 그대로: {quote}", quote)  # 그대로 옮긴 건 비틀기가 아님(따옴표 인용은 다른 가드)


# ── 규칙 엔진 문장 틀 ─────────────────────────────────────────────
def test_every_template_with_every_quote_passes_its_own_checks():
    """문구 71건 × 연출 5가지 × 낱말 전부 — 120자 이내, 반말, 가드 통과(실패하면 대체 문장이 또 위반이라 카드가 이상해짐)."""
    combos = [("playful", a) for a in ANGLE_LABELS if a != "comfort"] + [("calm", "comfort")]
    for quote in QUOTES:
        for tone, angle in combos:
            for hook in (*HOOK_WORDS, "자신감", ""):
                text = policy_of(tone).reason_for(quote["quote_id"], quote["meaning"], hook=hook, angle=angle)
                report = check_reason_tone(text, tone, quote["text"])
                assert len(text) <= 120 and report.ok, (text, report.violations)
                assert validate_reason(text, quote["text"]).ok


def test_long_meaning_falls_back_to_the_short_template():
    text = PLAYFUL.reason_for("Q1", "가" * 90 + "라는 말.", hook="기말고사", angle="pump")
    assert len(text) <= 120 and text.endswith("데려왔어!")
    assert CALM.reason_for("Q1", "늦어도 괜찮다.", angle="comfort").count("늦어도 괜찮다.") == 1  # '…다.'로 끝나는 뜻풀이도


def test_hook_uses_only_the_allow_list_and_never_echoes_hurtful_words():
    assert hook_of(TRIP, []) == "수학여행"  # '수학 여행'처럼 띄어 써도
    assert hook_of(EXAM, ["STUDY"]) == "기말고사"
    assert hook_of("내가 너무 뚱뚱한 것 같다고 함.", ["SELF"]) == "자신감"
    assert hook_of("그냥 그렇다고 함.", []) == ""


def test_prompt_carries_the_tone_the_angle_and_forbids_rewriting_the_quote():
    assert {"tone", "angle"} <= set(select_prompt.input_variables)
    assert "반말" in SELECT_SYSTEM and "발랄" in SELECT_SYSTEM and "차분" in SELECT_SYSTEM
    assert "인용문 원문을 옮기거나 바꾸거나 패러디하기" in SELECT_SYSTEM
    for line in [x for x in SELECT_SYSTEM.splitlines() if x.strip().startswith(("- 발랄·", "- 차분·"))]:
        example = line.split(': "', 1)[1].rstrip('"')
        assert check_reason_tone(example, "calm" if "차분" in line[:8] else "playful").ok, example  # 예시가 규칙을 어기지 않음


# ── API: 원문은 그대로, 이유만 말투가 다름 ───────────────────────────
def test_red_box_input_is_calm_and_keeps_the_stored_original(client, api_headers):
    body = client.post("/api/v1/quotes/recommend", json={"summary": RED_BOX, "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == "ok" and body["reason_tone"] == "calm"
    assert body["quote"]["text"] == STORED[body["quote"]["quote_id"]]
    assert check_reason_tone(body["reason"], "calm").ok


def test_light_input_is_playful_and_keeps_the_stored_original(client, api_headers):
    body = client.post("/api/v1/quotes/recommend", json={"summary": START, "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == "ok" and body["reason_tone"] == "playful"
    assert body["quote"]["text"] == STORED[body["quote"]["quote_id"]]
    assert check_reason_tone(body["reason"], "playful").ok


def test_exam_disappointment_now_gets_cheered_up(client, api_headers):
    """2026-12-23: '열심히 했는데 실망'이 차분(존댓말)으로 나가던 것 → 텐션 높은 친구 반말."""
    body = client.post("/api/v1/quotes/recommend", json={"summary": EXAM, "recent_quote_ids": []},
                       headers=api_headers).json()
    assert body["status"] == "ok" and body["reason_tone"] == "playful" and "기말고사" in body["reason"]
    assert body["quote"]["text"] == STORED[body["quote"]["quote_id"]]
    assert check_reason_tone(body["reason"], "playful").ok


# ── 그래프: 기준을 어긴 이유는 다시 고르고, 그래도 어기면 대체 문장 ─────────────
class SlangLLM(LLMProvider):
    """후보 첫 번째를 고르지만 이유에 유행어·웃음·이모지를 섞는 가짜 LLM."""

    name = "slang-llm"

    def __init__(self) -> None:
        self.tones: list[tuple[str, str]] = []

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:
        self.tones.append((ctx.tone, ctx.angle))
        return LLMSelection(selected_quote_id=ctx.candidates[0]["quote_id"], reason="ㅋㅋ 갓생 가보자고 🔥🔥")

    async def guess_drawing(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def connect_answer(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def reflect_reply(self, ctx):  # pragma: no cover - 쓰지 않음
        raise NotImplementedError


def test_reason_breaking_the_tone_rules_is_retried_then_replaced(client):
    service = client.app.state.container.quotes
    snap = service._snap
    events = EventBus()
    seen: list[dict] = []
    events.subscribe("guard", seen.append)
    llm = SlangLLM()
    graph = QuoteGraphBuilder(service._guards.quote_input_chain(), snap.retriever, snap.quotes, llm, events,
                              tone_setting="auto").build()
    state = asyncio.run(graph.ainvoke({"request_id": "t", "raw_summary": RED_BOX, "recent_ids": [],
                                       "topic_tags": None, "attempts": 0, "trace": []}))
    assert llm.tones == [("calm", "comfort")]  # LLM 에 말투·연출이 전달됨
    assert state["status"] == "ok" and state["engine"] == "offline-rules"  # 위반 → 결정적 규칙 엔진으로 다시
    assert check_reason_tone(state["reason"], "calm").ok and "ㅋ" not in state["reason"]
    assert any(e["guard"] == "output_tone" and "LAUGH" in e["category"] for e in seen)
