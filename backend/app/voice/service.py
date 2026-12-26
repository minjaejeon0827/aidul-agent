"""음성 서비스 — 퍼사드(Facade).

라우터는 네 가지만 압니다: ``info``(쓸 수 있나) · ``ticket``(낭독 이용권) · ``transcribe``(받아쓰기 중계) · ``speak``(낭독).

여러 사용자를 위한 제한(한 사람·한 서버가 전부를 쓰지 못하게):
    - 동시 사용: 서버 프로세스마다 받아쓰기 VOICE_STT_CONCURRENCY, 낭독 VOICE_TTS_CONCURRENCY(기다리지 않고 바로 안내).
    - 한 계정은 같은 서버에서 받아쓰기 PER_USER 개까지(넘으면 가장 오래된 연결을 닫음 — 새로 고침 뒤 막히지 않고, 데모 계정을
      여러 명이 함께 써도 서로 끊지 않음. 화면이 연결을 이어 갈 때 잠깐 2개가 겹치는 것도 허용).
    - 하루 상한: voice_events 합계로 서버 여러 대가 함께 지킴(비용 상한 — 기본 받아쓰기 300분·낭독 120분).
기록: 길이·글자 수·걸린 시간·성공 여부만(글·소리·아이디 없음).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import AsyncIterator, Coroutine
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Literal

from app.core.config import Settings
from app.core.errors import ServiceError
from app.db.store import DataStore
from app.graphs.common import EventBus
from app.graphs.speech_graph import SpeechGraphBuilder
from app.voice import tickets
from app.voice.realtime import BYTES_PER_MS, RealtimeError
from app.voice.relay import BrowserGone, Receive, RelayStats, Send, TranscriptionRelay, open_transcriber
from app.voice.speaker import KeptAudio, PhraseSpeaker, RealtimeSpeaker, SpeechMismatch, SpeechSynthesizer

logger = logging.getLogger(__name__)

Feature = Literal["quote", "drawing"]
KST = timezone(timedelta(hours=9))
RETENTION_DAYS = 90
PER_USER = 4  # 한 계정의 동시 받아쓰기
BUSY = "지금 음성 기능을 쓰는 사람이 많아요. 잠시 뒤에 다시 하거나 글로 적어 주세요."
OFF = "지금은 음성 기능을 쓸 수 없어요. 글로 적어 주세요."
DAILY = "오늘 쓸 수 있는 음성 시간이 끝났어요. 내일 다시 쓰거나 글로 적어 주세요."


def safety_id(subject: str) -> str:
    """OpenAI 에 보내는 사용자 구분 해시(아이디 원문 없음, 128자 이하)."""
    return hashlib.sha256(f"voice-user:{subject}".encode()).hexdigest()[:32]


class VoiceService:
    """받아쓰기·낭독 퍼사드."""

    def __init__(self, settings: Settings, store: DataStore, events: EventBus,
                 speaker: SpeechSynthesizer | None = None) -> None:
        """설정·저장소·이벤트를 받고 낭독 전략을 고릅니다(시험에서는 가짜 낭독기 주입)."""
        self.settings = settings
        self.store = store
        self.speaker: SpeechSynthesizer = speaker or PhraseSpeaker(RealtimeSpeaker(settings), settings.voice_phrase_keep_s)
        self._graph = SpeechGraphBuilder(events).build()
        self._stt_active: list[tuple[str, asyncio.Task[Any] | None]] = []  # (아이디, 연결) — 오래된 순
        self._tts_active = 0
        self._tasks: set[asyncio.Task[Any]] = set()
        self._last_purge = 0.0

    # ── 쓸 수 있나 ───────────────────────────────────────────────
    def enabled(self, feature: str) -> bool:
        """이 화면에서 음성 기능을 쓸 수 있는지(키·스위치·기능 목록)."""
        s = self.settings
        return bool(s.voice_enabled and s.openai_api_key.get_secret_value() and feature in s.voice_features_set)

    def info(self) -> dict[str, Any]:
        """화면이 버튼을 그릴 때 쓰는 정보(모델 이름·한도 — 키 없음)."""
        return {"features": {f: self.enabled(f) for f in ("quote", "drawing")}, "stt_model": self.settings.voice_stt_model,
                "tts_model": self.settings.voice_tts_model, "sample_rate": 24000, "max_seconds": self.settings.voice_stt_max_s,
                "message": None if any(self.enabled(f) for f in ("quote", "drawing")) else OFF}

    async def _check_daily(self, kind: str) -> None:
        """하루 상한 확인(한국 시각 기준 하루).

        Raises:
            ServiceError: 상한을 넘음(429).
        """
        limit = self.settings.voice_daily_stt_minutes if kind == "stt" else self.settings.voice_daily_tts_minutes
        if limit <= 0:
            return
        midnight = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            used_ms = await self.store.arun("voice_audio_ms", kind, midnight.astimezone(UTC))
        except Exception:  # 기록을 못 읽어도 기능은 씀(동시 사용·속도 제한은 그대로)
            logger.warning("음성 사용량 조회 실패 — 하루 상한 확인을 건너뜀", exc_info=True)
            return
        if used_ms >= limit * 60_000:
            logger.warning("음성 하루 상한 도달 kind=%s 사용=%d분 상한=%d분", kind, used_ms // 60_000, limit)
            raise ServiceError(429, "VOICE_DAILY_LIMIT", DAILY)

    # ── 낭독 이용권 ──────────────────────────────────────────────
    async def ticket(self, text: str | None, feature: Feature, subject: str, request_id: str = "",
                     quote_text: str = "") -> str | None:
        """화면에 나가는 AI 글을 검증하고 낭독 이용권을 만듭니다. 읽을 수 없으면 None(글만 보여 줌)."""
        if not text or not self.enabled(feature):
            return None
        try:
            state = await self._graph.ainvoke({"request_id": request_id, "feature": feature, "text": text,
                                               "quote_text": quote_text, "trace": []})
            if state.get("status") != "ok":
                return None
            return tickets.issue(state["speech"], feature, subject, self.settings)
        except Exception:  # 음성은 덧붙는 기능 — 실패해도 추천·놀이 응답은 그대로 나감
            logger.exception("낭독 이용권 만들기 실패")
            return None

    # ── 받아쓰기 ────────────────────────────────────────────────
    async def transcribe(self, receive: Receive, send: Send, feature: Feature, subject: str) -> None:
        """브라우저 소리를 받아 글로 돌려줍니다(끝날 때까지 기다림).

        Raises:
            ServiceError: 꺼짐(503)·동시 사용 초과(429)·하루 상한(429).
            RealtimeError: 음성 서버 문제.
        """
        if not self.enabled(feature):
            raise ServiceError(503, "VOICE_OFF", OFF)
        await self._check_daily("stt")
        me = asyncio.current_task()
        slot = (subject, me)
        mine = [s for s in self._stt_active if s[0] == subject]
        if len(mine) >= PER_USER:
            self._stt_active.remove(mine[0])
            if mine[0][1] is not None:
                mine[0][1].cancel()
        if len(self._stt_active) >= self.settings.voice_stt_concurrency:
            self._record("stt", feature, "limited", "busy")
            raise ServiceError(429, "VOICE_BUSY", BUSY)
        self._stt_active.append(slot)
        stats = RelayStats()
        status, reason, upstream = "ok", None, None
        try:
            upstream = await open_transcriber(self.settings, feature, safety_id(subject))
            relay = TranscriptionRelay(self.settings, feature, upstream, receive, send, stats)
            await relay.run()
            status = "ok" if stats.turns else "empty"
            reason = stats.reason
        except BrowserGone:
            status, reason = ("ok" if stats.turns else "empty"), "browser_gone"
        except RealtimeError as exc:
            status, reason = "error", exc.code
            raise
        except asyncio.CancelledError:
            status, reason = "error", "cancelled"
            raise
        finally:
            if slot in self._stt_active:
                self._stt_active.remove(slot)
            if upstream is not None:
                await upstream.close()
            if stats.audio_bytes or status == "error":
                self._record("stt", feature, status, reason, audio_ms=stats.audio_ms, chars=stats.chars,
                             turns=stats.turns, first_ms=stats.first_text_ms)

    # ── 낭독 ───────────────────────────────────────────────────
    async def speak(self, ticket: str, subject: str) -> AsyncIterator[bytes]:
        """이용권의 글을 읽습니다(확인된 소리 조각을 차례로).

        Raises:
            ServiceError: 이용권 문제(403·410)·꺼짐·동시 사용 초과·하루 상한·합성 실패(502).
        """
        ticket_data = tickets.redeem(ticket, subject, self.settings)
        if not self.enabled(ticket_data.feature):
            raise ServiceError(503, "VOICE_OFF", OFF)
        await self._check_daily("tts")
        if self._tts_active >= self.settings.voice_tts_concurrency:
            self._record("tts", ticket_data.feature, "limited", "busy")
            raise ServiceError(429, "VOICE_BUSY", BUSY)
        self._tts_active += 1
        started, first_ms, sent, kept = time.monotonic(), None, 0, 0
        status, reason = "ok", None
        try:
            async for chunk in self.speaker.stream(ticket_data.text, ticket_data.feature, safety_id(subject)):
                first_ms = first_ms if first_ms is not None else int((time.monotonic() - started) * 1000)
                if isinstance(chunk, KeptAudio):
                    kept += len(chunk)
                else:
                    sent += len(chunk)  # 새로 만든 소리만 사용량(하루 상한·비용)에 셈
                yield chunk
            if kept:
                reason = "part_kept" if sent else "kept"
        except SpeechMismatch as exc:
            status, reason = "mismatch", f"score_{exc.score:.2f}"
            raise ServiceError(502, "SPEECH_MISMATCH", "소리로 읽지 못했어요. 화면의 글을 봐 주세요.") from exc
        except RealtimeError as exc:
            status, reason = "error", exc.code
            raise ServiceError(502, exc.code, exc.message) from exc
        except (asyncio.CancelledError, GeneratorExit):
            reason = "stopped"  # 사용자가 끄거나 다음 화면으로 넘어감(오류 아님)
            raise
        finally:
            self._tts_active -= 1
            self._record("tts", ticket_data.feature, status, reason, audio_ms=sent // BYTES_PER_MS,
                         chars=len(ticket_data.text), turns=1, first_ms=first_ms)
            logger.info("낭독 끝 기능=%s 결과=%s 첫 소리=%sms 새로 만든 소리=%dms 다시 쓴 소리=%dms", ticket_data.feature, status,
                        first_ms, sent // BYTES_PER_MS, kept // BYTES_PER_MS)

    # ── 기록 ───────────────────────────────────────────────────
    def _record(self, kind: str, feature: str, status: str, reason: str | None, *, audio_ms: int = 0, chars: int = 0,
                turns: int = 0, first_ms: int | None = None) -> None:
        """사용 기록 1행을 뒤에서 저장합니다(응답을 늦추지 않음). 한 시간에 한 번 90일 지난 기록을 지웁니다."""
        row = {"kind": kind, "feature": feature, "status": status, "reason": (reason or "")[:40] or None,
               "audio_ms": audio_ms, "chars": chars, "turns": turns, "first_ms": first_ms,
               "model": (self.settings.voice_stt_model if kind == "stt" else self.settings.voice_tts_model)[:40]}
        self._background(self._save(row))

    async def _save(self, row: dict[str, Any]) -> None:
        """기록 저장 + 오래된 기록 정리(실패해도 음성 기능은 계속)."""
        try:
            await self.store.arun("add_voice_event", row)
            if time.monotonic() - self._last_purge > 3600:
                self._last_purge = time.monotonic()
                await self.store.arun("purge_voice_events", datetime.now(UTC) - timedelta(days=RETENTION_DAYS))
        except Exception:
            logger.exception("음성 사용 기록 저장 실패")

    def _background(self, coro: Coroutine[Any, Any, Any]) -> None:
        """뒤 작업(참조를 잡아 두어 중간에 사라지지 않게)."""
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
