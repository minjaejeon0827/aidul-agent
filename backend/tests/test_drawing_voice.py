"""무슨 그림일까? 음성 개선(2026-12-26) — 늘 같은 말은 만들어 둔 소리로.

확인하는 것:
    - 같은 말을 두 번째 들을 때는 음성 서버에 연결하지 않고, 첫 번째와 똑같은 소리가 바로 나감
    - 그림마다 다른 말은 매번 새로 읽고, 한 응답 안의 여러 토막은 연결 하나로 차례대로 읽음
    - 아이 말이 섞인 문장은 보관하지 않음, 틀리게 읽은 소리도 보관하지 않음
    - 다시 쓴 소리는 사용량(하루 상한·비용)에 세지 않음
    - 오늘의 문장은 이 길을 지나지 않음
"""

from __future__ import annotations

import asyncio
import json
from typing import Self

import pytest

from app.core.errors import ServiceError
from app.db.store import MemoryStore
from app.graphs.common import EventBus
from app.services import drawing_phrases, drawing_state
from app.voice.phrases import FIXED_LINES, MIN_LETTERS, split_lines
from app.voice.service import VoiceService
from app.voice.speaker import PhraseSpeaker, RealtimeSpeaker
from app.voice.text import MAX_SPEECH_CHARS, letters, speakable
from tests.conftest import make_settings
from tests.fakes.fake_realtime import FakeRealtime

OPENER = drawing_phrases.FIRST_OPENER
QUESTION = drawing_phrases.QUESTIONS["favorite"]
ASK = drawing_state.ASK_HINT[0]


class Stage:
    """가짜 음성 서버 하나와 음성 서비스 하나."""

    def __init__(self, fake: FakeRealtime | None = None, **overrides: object) -> None:
        self.fake = fake or FakeRealtime()
        self.store = MemoryStore()
        self.overrides = overrides
        self.service: VoiceService

    async def __aenter__(self) -> Self:
        url = await self.fake.start()
        settings = make_settings(openai_api_key="sk-fake-voice-key", openai_base_url=url, **self.overrides)
        self.service = VoiceService(settings, self.store, EventBus())
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.fake.stop()

    async def hear(self, text: str, feature: str = "drawing", who: str = "demo1") -> bytes:
        ticket = await self.service.ticket(text, feature, who)  # type: ignore[arg-type]
        assert ticket is not None
        audio = b"".join([chunk async for chunk in self.service.speak(ticket, who)])
        await asyncio.sleep(0.03)  # 뒤에서 저장하는 사용 기록
        return audio

    @property
    def connections(self) -> int:
        return len(self.fake.queries)

    @property
    def scripts(self) -> list[str]:
        """음성 서버에 읽어 달라고 보낸 글."""
        return [e["response"]["input"][0]["content"][0]["text"].split("<script>\n")[1].split("\n</script>")[0]
                for e in self.fake.received if e["type"] == "response.create"]


# ── 글 나누기 ────────────────────────────────────────────────────
@pytest.mark.parametrize("parts", [
    [(OPENER, True), ("빨간 지붕과 파란 창문이 있는 집일까?", False)],
    [("야호, 맞혔다! 바닷가 집이었구나! 네 말을 듣고 보니 여기 노란 해도 있네!", False), (QUESTION, True)],
    [("꼬리가 제일 마음에 드는구나!", False), (drawing_phrases.CLOSING, True)],
    [(ASK, True)],
    [(drawing_phrases.SKIP_REPLY, True), (drawing_phrases.CLOSING, True)],
    [("아~ 바닷가구나! 파도가 치는 걸까?", False)],
])
def test_text_is_split_only_around_known_lines(parts):
    text = speakable(" ".join(p for p, _ in parts))
    lines = split_lines(text)
    assert [(line.text, line.fixed) for line in lines] == [(speakable(p), fixed) for p, fixed in parts]
    assert letters("".join(line.text for line in lines)) == letters(text)  # 빠지거나 더해진 글자 없음


def test_known_lines_are_long_enough_to_check_and_never_cut_a_sentence():
    assert all(len(letters(line)) >= MIN_LETTERS and len(line) <= MAX_SPEECH_CHARS for line in FIXED_LINES)
    longer, shorter = (speakable(s) for s in (drawing_state.ASK_HINT[1], drawing_state.ASK_HINT[0]))
    assert [x.text for x in split_lines(longer)] == [longer] and shorter not in longer
    glued = speakable(drawing_phrases.END_REPLY) + "라고"  # 다른 낱말에 붙어 있으면 늘 같은 말로 보지 않음
    assert [x.fixed for x in split_lines(glued)] == [False]


# ── 다시 쓰기 ────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_second_time_the_same_line_needs_no_connection_and_sounds_identical():
    async with Stage() as stage:
        first = await stage.hear(ASK)
        assert stage.connections == 1
        assert await stage.hear(ASK, who="demo2") == first  # 다른 사람도 같은 소리
        assert stage.connections == 1
        made, again = stage.store.voice_events
        assert made["audio_ms"] > 0 and made["reason"] is None
        assert again["audio_ms"] == 0 and again["reason"] == "kept" and again["status"] == "ok" and again["first_ms"] < 200
        from scripts.voice_report import summarize

        [report] = summarize(stage.store.voice_events)
        assert report["count"] == 2 and report["reused"] == 1 and report["success_rate"] == 1.0 and report["reasons"] == {}


@pytest.mark.asyncio
async def test_only_the_new_part_is_read_and_the_order_is_kept():
    async with Stage() as stage:
        opener = await stage.hear(OPENER)
        stage.fake.received.clear()
        guess = "빨간 지붕과 파란 창문이 있는 집일까?"
        audio = await stage.hear(f"{OPENER} {guess}")
        assert stage.scripts == [guess]
        assert audio.startswith(opener) and len(audio) > len(opener)
        assert stage.store.voice_events[-1]["reason"] == "part_kept"
        assert stage.store.voice_events[-1]["audio_ms"] == (len(audio) - len(opener)) // 48  # 새로 만든 만큼만 셈


@pytest.mark.asyncio
async def test_several_new_parts_share_one_connection():
    async with Stage() as stage:
        await stage.hear(f"아~ 고래를 그린 거였구나! 네 말을 듣고 보니 여기 꼬리도 있네! {QUESTION}")
        assert stage.connections == 1 and stage.scripts[1] == QUESTION and len(stage.scripts) == 2


@pytest.mark.asyncio
async def test_lines_with_the_childs_words_are_never_kept():
    async with Stage() as stage:
        for text in ("아~ 하늘이가 바닷가에 있구나! 파도가 치는 걸까?", f"우리 집 강아지였구나! {QUESTION}"):
            await stage.hear(text)
        speaker = stage.service.speaker
        assert isinstance(speaker, PhraseSpeaker) and set(speaker._kept) == {speakable(QUESTION)}
        assert set(speaker._kept) <= set(FIXED_LINES)


@pytest.mark.asyncio
async def test_a_wrong_reading_is_not_kept():
    async with Stage(FakeRealtime(speech_says=["응, 알겠어! 힌트 말고 노래 부를까?", "응, 알겠어! 힌트 말고 노래 부를까?", None])) as stage:
        with pytest.raises(ServiceError) as err:
            await stage.hear(ASK)
        assert err.value.code == "SPEECH_MISMATCH" and not stage.service.speaker._kept  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_stopping_halfway_keeps_nothing_and_closes_the_connection():
    async with Stage(FakeRealtime(chunk_delay=0.01)) as stage:
        ticket = await stage.service.ticket(ASK, "drawing", "demo1")
        stream = stage.service.speak(ticket or "", "demo1")
        await anext(stream)
        await stream.aclose()  # type: ignore[attr-defined]
        assert not stage.service.speaker._kept and stage.service._tts_active == 0  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_kept_sound_expires_and_can_be_turned_off():
    clock = [0.0]
    async with Stage() as stage:
        speaker = PhraseSpeaker(RealtimeSpeaker(stage.service.settings), keep_s=60, now=lambda: clock[0])
        stage.service.speaker = speaker
        await stage.hear(ASK)
        clock[0] = 59
        await stage.hear(ASK)
        assert stage.connections == 1
        clock[0] = 61  # 어색하게 읽힌 소리가 계속 남지 않게 다시 만듦
        await stage.hear(ASK)
        assert stage.connections == 2
    async with Stage(voice_phrase_keep_s=0) as off:
        await off.hear(ASK)
        await off.hear(ASK)
        assert off.connections == 2


@pytest.mark.asyncio
async def test_daily_recommendation_voice_is_untouched():
    async with Stage() as stage:
        text = f"{OPENER} 이 문장이 딱이야!"  # 같은 글자라도 오늘의 문장이면 나누지도 보관하지도 않음
        await stage.hear(text, feature="quote")
        await stage.hear(text, feature="quote")
        assert stage.scripts == [text, text] and stage.connections == 2
        assert not stage.service.speaker._kept  # type: ignore[attr-defined]
        assert "4~7살" not in json.dumps(stage.fake.received, ensure_ascii=False)


@pytest.mark.asyncio
async def test_many_children_at_once_hear_complete_lines():
    async with Stage(voice_tts_concurrency=20) as stage:
        same = await stage.hear(ASK)
        heard = await asyncio.gather(*[stage.hear(ASK, who=f"kid{i}") for i in range(20)])
        assert all(audio == same for audio in heard) and stage.connections == 1
