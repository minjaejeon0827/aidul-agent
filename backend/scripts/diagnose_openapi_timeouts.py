"""공공 Open API 실패·시간 초과 진단(읽기 전용) — E2E 2차 F-06.

E2E 2차 보고서: 이번 달 419건 중 150건(36%)이 시간 초과, 12-17 226건 중 90건, 12-18 191건 중 60건.
같은 날 16:05 연동 점검에서는 18종 모두 응답했으므로, 코드(제한 시간·재시도)를 바꾸기 전에
'언제·어느 API·어떤 이유로' 실패했는지부터 나눠 봅니다. 12-18 오후 고정 IP(egress) 수정 전 기록이 대부분이면
이미 고쳐진 문제이고, 수정 뒤에도 특정 API·시간대에 몰려 있을 때만 그 API 의 제한 시간·재시도를 손봅니다.

사용(운영 DB 는 읽기만 — INSERT·UPDATE 없음):
    python scripts/diagnose_openapi_timeouts.py --since 2026-12-01 --cutoff "2026-12-18 14:00"
    python scripts/diagnose_openapi_timeouts.py --since 2026-12-19 --json reports/openapi_timeouts.json

출력:
    1) 전후 비교: cutoff(고정 IP 수정 시각, KST) 이전·이후의 호출 수·실패 수·시간 초과 수·비율
    2) API × 이유: 실패가 많은 순
    3) 시간대(KST 0~23시) × 실패 수
    4) 판단: 수정 뒤 실패율이 기준(기본 5%) 이하면 '조치 불필요', 넘으면 API 별 제한 시간 조정 후보
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

os.environ.setdefault("ENV", "development")
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("diagnose_openapi_timeouts")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))  # scripts/ 에서 직접 실행해도 app 패키지를 찾도록

KST = ZoneInfo("Asia/Seoul")
TIMEOUT_REASONS = ("timeout", "upstream_timeout", "read_timeout", "connect_timeout")


def to_utc(text: str) -> datetime:
    """'YYYY-MM-DD' 또는 'YYYY-MM-DD HH:MM'(KST) → DB 비교용 UTC naive datetime."""
    fmt = "%Y-%m-%d %H:%M" if " " in text.strip() else "%Y-%m-%d"
    local = datetime.strptime(text.strip(), fmt).replace(tzinfo=KST)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def summarize(rows: list[dict[str, Any]], cutoff_utc: datetime | None, threshold: float) -> dict[str, Any]:
    """호출 행(called_at_utc·source·status·reason) → 전후 비교·API×이유·시간대 표·판단.

    Args:
        rows: openapi_calls 에서 읽은 행.
        cutoff_utc: 고정 IP 수정 시각(UTC). 없으면 전후 비교를 하지 않음.
        threshold: '조치 필요'로 볼 수정 뒤 실패율(0~1).

    Returns:
        진단 결과 사전(JSON 으로 저장 가능).
    """
    def bucket() -> dict[str, int]:
        return {"calls": 0, "failure": 0, "timeout": 0}

    periods = {"before": bucket(), "after": bucket()}
    by_api: dict[tuple[str, str], int] = {}
    by_hour = [0] * 24
    for r in rows:
        at = r["called_at_utc"]
        side = "after" if cutoff_utc is None or at >= cutoff_utc else "before"
        periods[side]["calls"] += 1
        if r["status"] != "failure":
            continue
        reason = str(r.get("reason") or "error")
        periods[side]["failure"] += 1
        if reason in TIMEOUT_REASONS:
            periods[side]["timeout"] += 1
        if side == "after":
            key = (str(r["source"]), reason)
            by_api[key] = by_api.get(key, 0) + 1
            by_hour[at.replace(tzinfo=timezone.utc).astimezone(KST).hour] += 1
    for p in periods.values():
        p["failure_rate"] = round(p["failure"] / p["calls"], 3) if p["calls"] else 0.0
    after = periods["after"]
    worst = sorted(by_api.items(), key=lambda kv: -kv[1])[:10]
    verdict = ("조치 불필요 — 수정 뒤 실패율이 기준 이하(이전 실패는 고정 IP 수정 전 기록)"
               if after["failure_rate"] <= threshold else
               "조치 필요 — 아래 API 의 제한 시간(OPENAPI_TIMEOUT_S)·재시도를 그 API 만 조정 후보로")
    return {"periods": periods, "after_by_api_reason": [{"source": s, "reason": r, "failures": n} for (s, r), n in worst],
            "after_by_hour_kst": by_hour, "threshold": threshold, "verdict": verdict}


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점(운영 DB 읽기 전용)."""
    parser = argparse.ArgumentParser(description="공공 Open API 실패·시간 초과 진단(읽기 전용)")
    parser.add_argument("--since", required=True, help="시작 날짜(KST) 예: 2026-12-01")
    parser.add_argument("--until", default=None, help="끝 날짜(KST, 이 날 0시 전까지). 비우면 지금까지")
    parser.add_argument("--cutoff", default=None, help="고정 IP(egress) 수정 시각(KST) 예: '2026-12-18 14:00'")
    parser.add_argument("--threshold", type=float, default=0.05, help="수정 뒤 '조치 필요' 실패율 기준(기본 0.05)")
    parser.add_argument("--json", type=Path, default=None, help="결과를 JSON 파일로도 저장")
    args = parser.parse_args(argv)
    pool = None
    try:
        from app.core.config import get_settings
        from app.db.mysql import MySQLPool

        lo = to_utc(args.since)
        hi = to_utc(args.until) if args.until else datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=1)
        pool = MySQLPool.instance(get_settings())
        rows = pool.fetch_all(
            "SELECT called_at_utc, source, status, reason FROM openapi_calls "
            "WHERE called_at_utc >= %s AND called_at_utc < %s ORDER BY called_at_utc", (lo, hi))
        result = summarize(rows, to_utc(args.cutoff) if args.cutoff else None, args.threshold)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
            logger.info("진단 결과 저장 → %s", args.json)
        if result["periods"]["after"]["failure_rate"] > args.threshold:
            logger.warning("수정 뒤 실패율 %.1f%% — 기준 %.1f%% 초과", result["periods"]["after"]["failure_rate"] * 100,
                           args.threshold * 100)
        return 0
    except ValueError as exc:
        logger.error("날짜 형식 오류: %s (예: 2026-12-01 또는 '2026-12-18 14:00')", exc)
        return 2
    except Exception:
        logger.exception("진단 실패(MySQL 연결·권한 확인)")
        return 1
    finally:
        logger.info("진단 종료 rows=%s", "읽음" if pool else "없음")


if __name__ == "__main__":
    raise SystemExit(main())
