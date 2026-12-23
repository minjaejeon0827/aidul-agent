"""음성 평가 — 받아쓰기 정확도(CER)와 낭독 일치율·첫 소리까지 걸린 시간(2026-12-23).

무엇을 재나:
    1) 왕복(기본)  : AI 글을 읽힌 소리를 다시 받아써서 비교합니다. 녹음 파일이 없어도 키·모델·망이 되는지 한 번에 확인.
                     (AI 목소리라 실제 아이 말보다 쉬움 — 정확도 근거로 쓰지 말 것)
    2) 녹음 파일   : evaluation/private/voice/manifest.csv 의 녹음을 받아써서 나이대별 글자 오류율(CER)을 냅니다.
                     아이 말은 어른보다 오류가 많다고 알려져 있어 나이대를 섞지 않고 따로 봅니다.
    3) 낭독        : 화면 글과 같은 말을 읽은 비율, 다시 읽힌 비율, 첫 소리까지 걸린 시간(중앙값·느린 쪽)

실행(실제 OpenAI 키가 필요하고 소액 과금 — 기본 왕복 5문장 약 0.02달러):
    python -m evaluation.voice_eval                          # 왕복
    python -m evaluation.voice_eval --recordings             # + 녹음 파일
    python -m evaluation.voice_eval --save-audio             # 낭독 소리를 WAV 로 저장(귀로 확인)
결과: reports/voice_eval.json · 화면 표

manifest.csv(UTF-8): file,reference,group,feature  예) s01.wav,꼬리가 길고 초록색이야,5-7세,drawing
    - WAV 16비트 모노(주파수는 자유 — 24kHz 로 바꿔 보냄). 녹음은 보호자 동의를 받은 것만, 저장소에 넣지 않습니다(.gitignore).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import statistics
import sys
import time
import wave
from array import array
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import Settings, get_settings
from app.voice.realtime import BYTES_PER_SECOND, RealtimeError
from app.voice.relay import RelayStats, TranscriptionRelay, open_transcriber
from app.voice.speaker import RealtimeSpeaker, SpeechMismatch
from app.voice.text import letters, speakable

logger = logging.getLogger("evaluation.voice")
PRIVATE = ROOT / "evaluation" / "private" / "voice"
FRAME = BYTES_PER_SECOND // 10  # 0.1초

# 화면에 실제로 나오는 말투(또래 반말·그림 놀이)로 고른 다섯 문장 — 숫자·질문·긴 글을 섞음
LINES = [
    ("quote", "기말고사 그렇게 달렸는데 속상했겠다. 이 문장으로 기세 풀충전하자!"),
    ("quote", "시작이 제일 어렵지? 한 걸음이면 된다는 말이 딱이라 데려왔어."),
    ("drawing", "와, 뭘 그린 걸까? 파란 물이 보이네! 바닷가를 그린 걸까?"),
    ("drawing", "아~ 고래가 자고 있는 그림이었구나! 그런데 이 그림을 그릴 때 기분이 어땠어?"),
    ("drawing", "지금 바로 어른에게 말해 줘. 112에 전화해도 돼."),
]


def edit_distance(a: str, b: str) -> int:
    """글자 단위 편집 거리."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def cer(reference: str, heard: str) -> float:
    """글자 오류율(띄어쓰기·문장부호 제외). 0 이면 완전히 같음."""
    ref = letters(reference)
    return edit_distance(ref, letters(heard)) / max(1, len(ref))


def read_wav(path: Path) -> bytes:
    """WAV(16비트 모노) → PCM16 24kHz.

    Raises:
        ValueError: 16비트 모노가 아님.
    """
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError(f"{path.name}: 16비트 모노 WAV 만 읽을 수 있어요(ffmpeg -i 원본 -ac 1 -sample_fmt s16 {path.name}).")
        rate, data = w.getframerate(), array("h", w.readframes(w.getnframes()))
    if rate == 24000:
        return data.tobytes()
    out = array("h")
    for i in range(int(len(data) * 24000 / rate)):  # 직선 보간(평가용으로 충분)
        x = i * rate / 24000
        k = int(x)
        right = data[min(k + 1, len(data) - 1)]
        out.append(int(data[k] + (right - data[k]) * (x - k)))
    return out.tobytes()


async def transcribe(settings: Settings, feature: str, pcm: bytes) -> tuple[str, RelayStats]:
    """소리를 실제 속도로 흘려보내 받아씁니다(서비스와 같은 중계 코드 사용)."""
    frames = [pcm[i:i + FRAME] for i in range(0, len(pcm), FRAME)]
    heard: list[str] = []

    async def receive() -> dict[str, Any]:
        if frames:
            await asyncio.sleep(0.1)
            return {"type": "websocket.receive", "bytes": frames.pop(0)}
        return {"type": "websocket.receive", "text": '{"type":"stop"}'}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "final":
            heard.append(message["text"])

    upstream = await open_transcriber(settings, feature, "voice-eval")
    try:
        stats = await TranscriptionRelay(settings, feature, upstream, receive, send).run()
    finally:
        await upstream.close()
    return " ".join(heard), stats


async def speak(settings: Settings, feature: str, text: str) -> tuple[bytes, int]:
    """낭독 소리와 첫 소리까지 걸린 시간(ms)."""
    started, first, audio = time.monotonic(), 0, b""
    async for chunk in RealtimeSpeaker(settings).stream(speakable(text), feature, "voice-eval"):
        first = first or int((time.monotonic() - started) * 1000)
        audio += chunk
    return audio, first


async def roundtrip(settings: Settings, save: bool) -> list[dict[str, Any]]:
    """AI 글 → 낭독 → 받아쓰기."""
    rows = []
    for number, (feature, text) in enumerate(LINES, 1):
        row: dict[str, Any] = {"kind": "roundtrip", "group": "AI 목소리", "reference": text}
        try:
            audio, row["tts_first_ms"] = await speak(settings, feature, text)
            row["tts"] = "ok"
            if save:
                PRIVATE.mkdir(parents=True, exist_ok=True)
                with wave.open(str(PRIVATE / f"tts_{number}.wav"), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(24000)
                    w.writeframes(audio)
            row["heard"], stats = await transcribe(settings, feature, audio)
            row |= {"cer": cer(speakable(text), row["heard"]), "stt_first_ms": stats.first_text_ms}
        except SpeechMismatch as exc:
            row["tts"] = f"mismatch({exc.score:.2f})"
        except RealtimeError as exc:
            row["error"] = exc.code
        rows.append(row)
    return rows


async def recordings(settings: Settings) -> list[dict[str, Any]]:
    """녹음 파일 받아쓰기."""
    manifest = PRIVATE / "manifest.csv"
    if not manifest.exists():
        logger.warning("%s 가 없어 녹음 평가를 건너뜁니다.", manifest)
        return []
    rows = []
    with manifest.open(encoding="utf-8-sig", newline="") as f:
        for item in csv.DictReader(f):
            row: dict[str, Any] = {"kind": "recording", "group": item["group"], "file": item["file"], "reference": item["reference"]}
            try:
                heard, stats = await transcribe(settings, item.get("feature") or "drawing", read_wav(PRIVATE / Path(item["file"]).name))
                row |= {"heard": heard, "cer": cer(item["reference"], heard), "stt_first_ms": stats.first_text_ms}
            except (RealtimeError, OSError, ValueError, wave.Error) as exc:
                row["error"] = str(getattr(exc, "code", exc))
            rows.append(row)
    return rows


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """나이대별 CER 과 낭독 지표."""
    groups: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if "cer" in row:
            groups[row["group"]].append(row["cer"])
    spoken = [r for r in rows if "tts" in r]
    first = sorted(r["tts_first_ms"] for r in spoken if r.get("tts") == "ok")
    return {"cer_by_group": {g: {"n": len(v), "cer": round(statistics.mean(v), 3), "exact": sum(x == 0 for x in v)}
                             for g, v in groups.items()},
            "tts": {"n": len(spoken), "same_words_rate": round(len(first) / len(spoken), 3) if spoken else None,
                    "first_audio_ms_median": statistics.median(first) if first else None,
                    "first_audio_ms_slowest": first[-1] if first else None},
            "errors": sum("error" in r for r in rows)}


async def run(args: argparse.Namespace) -> int:
    """평가 실행."""
    settings = get_settings()
    if not settings.openai_api_key.get_secret_value():
        logger.error("OPENAI_API_KEY 가 없습니다. backend/.env 를 확인하세요(값은 화면에 나오지 않습니다).")
        return 1
    rows = await roundtrip(settings, args.save_audio)
    if args.recordings:
        rows += await recordings(settings)
    summary = summarize(rows)
    out = ROOT / "reports" / "voice_eval.json"
    keep = [{k: v for k, v in r.items() if r["kind"] == "roundtrip" or k not in ("reference", "heard")} for r in rows]
    out.write_text(json.dumps({"summary": summary, "rows": keep}, ensure_ascii=False, indent=2), encoding="utf-8")  # 녹음의 글은 저장하지 않음
    for r in rows:
        print(f"[{r['group']}] CER {r['cer']:.0%}  {r['reference'][:30]} → {r['heard'][:40]}" if "cer" in r
              else f"[{r['group']}] 실패 {r.get('error') or r.get('tts')}  {r['reference'][:30]}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not summary["errors"] else 2


def main() -> int:
    """명령행 진입점."""
    parser = argparse.ArgumentParser(description="음성 평가(받아쓰기 정확도·낭독 일치)")
    parser.add_argument("--recordings", action="store_true", help="evaluation/private/voice/manifest.csv 녹음도 평가")
    parser.add_argument("--save-audio", action="store_true", help="낭독 소리를 evaluation/private/voice/tts_N.wav 로 저장")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
