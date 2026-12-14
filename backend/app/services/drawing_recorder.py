"""그림 놀이 대화 기록기 — 언어 상호작용 개선용 데이터(김재희 님 의견: 언어 촉진·데이터 수집).

무엇을 남기나(MySQL ``drawing_turns``·``drawing_dialogues``):
    - 모든 세션: 차례 순서·누가(ai/child)·무슨 차례(guess·hint·reveal·reflect …)·글자 수·형태소/명사 수·가드 판정·엔진·지연
    - **보호자가 동의한 세션만**: 대화 글자(아이 말은 Presidio 로 이름·전화·학교/학급 등을 가린 뒤)
남기지 않는 것: 그림(원본·정제본), 파일명, 사용자 아이디(세션 소유자는 해시로 Redis 에만 TTL 동안).

쓰는 곳: 질문 종류별 대답 비율, 힌트 주고받기 횟수, 아이 말 길이 같은 **서비스 전체 통계**로 대화 설계를 고칩니다.
아이 한 명을 평가·진단하는 데 쓰지 않습니다(제안서: 그림 실력·심리·발달 해석 금지).

기록 실패는 놀이를 멈추지 않습니다(로그만). 보관 기간(``DRAWING_TURN_RETENTION_DAYS``)이 지나면 한 시간에 한 번 지웁니다.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from app.rag.tokenizer import KoreanTokenizer

logger = logging.getLogger(__name__)


def language_counts(text: str) -> tuple[int, int]:
    """(형태소 수, 명사 수) — 아이 차례 통계용. 실패하면 (0, 0)."""
    try:
        tokenizer = KoreanTokenizer.instance()
        morphs = tokenizer.morphs(text)
        nouns = [m for m, tag in morphs if tag.startswith("NN")]
        return len(morphs), len(nouns)
    except Exception:
        logger.warning("형태소 세기 실패", exc_info=True)
        return 0, 0


class DrawingTurnRecorder:
    """대화 차례·요약 기록(Repository 앞의 얇은 서비스)."""

    def __init__(self, store: Any, retention_days: int = 180) -> None:
        """데이터 저장소(MemoryStore/MySQLStore)·보관 일수."""
        self.store = store
        self.retention_days = max(1, int(retention_days))
        self._last_purge = 0.0

    def build_turn(self, ctx: Any, speaker: str, kind: str, text: str, *, verdict: str = "pass",
                   engine: str | None = None, latency_ms: int | None = None) -> dict[str, Any]:
        """차례 한 줄을 만듭니다(동의가 없으면 글자는 비움). ctx.turn_no 를 1 늘립니다."""
        ctx.turn_no += 1
        morphs, nouns = language_counts(text) if speaker == "child" and text else (0, 0)
        return {"session_id": ctx.session_id, "turn_no": ctx.turn_no, "speaker": speaker, "kind": kind,
                "text": text[:300] if (ctx.consent and text) else None, "char_len": len(text or ""),
                "morph_count": morphs, "noun_count": nouns, "verdict": verdict, "engine": engine,
                "latency_ms": latency_ms, "created_at_utc": datetime.now(timezone.utc)}

    async def save_turns(self, rows: list[dict[str, Any]]) -> None:
        """차례 저장(실패해도 놀이는 계속)."""
        if not rows:
            return
        try:
            await self.store.arun("add_drawing_turns", rows)
            await self._maybe_purge()
        except Exception:
            logger.exception("그림 대화 기록 저장 실패(놀이는 계속)")

    async def save_summary(self, ctx: Any, *, engine: str | None, closed: bool, started_at: datetime | None = None) -> None:
        """세션 요약 저장."""
        try:
            child = [t for t in ctx.transcript if t.get("speaker") == "child"]
            spoken = [t for t in child if t.get("kind") in ("hint", "reveal", "reflect")]  # 버튼 말고 직접 말한 것
            meta = {
                "session_id": ctx.session_id, "consent": ctx.consent, "question_type": ctx.question_type,
                "outcome": ctx.outcome, "guesses_used": len(ctx.guesses), "hints_given": len(ctx.hints),
                "child_turns": len(child), "child_chars": sum(len(t.get("text", "")) for t in spoken),
                "reflection_answered": any(t.get("kind") == "reflect" for t in child), "engine": engine,
                "closed_at_utc": datetime.now(timezone.utc) if closed else None,
            }
            if started_at is not None:
                meta["started_at_utc"] = started_at
            await self.store.arun("upsert_drawing_dialogue", meta)
        except Exception:
            logger.exception("그림 대화 요약 저장 실패(놀이는 계속)")

    async def _maybe_purge(self) -> None:
        """한 시간에 한 번 보관 기간이 지난 기록을 지웁니다."""
        now = time.monotonic()
        if now - self._last_purge < 3600:
            return
        self._last_purge = now
        try:
            before = datetime.now(timezone.utc) - timedelta(days=self.retention_days)
            removed = await self.store.arun("purge_drawing_turns", before)
            if removed:
                logger.info("오래된 그림 대화 기록 %d줄 삭제", removed)
        except Exception:
            logger.exception("그림 대화 기록 정리 실패")
