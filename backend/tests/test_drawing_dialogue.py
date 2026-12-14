"""그림 놀이 대화 구조 단위 테스트 — 상태 기계·말 다듬기·말투 검사·대화 그래프 검증 노드·동시 호출 제한·업로드 방향."""

from __future__ import annotations

import asyncio
import io

import pytest
from PIL import Image

from app.graphs.common import EventBus
from app.graphs.drawing_graph import DrawingGraphBuilder
from app.guards.child_style import check_child_style
from app.guards.factory import GuardFactory
from app.guards.image_guard import validate_and_clean
from app.llm.base import (
    ConnectContext,
    GuessContext,
    LLMProvider,
    ReflectContext,
    SelectionContext,
)
from app.llm.bounded import BoundedProvider, LLMBusy
from app.schemas.drawing import LLMConnection, LLMGuess, LLMReflection
from app.schemas.quotes import LLMSelection
from app.services.drawing_phrases import (
    connect_message,
    favorite_reply,
    feeling_reply,
    to_noun_phrase,
)
from app.services.drawing_state import (
    GameContext,
    InvalidAction,
    allowed_actions,
    state_of,
)
from tests.conftest import make_settings


# ── 상태 기계 ──────────────────────────────────────────────────
def _ctx(**kw) -> GameContext:
    ctx = GameContext(session_id="drw_0123456789abcdef", **kw)
    ctx.guesses.append({"round": 1, "guess": "집을 그린 걸까?", "subject": "집"})
    return ctx


def test_state_machine_follows_the_dialogue_order():
    ctx = _ctx()
    assert state_of(ctx).handle(ctx, "wrong").intent.value == "none" and ctx.status == "awaiting_hint"
    assert state_of(ctx).handle(ctx, "retry").intent.value == "guess" and ctx.status == "guessing" and ctx.round == 2
    ctx.guesses.append({"round": 2, "guess": "b"})
    ctx.guesses.append({"round": 3, "guess": "c"})
    state_of(ctx).handle(ctx, "wrong")
    assert ctx.status == "awaiting_reveal" and allowed_actions(ctx) == ["reveal", "end"]
    assert state_of(ctx).handle(ctx, "reveal").intent.value == "connect" and ctx.status == "reflecting"
    t = state_of(ctx).handle(ctx, "reflect")
    assert t.intent.value == "reflect" and t.finished and ctx.status == "closed"
    with pytest.raises(InvalidAction):
        state_of(ctx).handle(ctx, "wrong")


def test_correct_uses_the_last_subject_and_legacy_status_maps_to_closed():
    ctx = _ctx()
    state_of(ctx).handle(ctx, "correct")
    assert ctx.answer == "집" and ctx.outcome == "correct" and ctx.status == "reflecting"
    old = GameContext.from_dict({"session_id": "drw_0123456789abcdef", "status": "revealed", "unknown_key": 1})
    assert state_of(old).name == "closed"


# ── 말 다듬기·말투 ─────────────────────────────────────────────
@pytest.mark.parametrize(("answer", "phrase"), [
    ("고래가 자고 있어요", "고래가 자고 있는 그림"),
    ("헤라클레스장수풍뎅이, 사마귀, 장수풍뎅이, 사슴벌레를 그렸어요", "헤라클레스장수풍뎅이, 사마귀, 장수풍뎅이, 사슴벌레"),
    ("딸기와 포도", "딸기와 포도"),
    ("어린이집 마당에서 물놀이를 하고 있어요", "어린이집 마당에서 물놀이를 하고 있는 그림"),
    ("바다에 갔어", "바다에 간 그림"),
])
def test_answers_become_picture_names(answer, phrase):
    assert to_noun_phrase(answer) == phrase


def test_connect_message_follows_the_ceo_example():
    assert connect_message("고래", ["커다란 꼬리", "감은 눈"], correct=False) == \
        "아~ 고래를 그린 거였구나! 네 말을 듣고 보니 여기 커다란 꼬리도 있고, 감은 눈도 있네!"
    assert connect_message("버스", [], correct=True).startswith("야호, 맞혔다! 버스였구나!")


def test_reflection_replies_echo_the_child_without_interpreting():
    assert favorite_reply("고래 꼬리가 제일 좋아").startswith("고래 꼬리가 제일 마음에 드는구나!")
    assert feeling_reply("신났어") == "그릴 때 신났구나! 이야기해 줘서 고마워."
    for reply in (favorite_reply("몰라"), feeling_reply("슬펐어"), feeling_reply("음")):
        assert check_child_style(reply).ok, reply


def test_child_style_checker_flags_adult_and_evaluative_language():
    assert check_child_style("아니라구? 음~ 그럼 힌트를 좀 줄래?").ok
    assert "NOT_FRIENDLY_TONE" in check_child_style("그림을 보여 주셔서 감사합니다.").violations
    assert "HARD_WORD" in check_child_style("구도가 인상적이야!").violations
    assert "INTERPRETATION_OR_EVALUATION" in check_child_style("정말 잘 그렸네!").violations
    assert "LONG_SENTENCE" in check_child_style("가" * 50 + "!").violations


# ── 대화 그래프 검증 노드 ───────────────────────────────────────
class ScriptedLLM(LLMProvider):
    """정해 둔 (나쁜) 출력을 돌려주는 가짜 LLM."""

    name = "scripted"

    def __init__(self, guesses: list[str], connect: LLMConnection | None = None, reflect: str = "") -> None:
        self.guesses = list(guesses)
        self.connect = connect
        self.reflect = reflect
        self.calls = 0

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:  # pragma: no cover - 쓰지 않음
        raise NotImplementedError

    async def guess_drawing(self, ctx: GuessContext) -> LLMGuess:
        self.calls += 1
        return LLMGuess(guess=self.guesses.pop(0) if self.guesses else "음?", subject="x")

    async def connect_answer(self, ctx: ConnectContext) -> LLMConnection:
        return self.connect or LLMConnection()

    async def reflect_reply(self, ctx: ReflectContext) -> LLMReflection:
        return LLMReflection(message=self.reflect or "좋아!")


def _graph(llm: LLMProvider):
    settings = make_settings()
    return DrawingGraphBuilder(GuardFactory(settings).drawing_hint_chain(), llm, EventBus()).build()


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), (40, 90, 200)).save(buf, format="PNG")
    return buf.getvalue()


def test_bad_guess_is_retried_with_a_fix_note_then_falls_back():
    llm = ScriptedLLM(["그림 실력이 대단해! 고양이일까?", "고양이를 그리신 것 같습니다."])
    state = asyncio.run(_graph(llm).ainvoke({"intent": "guess", "round": 1, "max_rounds": 3, "image_png": _png(),
                                             "previous_guesses": [], "hints": [], "attempts": 0}))
    assert llm.calls == 2  # 처음 + 고쳐서 한 번 더
    assert state["engine"] == "offline-rules"  # 두 번 다 위반 → 규칙 엔진
    assert check_child_style(state["guess"], max_chars=60).ok and "실력" not in state["guess"]


def test_first_guess_without_visual_clue_is_rejected():
    llm = ScriptedLLM(["무엇일까?", "파란 동그라미가 보여! 바다일까?"])
    state = asyncio.run(_graph(llm).ainvoke({"intent": "guess", "round": 1, "max_rounds": 3, "image_png": _png(),
                                             "previous_guesses": [], "hints": [], "attempts": 0}))
    assert state["guess"] == "파란 동그라미가 보여! 바다일까?" and llm.calls == 2


def test_connection_without_the_childs_words_becomes_the_template():
    bad = LLMConnection(answer_phrase="고래", elements=["큰 꼬리"], message="와 멋진 바다 그림이구나!")
    state = asyncio.run(_graph(ScriptedLLM([], connect=bad)).ainvoke(
        {"intent": "connect", "child_text": "고래가 자고 있어요", "image_png": _png(), "observations": [], "clues": []}))
    assert state["message"] == "아~ 고래를 그린 거였구나! 네 말을 듣고 보니 여기 큰 꼬리도 있네!"
    assert "ANSWER_NOT_ECHOED" in state["violations"]


def test_reflection_reply_that_interprets_is_replaced():
    llm = ScriptedLLM([], reflect="불안한 마음이 보여. 다음에 또 그려줘.")
    state = asyncio.run(_graph(llm).ainvoke({"intent": "reflect", "child_text": "신났어", "question_type": "feeling"}))
    assert state["message"] == "그릴 때 신났구나! 이야기해 줘서 고마워."


def test_busy_llm_falls_back_immediately():
    class Slow(ScriptedLLM):
        async def guess_drawing(self, ctx: GuessContext) -> LLMGuess:
            await asyncio.sleep(0.3)
            return await super().guess_drawing(ctx)

    async def go():
        bounded = BoundedProvider(Slow(["파란 하늘이야! 바다일까?"] * 3), concurrency=1, wait_s=0.01)
        first = asyncio.ensure_future(bounded.guess_drawing(GuessContext(b"", 1, 3)))
        await asyncio.sleep(0.05)
        with pytest.raises(LLMBusy):
            await bounded.guess_drawing(GuessContext(b"", 1, 3))
        await first
        return bounded.rejected

    assert asyncio.run(go()) == 1


# ── 업로드: 휴대폰 사진 방향·크기 ───────────────────────────────
def test_exif_orientation_is_applied_so_the_ai_sees_the_drawing_upright():
    image = Image.new("RGB", (400, 200), (255, 255, 255))
    image.paste((255, 0, 0), (0, 0, 100, 200))  # 왼쪽 빨강
    exif = Image.Exif()
    exif[0x0112] = 6  # 휴대폰: 90도 돌려서 보여 줘야 함
    buf = io.BytesIO()
    image.save(buf, format="JPEG", exif=exif, quality=95)
    clean = validate_and_clean(buf.getvalue(), 12 * 1024 * 1024, 8192, 1024)
    assert clean.exif_rotated and (clean.width, clean.height) == (200, 400)
    reopened = Image.open(io.BytesIO(clean.jpeg_bytes))
    assert reopened.getexif().get(0x0112) is None  # 메타데이터 없음
    assert reopened.getpixel((100, 20))[0] > 200  # 빨강이 위로 — 휴대폰 화면과 같은 방향


def test_large_phone_jpeg_is_decoded_small():
    image = Image.new("RGB", (4284, 5712), (250, 250, 240))
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=80)
    clean = validate_and_clean(buf.getvalue(), 12 * 1024 * 1024, 8192, 1024)
    assert clean.original_size == (4284, 5712) and max(clean.width, clean.height) == 1024
