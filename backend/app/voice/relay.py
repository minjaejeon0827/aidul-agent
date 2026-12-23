"""받아쓰기 중계 — 브라우저 WebSocket 과 OpenAI 전사 WebSocket 사이.

브라우저 → 서버
    바이너리                      : PCM16 모노 24kHz 소리 조각(말하는 동안만 보냄)
    {"type":"commit"}             : 한마디 끝(브라우저가 조용해진 것을 보고 보냄 — 이 모델은 서버 VAD 를 지원하지 않음)
    {"type":"stop"}               : 듣기 끝(남은 소리를 마무리하고 닫음)
서버 → 브라우저
    {"type":"ready","max_seconds":50}
    {"type":"delta","turn":1,"text":"기말고사"}   지금까지 들은 글(조각이 아니라 이어 붙인 전체 — 화면은 바꿔 쓰기만 하면 됨)
    {"type":"final","turn":1,"text":"기말고사를 망쳤어."}
    {"type":"closed","reason":"done|limit|idle"} / {"type":"error","code":"…","message":"…"}

시간: Cloud Run 의 요청 제한(이 프로젝트 60초)이 WebSocket 에도 걸리므로 한 연결은 50초까지만 씁니다. 더 말하면 브라우저가
한마디가 끝난 틈에 새 연결로 이어 갑니다(배포 설정을 바꾸지 않음).

디자인 패턴:
    - 중재자(Mediator): 두 소켓은 서로를 모르고, 순서·제한·끝맺음은 이 클래스가 정합니다.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings
from app.voice.realtime import BYTES_PER_MS, BYTES_PER_SECOND, PCM_FORMAT, RealtimeError, RealtimeSocket, error_code
from app.voice.text import clean_transcript

logger = logging.getLogger(__name__)

MIN_COMMIT_BYTES = 100 * BYTES_PER_MS  # 이보다 짧은 소리는 전사 서버가 거절
MAX_FRAME_BYTES = 64 * 1024  # 소리 조각 하나(약 1.3초)
MAX_CONTROL_CHARS = 200
FINISH_WAIT_S = 4.0  # 끝낸 뒤 마지막 글을 기다리는 시간

TRANSCRIPTION = "conversation.item.input_audio_transcription"
# 자주 나오는 낱말 힌트(필수 출력이 아니라 참고) — 개인정보·감정 낱말은 넣지 않음
STT_HINTS: dict[str, dict[str, Any]] = {
    "quote": {"prompt": "한국 청소년이 학교생활, 친구, 진로 고민을 편하게 이야기하는 짧은 말.",
              "keywords": ["수행평가", "기말고사", "모의고사", "내신", "단톡방", "수학여행"]},
    "drawing": {"prompt": "어린아이가 자기가 그린 그림을 짧게 설명하는 말.",
                "keywords": ["공룡", "로봇", "무지개", "바닷가", "장수풍뎅이"]},
}

Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


class BrowserGone(Exception):
    """브라우저가 먼저 끊음(정상 상황 — 탭 닫기·토글 끄기)."""


@dataclass
class RelayStats:
    """사용 기록용 숫자(글·소리 없음)."""

    audio_bytes: int = 0
    turns: int = 0
    chars: int = 0
    first_text_ms: int | None = None
    reason: str = "done"
    failed_turns: int = 0

    @property
    def audio_ms(self) -> int:
        """전사 서버로 보낸 소리 길이."""
        return self.audio_bytes // BYTES_PER_MS


def transcription_session(settings: Settings, feature: str, minimal: bool = False) -> dict[str, Any]:
    """전사 세션 설정 이벤트.

    Args:
        settings: 모델·지연 설정.
        feature: quote | drawing(낱말 힌트).
        minimal: True 면 힌트·지연 없이(선택 항목을 서버가 거절했을 때의 대비책).
    """
    transcription: dict[str, Any] = {"model": settings.voice_stt_model, "languages": ["ko"]}
    if not minimal:
        transcription |= STT_HINTS[feature]
        if settings.voice_stt_delay:
            transcription["delay"] = settings.voice_stt_delay
    return {"type": "session.update", "session": {"type": "transcription", "audio": {"input": {
        "format": PCM_FORMAT, "transcription": transcription, "turn_detection": None}}}}


async def open_transcriber(settings: Settings, feature: str, safety_id: str) -> RealtimeSocket:
    """전사 연결을 열고 설정까지 마칩니다.

    ``delay`` 는 안내 문서(지원)와 SDK 설명(다른 모델 전용)이 서로 달라, 거절되면 필수 항목만으로 한 번 더 설정합니다.

    Raises:
        RealtimeError: 연결·설정 실패.
    """
    socket = await RealtimeSocket.open(settings, "intent=transcription", safety_id)
    try:
        for minimal in (False, True):
            await socket.send(transcription_session(settings, feature, minimal))
            try:
                await socket.expect("session.updated", settings.voice_connect_timeout_s)
                return socket
            except RealtimeError as exc:
                if exc.code != "UPSTREAM_REJECTED" or minimal:
                    raise
                logger.warning("전사 설정 거절(%s) — 필수 항목만으로 다시 설정", exc.detail)
        raise RealtimeError("UPSTREAM_REJECTED")  # 도달하지 않음(위에서 return/raise)
    except BaseException:
        await socket.close()
        raise


@dataclass
class TranscriptionRelay:
    """받아쓰기 한 연결의 중재자."""

    settings: Settings
    feature: str
    upstream: RealtimeSocket
    receive: Receive
    send: Send
    stats: RelayStats = field(default_factory=RelayStats)

    def __post_init__(self) -> None:
        """진행 상태 초기화."""
        self._pending = 0  # 아직 마무리(commit)하지 않은 소리
        self._awaiting = 0  # 마지막 글을 기다리는 한마디 수
        self._turns: dict[str, int] = {}  # item_id → 화면 순서(처음 본 순서 = 말한 순서)
        self._partial: dict[str, str] = {}
        self._settled = asyncio.Event()
        self._settled.set()
        self._started = time.monotonic()
        self._first_audio: float | None = None

    async def run(self) -> RelayStats:
        """브라우저가 멈추거나 제한 시간이 될 때까지 중계합니다.

        Raises:
            RealtimeError: 음성 서버 쪽 문제.
            BrowserGone: 브라우저가 먼저 끊음.
        """
        await self.send({"type": "ready", "max_seconds": self.settings.voice_stt_max_s})
        down = asyncio.create_task(self._downlink())
        up = asyncio.create_task(self._uplink())
        try:
            done, _ = await asyncio.wait({up, down}, timeout=self.settings.voice_stt_max_s,
                                         return_when=asyncio.FIRST_COMPLETED)
            if down in done:
                down.result()  # 음성 서버가 먼저 끊김 → 예외 전달
            if up in done:
                self.stats.reason = up.result()
            else:
                up.cancel()
                self.stats.reason = "limit"
            await self._commit()
            waiter = asyncio.create_task(self._settled.wait())
            await asyncio.wait({waiter, down}, timeout=FINISH_WAIT_S, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            await self.send({"type": "closed", "reason": self.stats.reason})
            return self.stats
        finally:
            for task in (up, down):
                task.cancel()
            await asyncio.gather(up, down, return_exceptions=True)
            logger.info("받아쓰기 중계 끝 기능=%s 이유=%s 소리=%dms 한마디=%d", self.feature, self.stats.reason,
                        self.stats.audio_ms, self.stats.turns)

    # ── 브라우저 → 음성 서버 ─────────────────────────────────────────
    async def _uplink(self) -> str:
        """소리·명령을 받아 전달합니다. 끝난 이유를 돌려줍니다."""
        while True:
            try:
                message = await asyncio.wait_for(self.receive(), timeout=self.settings.voice_stt_idle_s)
            except TimeoutError:
                return "idle"
            if message.get("type") == "websocket.disconnect":
                raise BrowserGone
            data = message.get("bytes")
            if data:
                await self._audio(data)
                continue
            kind = self._control(message.get("text"))
            if kind == "commit":
                await self._commit()
            elif kind == "stop":
                return "done"

    @staticmethod
    def _control(text: str | None) -> str:
        """명령 메시지 종류(모르는 형식은 무시)."""
        if not text or len(text) > MAX_CONTROL_CHARS:
            return ""
        try:
            body = json.loads(text)
            return str(body.get("type", "")) if isinstance(body, dict) else ""
        except ValueError:
            return ""

    async def _audio(self, data: bytes) -> None:
        """소리 조각 검사 후 전달. 실제 시간보다 많이 보내면(비용 공격) 버립니다."""
        if len(data) % 2 or len(data) > MAX_FRAME_BYTES:
            raise RealtimeError("BAD_AUDIO")
        now = time.monotonic()
        self._first_audio = self._first_audio or now
        allowed = (now - self._started + 6.0) * BYTES_PER_SECOND  # 연결 전 모아 둔 소리(최대 몇 초)까지 허용
        if self.stats.audio_bytes + len(data) > allowed:
            raise RealtimeError("BAD_AUDIO")
        self.stats.audio_bytes += len(data)
        self._pending += len(data)
        await self.upstream.send({"type": "input_audio_buffer.append", "audio": base64.b64encode(data).decode("ascii")})

    async def _commit(self) -> None:
        """한마디를 마무리합니다(너무 짧으면 버림)."""
        if self._pending < MIN_COMMIT_BYTES:
            if self._pending:
                await self.upstream.send({"type": "input_audio_buffer.clear"})
            self._pending = 0
            return
        self._pending = 0
        self._awaiting += 1
        self._settled.clear()
        await self.upstream.send({"type": "input_audio_buffer.commit"})

    # ── 음성 서버 → 브라우저 ─────────────────────────────────────────
    async def _downlink(self) -> None:
        """전사 이벤트를 화면용 메시지로 바꿔 보냅니다."""
        prompt = STT_HINTS[self.feature]["prompt"]
        while True:
            event = await self.upstream.recv()
            kind = event.get("type", "")
            item = str(event.get("item_id") or "")
            if kind == f"{TRANSCRIPTION}.delta":
                self._partial[item] = self._partial.get(item, "") + str(event.get("delta") or "")
                text = clean_transcript(self._partial[item], prompt)
                if text:
                    self._mark_first_text()
                    await self.send({"type": "delta", "turn": self._turn(item), "text": text})
            elif kind == f"{TRANSCRIPTION}.completed":
                text = clean_transcript(str(event.get("transcript") or ""), prompt)
                if text:
                    self._mark_first_text()
                    self.stats.turns += 1
                    self.stats.chars += len(text)
                await self.send({"type": "final", "turn": self._turn(item), "text": text})
                self._partial.pop(item, None)
                self._one_settled()
            elif kind == f"{TRANSCRIPTION}.failed":
                logger.warning("한마디 받아쓰기 실패 code=%s", (event.get("error") or {}).get("code"))
                self.stats.failed_turns += 1
                await self.send({"type": "final", "turn": self._turn(item), "text": self._partial.pop(item, "").strip(),
                                 "failed": True})
                self._one_settled()
            elif kind == "error":
                code = error_code(event)
                detail = str((event.get("error") or {}).get("code"))
                if "commit_empty" in detail or "buffer" in detail:  # 소리가 너무 짧음 — 계속 들음
                    logger.info("빈 한마디 무시 code=%s", detail)
                    self._one_settled()
                    continue
                logger.error("받아쓰기 오류 code=%s", detail)
                raise RealtimeError(code, detail)

    def _turn(self, item: str) -> int:
        """화면 순서 번호(1부터)."""
        return self._turns.setdefault(item, len(self._turns) + 1)

    def _one_settled(self) -> None:
        """마지막 글 하나를 받음."""
        self._awaiting = max(0, self._awaiting - 1)
        if self._awaiting == 0:
            self._settled.set()

    def _mark_first_text(self) -> None:
        """첫 글자까지 걸린 시간(첫 소리 기준)."""
        if self.stats.first_text_ms is None and self._first_audio is not None:
            self.stats.first_text_ms = int((time.monotonic() - self._first_audio) * 1000)
