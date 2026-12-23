"""음성 기능(받아쓰기·AI 낭독) — 가짜 OpenAI Realtime 서버와 실제 WebSocket 으로 확인(2026-12-23).

확인하는 것:
    - 순수 함수: 읽을 글 다듬기, 받아쓴 글 정리, 낭독 일치 검사, 이용권
    - 검증 노드(LangGraph): 인용문은 읽지 않음, 주소·개인정보가 있으면 소리 없이 글만
    - 받아쓰기: 규약대로 설정(turn_detection=null·24kHz PCM16)·한마디 마무리·순서·제한 시간·거절·오류 안내
    - 낭독: 화면 글과 다르게 읽으면 소리를 내보내기 전에 막고 다시 시킴
    - 접근 제어: 토큰·출처·속도 제한·동시 사용·하루 상한, 키·음성·글이 기록에 남지 않음
"""

from __future__ import annotations

import asyncio
import base64
import itertools
import json
import logging
import time

import jwt
import pytest
from fastapi.testclient import TestClient

from app.core.errors import ServiceError
from app.core.rate_limit import limiter
from app.core.security import create_access_token
from app.db.store import MemoryStore
from app.graphs.common import EventBus
from app.graphs.speech_graph import SpeechGraphBuilder, drop_quote
from app.main import create_app
from app.voice import tickets
from app.voice.realtime import RealtimeError, realtime_url
from app.voice.relay import transcription_session
from app.voice.service import VoiceService
from app.voice.speaker import PERSONAS
from app.voice.text import TranscriptGate, clean_transcript, letters, speakable
from tests.conftest import make_settings, png_bytes
from tests.fakes.fake_realtime import FakeRealtime, tone

REASON = "기말고사 그렇게 달렸는데 속상했겠다. 이 문장으로 기세 풀충전하자! 🔥"
QUOTE = "아름드리나무도 털끝만 한 싹에서 자란다."


# ── 순수 함수 ───────────────────────────────────────────────────
def test_speakable_drops_decoration_and_spells_help_numbers():
    assert speakable("바로 픽했어 ✨~") == "바로 픽했어"
    assert speakable("112에 바로 전화할 수 있어. 1388에 전화해도 돼.") == "일일이에 바로 전화할 수 있어. 일삼팔팔에 전화해도 돼."
    assert speakable("수행평가 3개, 점수 112.5점") == "수행평가 3개, 점수 112.5점"  # 전화번호가 아닌 숫자는 그대로


def test_clean_transcript_removes_control_characters_and_prompt_echo():
    prompt = "한국 청소년이 학교생활, 친구, 진로 고민을 편하게 이야기하는 짧은 말."
    assert clean_transcript(" 기말고사\u0000를\n망쳤어 ") == "기말고사 를 망쳤어"
    assert clean_transcript(prompt, prompt) == ""  # 잡음만 들어왔을 때 안내 문장을 되뇌는 경우
    assert clean_transcript("친구랑 싸웠어", prompt) == "친구랑 싸웠어"


def _gate(expected: str, said: str) -> TranscriptGate:
    gate = TranscriptGate(expected)
    for i in range(0, len(said), 3):
        gate.feed(said[i:i + 3])
        if gate.diverged:
            break
    return gate


def test_gate_accepts_the_same_words_and_small_spelling_differences():
    text = speakable("112에 바로 전화할 수 있어! 뭘 그린 걸까?")
    assert _gate(text, "112에 바로 전화할 수 있어. 뭘 그린 걸까").passed  # 전사가 숫자로 적어도 같은 말
    assert _gate(text, text).ready


@pytest.mark.parametrize("said", [
    "네, 읽어 드릴게요. 기말고사 그렇게 달렸는데",  # 머리말
    "그랬구나, 정말 속상했겠어요. 힘내세요!",  # 대화 모델이 대답해 버림
])
def test_gate_stops_before_any_sound_when_the_model_says_something_else(said):
    gate = _gate(speakable(REASON), said)
    assert gate.diverged and not gate.passed


def test_gate_catches_extra_words_after_the_script():
    gate = _gate("와, 바다일까?", "와, 바다일까? 정말 멋진 그림이네요 또 그려 주세요")
    assert gate.diverged


# ── 이용권 ─────────────────────────────────────────────────────
def test_ticket_is_bound_to_the_owner_and_not_usable_as_a_login_token():
    settings = make_settings()
    ticket = tickets.issue("안녕", "quote", "demo1", settings)
    assert tickets.redeem(ticket, "demo1", settings).text == "안녕"
    for bad, subject in ((ticket, "demo2"), (ticket + "x", "demo1"), (create_access_token("demo1", settings), "demo1")):
        with pytest.raises(ServiceError) as err:
            tickets.redeem(bad, subject, settings)
        assert err.value.status_code == 403
    expired = make_settings(voice_ticket_ttl_s=-10)
    with pytest.raises(ServiceError) as err:
        tickets.redeem(tickets.issue("안녕", "quote", "demo1", expired), "demo1", settings)
    assert err.value.status_code == 410
    assert "demo1" not in json.dumps(jwt.decode(ticket, options={"verify_signature": False}))  # 아이디 원문 없음


# ── 낭독 글 검증 노드 ─────────────────────────────────────────────
def _speech(text: str, quote: str = "") -> tuple[dict, list[dict]]:
    events, seen = EventBus(), []
    events.subscribe("guard", seen.append)
    state = asyncio.run(SpeechGraphBuilder(events).build().ainvoke(
        {"request_id": "t", "feature": "quote", "text": text, "quote_text": quote, "trace": []}))
    return state, seen


def test_quote_text_is_never_part_of_the_speech():
    state, _ = _speech(f"'{QUOTE}' 이 말이 딱이라 데려왔어!", QUOTE)
    assert state["status"] == "ok" and "아름드리나무" not in state["speech"]
    state, seen = _speech("아름드리나무도 털끝만 한 싹에서 자란다니까 힘내자!", QUOTE)  # 따옴표 없이 옮긴 경우
    assert state["status"] == "rejected" and seen[0]["guard"] == "output_speech"
    assert drop_quote("그대로 둘 글", QUOTE) == "그대로 둘 글"


@pytest.mark.parametrize("text", ["여기로 와 https://example.com 봐 봐!", "010-1234-5678 로 전화해!", "✨"])
def test_speech_with_links_or_personal_data_is_not_read_aloud(text):
    assert _speech(text)[0]["status"] == "rejected"


# ── 세션 설정(규약) ───────────────────────────────────────────────
def test_transcription_session_follows_the_documented_contract():
    audio = transcription_session(make_settings(), "quote")["session"]["audio"]["input"]
    assert audio["turn_detection"] is None  # gpt-live-transcribe 는 서버 VAD 를 지원하지 않음
    assert audio["format"] == {"type": "audio/pcm", "rate": 24000}
    assert audio["transcription"]["model"] == "gpt-live-transcribe" and audio["transcription"]["languages"] == ["ko"]
    assert "language" not in audio["transcription"]  # languages 와 함께 보내면 안 됨
    assert not any(ch in kw for kw in audio["transcription"]["keywords"] for ch in "<>\r\n")
    assert set(transcription_session(make_settings(), "quote", minimal=True)["session"]["audio"]["input"]["transcription"]) == {
        "model", "languages"}
    assert realtime_url(make_settings(), "intent=transcription") == "wss://api.openai.com/v1/realtime?intent=transcription"


# ── 서비스(가짜 서버와 실제 WebSocket) ─────────────────────────────────
class Browser:
    """시험용 브라우저 소켓: 넣어 둔 메시지를 차례로 보내고, 받은 것을 모읍니다."""

    def __init__(self, messages: list, pace: float = 0.0) -> None:
        self.messages, self.sent, self.pace = list(messages), [], pace

    async def receive(self) -> dict:
        if not self.messages:
            await asyncio.sleep(3600)
        item = self.messages.pop(0)
        await asyncio.sleep(self.pace)
        if isinstance(item, bytes):
            return {"type": "websocket.receive", "bytes": item}
        if item == "disconnect":
            return {"type": "websocket.disconnect"}
        return {"type": "websocket.receive", "text": json.dumps({"type": item})}

    async def send(self, body: dict) -> None:
        self.sent.append(body)

    def texts(self, kind: str) -> list[str]:
        return [m["text"] for m in self.sent if m["type"] == kind]


def _service(base_url: str, store: MemoryStore | None = None, **overrides) -> VoiceService:
    return VoiceService(make_settings(openai_api_key="sk-fake-voice-key", openai_base_url=base_url, **overrides),
                        store or MemoryStore(), EventBus())


async def _dictate(fake: FakeRealtime, messages: list, pace: float = 0.0, **overrides) -> tuple[Browser, MemoryStore]:
    store, browser = MemoryStore(), Browser(messages, pace)
    url = await fake.start()
    try:
        service = _service(url, store, **overrides)
        await service.transcribe(browser.receive, browser.send, "quote", "demo1")
    finally:
        await fake.stop()
        await asyncio.sleep(0.05)  # 뒤에서 저장하는 기록
    return browser, store


SPEECH = [tone(100)] * 8


@pytest.mark.asyncio
async def test_dictation_streams_partial_text_then_final_text():
    fake = FakeRealtime()
    browser, store = await _dictate(fake, [*SPEECH, "commit", "stop"], pace=0.01)
    assert browser.sent[0] == {"type": "ready", "max_seconds": 50}
    deltas = browser.texts("delta")
    assert deltas and all(b.startswith(a) for a, b in itertools.pairwise(deltas))  # 이어 붙인 전체 글
    assert browser.texts("final") == ["기말고사를 정말 열심히 준비했는데 성적이 기대만큼 안 나와서 실망했어."]
    assert browser.sent[-1] == {"type": "closed", "reason": "done"}
    assert fake.headers[0]["authorization"] == "Bearer sk-fake-voice-key"
    assert "demo1" not in fake.headers[0]["openai-safety-identifier"]
    event = store.voice_events[0]
    assert event["kind"] == "stt" and event["status"] == "ok" and event["audio_ms"] == 800 and event["turns"] == 1
    assert "실망" not in json.dumps(event, default=str, ensure_ascii=False)  # 글은 기록하지 않음


@pytest.mark.asyncio
async def test_two_turns_keep_their_order_and_stop_finishes_the_last_one():
    fake = FakeRealtime(transcripts=["첫 번째 말", "두 번째 말"])
    browser, _ = await _dictate(fake, [*SPEECH, "commit", *SPEECH, "stop"], pace=0.005)  # 마지막은 commit 없이 stop
    finals = [(m["turn"], m["text"]) for m in browser.sent if m["type"] == "final"]
    assert finals == [(1, "첫 번째 말"), (2, "두 번째 말")]


@pytest.mark.asyncio
async def test_very_short_noise_is_dropped_without_an_error():
    browser, store = await _dictate(FakeRealtime(), [tone(50), "commit", "stop"])
    assert browser.texts("final") == [] and browser.sent[-1]["type"] == "closed"
    assert store.voice_events[0]["status"] == "empty"


@pytest.mark.asyncio
async def test_optional_hints_rejected_by_the_server_fall_back_to_the_minimal_session():
    fake = FakeRealtime(reject_hints=True)
    browser, _ = await _dictate(fake, [*SPEECH, "stop"])
    assert len([e for e in fake.received if e["type"] == "session.update"]) == 2 and browser.texts("final")


@pytest.mark.asyncio
async def test_connection_limit_closes_with_a_reason_so_the_page_can_reconnect():
    started = time.monotonic()
    browser, store = await _dictate(FakeRealtime(), SPEECH, voice_stt_max_s=10, voice_stt_idle_s=0.3)
    assert browser.sent[-1] == {"type": "closed", "reason": "idle"} and time.monotonic() - started < 5
    assert browser.texts("final")  # 말하던 것은 마무리해서 돌려줌
    assert store.voice_events[0]["reason"] == "idle"


@pytest.mark.asyncio
async def test_closing_the_tab_is_recorded_but_not_an_error():
    _, store = await _dictate(FakeRealtime(), [*SPEECH, "disconnect"])
    assert store.voice_events[0]["reason"] == "browser_gone" and store.voice_events[0]["status"] == "empty"


@pytest.mark.parametrize(("status", "code"), [(401, "UPSTREAM_AUTH"), (429, "UPSTREAM_QUOTA"), (500, "UPSTREAM_DOWN")])
@pytest.mark.asyncio
async def test_upstream_refusals_become_clear_codes_without_leaking_the_key(status, code, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(RealtimeError) as err:
        await _dictate(FakeRealtime(http_status=status), SPEECH)
    assert err.value.code == code and "글로 적어" in err.value.message
    assert "sk-fake-voice-key" not in caplog.text


@pytest.mark.asyncio
async def test_debug_logging_never_writes_the_key_or_the_spoken_words(caplog):
    caplog.set_level(logging.DEBUG)
    await _dictate(FakeRealtime(), [*SPEECH, "stop"])
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith(("app.", "aidul")))
    assert "sk-fake-voice-key" not in ours and "Bearer" not in ours and "기말고사" not in ours


@pytest.mark.asyncio
async def test_sending_audio_faster_than_real_time_is_refused():
    with pytest.raises(RealtimeError) as err:
        await _dictate(FakeRealtime(), [tone(1000)] * 12)  # 12초 분량을 한꺼번에(비용 공격)
    assert err.value.code == "BAD_AUDIO"


@pytest.mark.asyncio
async def test_a_shared_account_keeps_several_connections_and_drops_only_the_oldest():
    """데모 계정을 여러 명이 함께 써도 서로 끊지 않고, 4개를 넘으면 가장 오래된 것만 닫습니다."""
    fake = FakeRealtime()
    service = _service(await fake.start())

    def idle() -> asyncio.Task:
        browser = Browser([])
        return asyncio.create_task(service.transcribe(browser.receive, browser.send, "quote", "demo1"))

    try:
        first, *others = [idle() for _ in range(4)]
        await asyncio.sleep(0.3)
        browser = Browser([*SPEECH, "stop"])
        await service.transcribe(browser.receive, browser.send, "quote", "demo1")
        assert first.cancelled() and browser.texts("final") and not any(t.done() for t in others)
        for task in others:
            task.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        assert service._stt_active == []
    finally:
        await fake.stop()


@pytest.mark.asyncio
async def test_limits_for_many_users():
    fake = FakeRealtime()
    url = await fake.start()
    try:
        service = _service(url, voice_stt_concurrency=1)
        first = asyncio.create_task(service.transcribe(Browser([]).receive, Browser([]).send, "quote", "demo1"))
        await asyncio.sleep(0.2)
        with pytest.raises(ServiceError) as err:
            await service.transcribe(Browser([]).receive, Browser([]).send, "quote", "demo2")
        assert err.value.code == "VOICE_BUSY"
        first.cancel()
        store = MemoryStore()
        store.add_voice_event({"kind": "stt", "audio_ms": 61_000})
        with pytest.raises(ServiceError) as err:
            await _service(url, store, voice_daily_stt_minutes=1).transcribe(Browser([]).receive, Browser([]).send, "quote", "u")
        assert err.value.code == "VOICE_DAILY_LIMIT"
        with pytest.raises(ServiceError) as err:
            await _service(url, voice_features="quote").transcribe(Browser([]).receive, Browser([]).send, "drawing", "u")
        assert err.value.code == "VOICE_OFF"  # 화면별 스위치
    finally:
        await fake.stop()


# ── 낭독 ───────────────────────────────────────────────────────
async def _read(fake: FakeRealtime, text: str = REASON, store: MemoryStore | None = None, **overrides) -> bytes:
    url = await fake.start()
    try:
        service = _service(url, store, **overrides)
        ticket = await service.ticket(text, "quote", "demo1", quote_text=QUOTE)
        assert ticket is not None
        return b"".join([chunk async for chunk in service.speak(ticket, "demo1")])
    finally:
        await fake.stop()
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_speech_reads_the_verified_reason_only():
    fake, store = FakeRealtime(), MemoryStore()
    audio = await _read(fake, store=store)
    assert len(audio) > 24_000 and len(audio) % 2 == 0
    session = next(e for e in fake.received if e["type"] == "session.update")["session"]
    assert session["type"] == "realtime" and session["audio"]["output"]["voice"] == "marin"
    assert session["reasoning"] == {"effort": "minimal"} and session["tools"] == []
    assert fake.queries[0] == "model=gpt-realtime-2.1-mini"
    asked = next(e for e in fake.received if e["type"] == "response.create")["response"]
    assert asked["conversation"] == "none" and QUOTE not in json.dumps(asked, ensure_ascii=False)
    event = store.voice_events[0]
    assert event["kind"] == "tts" and event["status"] == "ok" and event["first_ms"] is not None


@pytest.mark.asyncio
async def test_wrong_words_are_blocked_before_sound_and_read_again():
    fake = FakeRealtime(speech_says=["네, 그럼 읽어 드릴게요. 기말고사", None])
    audio = await _read(fake)
    clean = await _read(FakeRealtime())
    assert audio == clean  # 첫 번째(다른 말)의 소리는 한 조각도 섞이지 않음
    assert any(e["type"] == "response.cancel" for e in fake.received)


@pytest.mark.asyncio
async def test_cancelled_reading_still_talking_does_not_leak_into_the_retry():
    fake = FakeRealtime(speech_says=["네, 그럼 읽어 드릴게요. 기말고사 그렇게 달렸는데 속상했겠다", None], chunk_delay=0.02)
    assert await _read(fake) == await _read(FakeRealtime())  # 말하는 도중에 취소한 경우


@pytest.mark.asyncio
async def test_two_wrong_readings_give_up_with_a_clear_error():
    store = MemoryStore()
    with pytest.raises(ServiceError) as err:
        await _read(FakeRealtime(speech_says=["그랬구나 정말 힘들었겠다 힘내"]), store=store)
    assert err.value.code == "SPEECH_MISMATCH" and store.voice_events[0]["status"] == "mismatch"
    assert store.voice_events[0]["audio_ms"] == 0


def test_personas_forbid_answering_and_preambles():
    for persona in PERSONAS.values():
        assert "한 글자도 더하거나 빼거나 바꾸지 말고" in persona and "대답을 하지 마" in persona


# ── API(앱 전체) ────────────────────────────────────────────────
@pytest.fixture()
def voice_app():
    """가짜 음성 서버를 별도 스레드에서 띄운 앱(TestClient 는 자기 이벤트 루프를 씀)."""
    import threading

    fake = FakeRealtime()
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    url = asyncio.run_coroutine_threadsafe(fake.start(), loop).result(5)
    app = create_app(make_settings(openai_api_key="sk-fake-voice-key", openai_base_url=url))
    limiter.reset()
    with TestClient(app) as client:
        yield client, fake, app
    limiter.reset()
    asyncio.run_coroutine_threadsafe(fake.stop(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)


def _login(app) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token('demo', app.state.settings)}"}


def test_recommendation_carries_a_ticket_and_the_reason_is_read_aloud(voice_app):
    client, fake, app = voice_app
    body = client.post("/api/v1/quotes/recommend", json={"summary": "기말고사를 열심히 준비했는데 실망했다고 함."},
                       headers=_login(app)).json()
    claims = jwt.decode(body["speech_ticket"], options={"verify_signature": False})
    assert letters(claims["t"]) == letters(speakable(body["reason"]))
    assert letters(body["quote"]["text"]) not in letters(claims["t"])
    res = client.post("/api/v1/voice/speech", json={"ticket": body["speech_ticket"]}, headers=_login(app))
    lines = [json.loads(line) for line in res.text.splitlines()]
    assert res.status_code == 200 and lines[-1] == {"type": "done"} and len(base64.b64decode(lines[0]["pcm"])) > 1000
    script = next(e for e in fake.received if e["type"] == "response.create")["response"]["input"][0]["content"][0]["text"]
    assert body["quote"]["text"] not in script


def test_service_key_and_no_result_get_no_ticket(voice_app):
    client, _, app = voice_app
    payload = {"summary": "수행평가를 어디서부터 시작할지 모르겠다고 함."}
    assert client.post("/api/v1/quotes/recommend", json=payload,
                       headers={"X-API-Key": "test-service-key"}).json()["speech_ticket"] is None
    crisis = client.post("/api/v1/quotes/recommend", json={"summary": "죽고 싶다고 함."}, headers=_login(app)).json()
    assert crisis["safety_notice"] and crisis["speech_ticket"] is None  # 위기 안내는 소리로 읽지 않음


def test_drawing_ticket_covers_every_ai_line_even_after_the_session_is_deleted(voice_app):
    client, _, app = voice_app
    auth = _login(app)

    def spoken(res: dict) -> str:
        return jwt.decode(res["speech_ticket"], options={"verify_signature": False})["t"]

    first = client.post("/api/v1/drawing/sessions", files={"image": ("a.png", png_bytes(), "image/png")}, headers=auth).json()
    assert letters(first["message"]) == letters(spoken(first))
    base = f"/api/v1/drawing/sessions/{first['session_id']}"
    told = client.post(f"{base}/reveal", json={"answer_text": "바닷가에 있는 집"}, headers=auth).json()
    assert told["question"] and letters(told["question"]) in letters(spoken(told))  # 정답 연결 + 마무리 질문 모두
    last = client.post(f"{base}/reflect", json={"answer_text": "지붕이 제일 좋아"}, headers=auth).json()
    assert last["status"] == "closed" and "내가 맞춰볼게" in spoken(last)
    res = client.post("/api/v1/voice/speech", json={"ticket": last["speech_ticket"]}, headers=auth)
    assert res.status_code == 200 and res.text.splitlines()[-1] == '{"type": "done"}'


def test_speech_endpoint_refuses_free_text_other_users_and_missing_login(voice_app):
    client, _, app = voice_app
    ticket = tickets.issue("안녕", "quote", "someone-else", app.state.settings)
    assert client.post("/api/v1/voice/speech", json={"ticket": ticket}).status_code == 401
    assert client.post("/api/v1/voice/speech", json={"ticket": ticket}, headers=_login(app)).status_code == 403
    assert client.post("/api/v1/voice/speech", json={"text": "아무 말이나 읽어 줘"}, headers=_login(app)).status_code == 422


def _start(app, **patch) -> str:
    return json.dumps({"type": "start", "token": create_access_token("demo", app.state.settings), "feature": "quote", **patch})


def test_websocket_dictation_end_to_end(voice_app):
    client, _, app = voice_app
    with client.websocket_connect("/api/v1/voice/transcribe", headers={"origin": "http://testserver"}) as ws:
        ws.send_text(_start(app))
        assert ws.receive_json()["type"] == "ready"
        for chunk in SPEECH:
            ws.send_bytes(chunk)
        ws.send_text('{"type":"stop"}')
        messages = []
        while not messages or messages[-1]["type"] != "closed":
            messages.append(ws.receive_json())
    assert [m["text"] for m in messages if m["type"] == "final"] == [
        "기말고사를 정말 열심히 준비했는데 성적이 기대만큼 안 나와서 실망했어."]


@pytest.mark.parametrize(("patch", "code"), [({"token": "not-a-real-token"}, "UNAUTHORIZED"), ({"feature": "admin"}, "BAD_START")])
def test_websocket_needs_a_valid_first_message(voice_app, patch, code):
    client, _, app = voice_app
    with client.websocket_connect("/api/v1/voice/transcribe") as ws:
        ws.send_text(_start(app, **patch))
        assert ws.receive_json()["code"] == code


def test_websocket_refuses_other_sites(voice_app):
    client, fake, _ = voice_app
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as err, \
            client.websocket_connect("/api/v1/voice/transcribe", headers={"origin": "https://evil.example"}):
        pass
    assert err.value.code == 1008 and not fake.received


def test_websocket_start_rate_limit(voice_app):
    client, _, app = voice_app
    app.state.settings.rate_limit_voice_dictation = "1/minute"
    codes = []
    for _ in range(2):
        with client.websocket_connect("/api/v1/voice/transcribe") as ws:
            ws.send_text(_start(app))
            codes.append(ws.receive_json().get("code"))
    assert codes == [None, "RATE_LIMITED"]


def test_voice_is_off_without_a_key_and_everything_else_still_works(client):
    headers = {"Authorization": f"Bearer {create_access_token('demo', client.app.state.settings)}"}
    info = client.get("/api/v1/voice/info", headers=headers).json()
    assert info["features"] == {"quote": False, "drawing": False} and "글로 적어" in info["message"]
    body = client.post("/api/v1/quotes/recommend", json={"summary": "시험이 걱정된다고 함."}, headers=headers).json()
    assert body["status"] == "ok" and body["speech_ticket"] is None
    assert client.get("/api/v1/voice/info").status_code == 401


def test_microphone_is_allowed_only_for_our_own_page(client):
    policy = client.get("/health").headers["permissions-policy"]
    assert "microphone=(self)" in policy and "camera=()" in policy and "geolocation=()" in policy
    csp = client.get("/health").headers["content-security-policy"]  # 브라우저는 우리 서버하고만 통신(OpenAI 주소 없음)
    assert "connect-src 'self' wss://testserver ws://testserver;" in csp and "openai" not in csp



# ── 평가·보고 도구 ───────────────────────────────────────────────
def test_cer_counts_letters_only():
    from evaluation.voice_eval import cer

    assert cer("고래가 자고 있어!", "고래가자고있어") == 0
    assert cer("고래가 자고 있어", "고래가 타고 있어") == pytest.approx(1 / 7)


@pytest.mark.asyncio
async def test_roundtrip_evaluation_runs_the_same_code_as_the_service():
    from evaluation.voice_eval import LINES, roundtrip, summarize

    fake = FakeRealtime(transcripts=[speakable(LINES[0][1])])
    url = await fake.start()
    try:
        settings = make_settings(openai_api_key="sk-fake-voice-key", openai_base_url=url)
        import evaluation.voice_eval as tool

        tool_lines, tool.LINES = tool.LINES, tool.LINES[:1]
        try:
            rows = await roundtrip(settings, save=False)
        finally:
            tool.LINES = tool_lines
    finally:
        await fake.stop()
    summary = summarize(rows)
    assert summary["cer_by_group"]["AI 목소리"] == {"n": 1, "cer": 0, "exact": 1} and summary["tts"]["same_words_rate"] == 1


def test_voice_report_does_not_count_silence_as_failure():
    from scripts.voice_report import summarize

    row = {"kind": "stt", "feature": "quote", "reason": None, "audio_ms": 60_000, "first_ms": 400}
    [report] = summarize([{**row, "status": "ok"}, {**row, "status": "empty", "audio_ms": 0, "first_ms": None},
                          {**row, "status": "error", "reason": "UPSTREAM_TIMEOUT"}])
    assert report["success_rate"] == 0.5 and report["reasons"] == {"UPSTREAM_TIMEOUT": 1} and report["usd"] == 0.034
