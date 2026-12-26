"""음성 기능 사용 보고(읽기 전용) — 성공률·걸린 시간·사용량·예상 비용.

voice_events 표(글·소리·아이디 없음)만 읽습니다. 언제 보나: 출시 첫 주 매일, 그 뒤 주 1회.

사용:
    python scripts/voice_report.py                 # 최근 7일
    python scripts/voice_report.py --days 30 --json reports/voice_report.json

판단 기준(처음 값 — 실제 기록을 보고 조정):
    받아쓰기 성공률 95% 이상 · 낭독 일치(mismatch) 5% 이하 · 첫 소리 p95 3초 이하 · 하루 사용이 상한의 80% 이하
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

os.environ.setdefault("ENV", "development")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("voice_report")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))  # scripts/ 에서 직접 실행해도 app 패키지를 찾도록

# 분당 달러(2026-12-23 OpenAI 요금표 기준 — 바뀌면 여기만 고침)
USD_PER_MINUTE = {"stt": 0.017, "tts": 0.024}


def percentile(values: list[int], q: float) -> int | None:
    """정렬된 값의 분위수(가까운 순위)."""
    return values[min(len(values) - 1, int(len(values) * q))] if values else None


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """기록 → (종류·화면)별 요약."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["kind"], row["feature"]), []).append(row)
    out = []
    for (kind, feature), items in sorted(groups.items()):
        count = {s: sum(r["status"] == s for r in items) for s in ("ok", "empty", "mismatch", "limited", "error")}
        tried = len(items) - count["empty"]  # 말소리가 없던 연결은 실패로 세지 않음
        first = sorted(r["first_ms"] for r in items if r["first_ms"] is not None)
        minutes = sum(r["audio_ms"] for r in items) / 60_000
        reasons: dict[str, int] = {}
        for r in items:
            if r["status"] in ("error", "limited") and r["reason"]:
                reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
        out.append({"kind": kind, "feature": feature, "count": len(items), **count,
                    "success_rate": round(count["ok"] / tried, 3) if tried else None,
                    "first_ms_p50": percentile(first, 0.5), "first_ms_p95": percentile(first, 0.95),
                    "reused": sum(r["reason"] in ("kept", "part_kept") for r in items),  # 만들어 둔 소리를 쓴 낭독(그림 놀이)
                    "minutes": round(minutes, 1), "usd": round(minutes * USD_PER_MINUTE[kind], 3), "reasons": reasons})
    return out


def main() -> int:
    """표를 읽어 요약을 출력합니다."""
    parser = argparse.ArgumentParser(description="음성 기능 사용 보고(읽기 전용)")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()

    from app.core.config import get_settings
    from app.db.mysql import MySQLPool

    try:
        pool = MySQLPool.instance(get_settings())
        since = (datetime.now(UTC) - timedelta(days=args.days)).replace(tzinfo=None)
        rows = pool.fetch_all("SELECT kind, feature, status, reason, audio_ms, first_ms FROM voice_events "
                              "WHERE created_at_utc >= %s ORDER BY event_id DESC LIMIT 200000", (since,))
    except Exception as exc:  # noqa: BLE001 — 어떤 접속 오류든 고칠 곳을 한 줄로 안내
        logger.error("DB 를 읽지 못했습니다(%s). backend/.env 의 MYSQL_* 값과 연결을 확인하세요.", type(exc).__name__)
        return 1
    finally:
        MySQLPool.reset()
    report = summarize(rows)
    if not report:
        print(f"최근 {args.days}일 음성 사용 기록이 없습니다.")
    for r in report:
        name = "받아쓰기" if r["kind"] == "stt" else "낭독"
        print(f"{name:5} {r['feature']:8} {r['count']:5}건  성공 {r['success_rate'] if r['success_rate'] is not None else '-'}  "
              f"첫 응답 p50 {r['first_ms_p50']}ms · p95 {r['first_ms_p95']}ms  {r['minutes']}분  약 ${r['usd']}  소리 다시 씀 {r['reused']}건  실패 이유 {r['reasons'] or '-'}")
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
