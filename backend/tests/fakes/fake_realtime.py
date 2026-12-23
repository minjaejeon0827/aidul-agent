"""가짜 OpenAI Realtime 서버 — 실제 WebSocket 으로 문서에 적힌 이벤트 순서를 흉내 냅니다(인터넷·키 없이).

확인하려는 것은 '우리 쪽이 규약대로 보내고, 규약대로 온 것을 바르게 다루는가'입니다. 실제 모델의 인식률·목소리는
이 서버로 알 수 없습니다(실측: evaluation/voice_eval.py).

직접 띄우기(브라우저로 눌러 볼 때):
    python -m tests.fakes.fake_realtime 8899
    OPENAI_BASE_URL=http://127.0.0.1:8899/v1 OPENAI_API_KEY=fake LLM_PROVIDER=offline uvicorn app.main:app
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import math
import struct
import sys
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import Request, Response, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

SCRIPTED = ["기말고사를 정말 열심히 준비했는데", " 성적이 기대만큼 안 나와서", " 실망했어."]


def tone(ms: int, freq: float = 440.0) -> bytes:
    """PCM16 24kHz 사인파(가짜 목소리)."""
    n = 24 * ms
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * freq * i / 24000))) for i in range(n))


@dataclass
class FakeRealtime:
    """동작을 바꿀 수 있는 가짜 서버.

    Attributes:
        transcripts: 한마디마다 돌려줄 글(차례로, 다 쓰면 마지막 것 반복).
        reject_hints: True 면 delay·prompt·keywords 가 있는 설정을 거절(문서와 실제가 다를 때).
        http_status: 연결을 거절할 HTTP 코드.
        speech_says: 낭독이 실제로 말할 글 목록(None = 요청한 글 그대로). 다른 말을 하는 모델 흉내.
        chunk_delay: 낭독 조각 사이 쉬는 시간.
    """

    transcripts: list[str] = field(default_factory=lambda: ["".join(SCRIPTED)])
    reject_hints: bool = False
    http_status: int | None = None
    speech_says: list[str | None] = field(default_factory=lambda: [None])
    chunk_delay: float = 0.0
    completed_delay: float = 0.0
    received: list[dict[str, Any]] = field(default_factory=list)
    headers: list[dict[str, str]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    _server: Any = None

    async def start(self, port: int = 0) -> str:
        """서버를 띄우고 ``http://127.0.0.1:포트/v1`` 을 돌려줍니다."""
        self._server = await serve(self._handle, "127.0.0.1", port, process_request=self._gate)
        host, real = self._server.sockets[0].getsockname()[:2]
        return f"http://{host}:{real}/v1"

    async def stop(self) -> None:
        """서버를 닫습니다."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def _gate(self, connection: ServerConnection, request: Request) -> Response | None:
        self.headers.append({k.lower(): v for k, v in request.headers.raw_items()})
        self.queries.append(urlsplit(request.path).query)
        if self.http_status:
            return connection.respond(HTTPStatus(self.http_status), "no\n")
        return None

    async def _handle(self, ws: ServerConnection) -> None:
        query = parse_qs(urlsplit(ws.request.path).query)
        await self._send(ws, "session.created", session={"id": "sess_fake"})
        if query.get("intent") == ["transcription"]:
            await self._transcription(ws)
        else:
            await self._speech(ws)

    @staticmethod
    async def _send(ws: ServerConnection, kind: str, **body: Any) -> None:
        await ws.send(json.dumps({"type": kind, "event_id": "evt", **body}, ensure_ascii=False))

    # ── 전사 ────────────────────────────────────────────────────
    async def _transcription(self, ws: ServerConnection) -> None:
        turn, buffered, spoken = 0, 0, 0
        pieces: list[str] = []
        async for raw in ws:
            event = json.loads(raw)
            self.received.append({k: v for k, v in event.items() if k != "audio"})
            kind = event["type"]
            if kind == "session.update":
                hints = event["session"]["audio"]["input"]["transcription"]
                if self.reject_hints and {"delay", "prompt", "keywords"} & set(hints):
                    await self._send(ws, "error", error={"type": "invalid_request_error", "code": "unsupported_parameter",
                                                         "param": "session.audio.input.transcription.delay"})
                    continue
                await self._send(ws, "session.updated", session=event["session"])
            elif kind == "input_audio_buffer.append":
                buffered += len(base64.b64decode(event["audio"]))
                text = self.transcripts[min(turn, len(self.transcripts) - 1)]
                pieces = pieces or [text[i:i + 6] for i in range(0, len(text), 6)]
                if spoken < len(pieces) - 1 and buffered >= (spoken + 1) * 9600:  # 0.2초마다 한 조각(마지막은 완료 때)
                    await self._send(ws, "conversation.item.input_audio_transcription.delta", item_id=f"item_{turn}",
                                     content_index=0, delta=pieces[spoken])
                    spoken += 1
            elif kind == "input_audio_buffer.clear":
                buffered, spoken, pieces = 0, 0, []
                await self._send(ws, "input_audio_buffer.cleared")
            elif kind == "input_audio_buffer.commit":
                if buffered < 4800:
                    await self._send(ws, "error", error={"type": "invalid_request_error",
                                                         "code": "input_audio_buffer_commit_empty"})
                    continue
                text, item = self.transcripts[min(turn, len(self.transcripts) - 1)], f"item_{turn}"
                await self._send(ws, "input_audio_buffer.committed", item_id=item)
                turn, buffered, spoken, pieces = turn + 1, 0, 0, []
                if self.completed_delay:
                    await asyncio.sleep(self.completed_delay)
                await self._send(ws, "conversation.item.input_audio_transcription.completed", item_id=item,
                                 content_index=0, transcript=text)

    # ── 낭독 ────────────────────────────────────────────────────
    async def _speech(self, ws: ServerConnection) -> None:
        attempt = 0
        speaking: asyncio.Task[None] | None = None
        async for raw in ws:
            event = json.loads(raw)
            self.received.append(event)
            if event["type"] == "session.update":
                await self._send(ws, "session.updated", session=event["session"])
            elif event["type"] == "response.create":
                script = event["response"]["input"][0]["content"][0]["text"].split("<script>\n")[1].split("\n</script>")[0]
                says = self.speech_says[min(attempt, len(self.speech_says) - 1)]
                attempt += 1
                speaking = asyncio.create_task(self._say(ws, f"resp_{attempt}", says if says is not None else script))
            elif event["type"] == "response.cancel":
                if speaking is None or speaking.done():  # 이미 끝난 응답을 취소하면 오류로 알려 줌
                    await self._send(ws, "error", error={"type": "invalid_request_error", "code": "response_cancel_not_active"})
                    continue
                speaking.cancel()
                await self._send(ws, "response.done", response={"id": f"resp_{attempt}", "status": "cancelled"})

    async def _say(self, ws: ServerConnection, rid: str, text: str) -> None:
        with contextlib.suppress(ConnectionClosed):  # 듣던 쪽이 먼저 끊음
            await self._say_all(ws, rid, text)

    async def _say_all(self, ws: ServerConnection, rid: str, text: str) -> None:
        await self._send(ws, "response.created", response={"id": rid})
        for i in range(0, len(text), 4):
            await self._send(ws, "response.output_audio_transcript.delta", response_id=rid, delta=text[i:i + 4])
            await self._send(ws, "response.output_audio.delta", response_id=rid,
                             delta=base64.b64encode(tone(240, 330 + 20 * (i % 7))).decode())
            await asyncio.sleep(self.chunk_delay)
        await self._send(ws, "response.done", response={"id": rid, "status": "completed"})


async def _main(port: int) -> None:
    fake = FakeRealtime(transcripts=["".join(SCRIPTED), "바닷가에 있는 집이야.", "가족이랑 바닷가에 간 날"], chunk_delay=0.03)
    print("fake realtime", await fake.start(port), flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main(int(sys.argv[1]) if len(sys.argv) > 1 else 8899))
