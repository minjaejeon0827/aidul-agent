"""웹크롤러 자동 수집을 '웹 서버 밖'에서 실행하는 진입점(외부 작업 스케줄러용).

웹 서버(FastAPI)를 켜 두면 서버 안의 자동 수집 스케줄러(app/services/crawl_scheduler.py)가 알아서 돌기 때문에
이 명령을 칠 필요가 없습니다. 아래처럼 웹 서버와 따로 수집을 돌리고 싶을 때만 씁니다.

    - 운영(GCP): 웹 이미지에는 수집기·크롬이 없으므로 Cloud Scheduler(매일 00:00~05:50, 10분마다)가
      Cloud Run Job 을 깨우고, Job 이 ``python -m crawler.auto_run`` 을 한 번 실행합니다(deploy/gcp/crawler_job.sh).
    - Windows 작업 스케줄러: PC 를 켜 두되 웹 서버는 끄고 싶을 때(docs/RUN_GUIDE.md §8).
    - 수집 전용 서버·컨테이너: ``--loop`` 로 웹 서버 없이 스케줄러만 계속 돌립니다.

어느 방법으로 실행해도 '무엇을 수집할지' 고르는 규칙·DB 기록(crawl_runs·crawl_source_state)·별도 프로세스 실행은
웹 서버 안 스케줄러와 똑같은 코드를 씁니다. 같은 시간 칸은 slot_key UNIQUE 로 한 번만 실행되므로
웹 서버 안 스케줄러와 외부 스케줄러를 함께 켜 두어도 중복 수집되지 않습니다.

사용(backend 폴더에서):
    python -m crawler.auto_run            # 지금이 수집 시간대(기본 00:00~06:00)면 이번 칸 실행, 아니면 아무것도 안 함
    python -m crawler.auto_run --force    # 시간대와 상관없이 지금 한 칸 실행(테스트·시연용, 기록에 manual 로 남음)
    python -m crawler.auto_run --loop     # 웹 서버 없이 스케줄러만 계속(멈추려면 Ctrl+C)
    python -m crawler.auto_run --status   # 최근 자동 수집 기록 요약(JSON)

종료 코드: 0 정상(수집·대조 완료, 일부 실패, 할 일 없음, 다른 곳이 이미 실행, 시간대 밖) · 1 실패·시간 초과
          · 2 설정 문제(MySQL 아님 등) — Cloud Run Job 은 0 이 아니면 '실패한 실행'으로 표시합니다.

마지막 확인 기록(2026-12-18):
    실행할 때마다(할 일이 없어 '쉼'이어도) ``reports/crawler_status.json`` 의 ``auto_run`` 구역에 '언제 · 무엇을 · 왜'를
    한 줄로 남깁니다. 예전에는 '쉼'이 DB 에도 화면에도 남지 않아, 운영 12-18 00:20 이후 작품 찾기가 기준 때문에 밤새
    쉬었는데도 「연동 상태」·「웹크롤러」에서는 멈춘 것(시스템 오류)처럼 보였습니다. 운영(GCP)에서는 이 파일이 웹 서비스와
    같은 버킷에 있어 「연동 상태」 '웹크롤러' 줄에 그대로 보이고, 기록이 오래되면 'Cloud Scheduler 가 깨우지 않음'으로 알려 줍니다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import socket
import sys
import time
from typing import Any

logger = logging.getLogger("crawler.auto_run")

OK_STATUSES = {"done", "partial", "idle", "skipped", "claimed_elsewhere"}
TICK_FIELDS = ("trigger", "task", "status", "sources", "reason", "message", "run_id", "config", "next_due")
TEXT_LIMIT = 300  # 화면에 보여 줄 이유·메시지 최대 글자 수(값·본문은 들어 있지 않음)


def remember_tick(tick: dict[str, Any], code: int, window: str | None = None) -> None:
    """이번 확인 결과를 ``crawler_status.json`` 의 ``auto_run`` 구역에 남깁니다(실패해도 수집 결과에는 영향 없음).

    Args:
        tick: run_tick 이 돌려준 요약(또는 오류 요약). 비밀값·본문은 들어 있지 않습니다.
        code: 이번 실행의 종료 코드(0 정상 · 1 실패 · 2 설정 문제).
        window: 수집 시간대 설명(예: 00:00~06:00 Asia/Seoul, 10분마다).
    """
    from crawler.status import now_iso, record

    started = time.monotonic()
    try:
        payload: dict[str, Any] = {k: tick[k] for k in TICK_FIELDS if tick.get(k) not in (None, "", [])}
        for key in ("reason", "message"):
            if key in payload:
                payload[key] = str(payload[key])[:TEXT_LIMIT]
        payload.update(at=now_iso(), exit_code=int(code), host=socket.gethostname()[:80])
        # Cloud Run Job 이 넣어 주는 작업·실행 이름(콘솔·로그에서 같은 실행을 찾을 때) — 내 PC 에서는 없음
        for key, env in (("job", "CLOUD_RUN_JOB"), ("execution", "CLOUD_RUN_EXECUTION")):
            if os.environ.get(env):
                payload[key] = os.environ[env][:80]
        if window:
            payload["window"] = window
        record("auto_run", payload)
    except Exception:  # 넓게 잡음 — 기록 실패가 실행 결과(종료 코드)를 바꾸지 않게
        logger.warning("마지막 확인 기록을 남기지 못했어요", exc_info=True)
    finally:
        logger.debug("마지막 확인 기록 %.0fms", (time.monotonic() - started) * 1000)


def _install_stop(scheduler: Any) -> None:
    """SIGTERM(Cloud Run Job 시간 초과·docker stop)·Ctrl+C 를 받으면 수집기를 정리하고 멈추게 합니다."""
    def _handler(signum: int, _frame: Any) -> None:
        """신호를 받으면 스케줄러에 '멈춰 달라'고 알립니다(수집기는 모은 결과를 저장하고 끝남)."""
        logger.warning("멈춤 신호 %s — 수집기를 정리하고 끝냅니다.", signum)
        scheduler.request_stop()

    names = ["SIGTERM", "SIGINT"] + (["SIGBREAK"] if sys.platform == "win32" else [])
    for name in names:
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handler)
        except (OSError, ValueError):
            logger.debug("신호 처리기 등록 실패: %s", name)


async def run_tick(scheduler: Any, force: bool) -> tuple[int, dict[str, Any]]:
    """지금 칸을 한 번 실행합니다.

    Args:
        scheduler: 켜진 CrawlScheduler.
        force: True 면 시간대와 상관없이 지금 실행(trigger=manual).

    Returns:
        (종료 코드, 이번 칸 요약)
    """
    now = scheduler.clock()
    window = scheduler.config.window
    if force:
        tick = await scheduler.run_once("manual", now)
    else:
        slot = window.current_slot(now)
        if slot is None:
            message = f"지금은 수집 시간대({window.describe()})가 아니에요. 바로 실행하려면 --force 를 붙이세요."
            logger.info(message)
            return 0, {"status": "outside_window", "message": message}
        tick = await scheduler.run_once("schedule", slot)
    code = 0 if tick.get("status") in OK_STATUSES else 1
    return code, tick


async def run_loop(scheduler: Any) -> None:
    """웹 서버 없이 스케줄러 반복을 돌립니다(멈춤 신호가 오면 정리하고 끝)."""
    await scheduler.start()
    try:
        await scheduler.wait()
    finally:
        await scheduler.stop()


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description="웹크롤러 자동 수집(외부 작업 스케줄러·수집 전용 서버용)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="시간대와 상관없이 지금 한 칸 실행")
    mode.add_argument("--loop", action="store_true", help="웹 서버 없이 스케줄러를 계속 실행")
    mode.add_argument("--status", action="store_true", help="최근 자동 수집 기록 요약만 출력")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    from app.core.config import get_settings
    from app.db.mysql import MySQLPool
    from app.services.crawl_scheduler import create_crawl_scheduler

    settings = get_settings()
    once = not (args.status or args.loop)  # 한 칸 실행(Cloud Run Job·작업 스케줄러)만 '마지막 확인'을 남김
    try:
        if not settings.use_mysql:
            logger.error("USE_MYSQL=true 가 아니에요. 자동 수집 결과는 MySQL 에 저장합니다.")
            if once:
                remember_tick({"status": "config_error", "reason": "USE_MYSQL=true 가 아니에요."}, 2)
            return 2
        pool = MySQLPool.instance(settings)
        pool.apply_schema()  # 자동 수집 표(crawl_runs 등)가 없으면 만듦(CREATE TABLE IF NOT EXISTS, 멱등)
        scheduler = create_crawl_scheduler(settings, pool=pool)
        if args.status:
            overview = asyncio.run(scheduler.overview())
            print(json.dumps({"scheduler": scheduler.snapshot(), "recent": overview}, ensure_ascii=False, indent=1,
                             default=str))
            return 0
        if not scheduler.enabled:
            logger.error("자동 수집을 실행할 수 없어요: %s", scheduler.disabled_reason)
            remember_tick({"status": "config_error", "reason": scheduler.disabled_reason}, 2)
            return 2
        _install_stop(scheduler)
        if args.loop:
            logger.info("웹 서버 없이 자동 수집 스케줄러를 돌립니다: %s (멈추려면 Ctrl+C)",
                        scheduler.snapshot()["window"])
            asyncio.run(run_loop(scheduler))
            return 0
        code, tick = asyncio.run(run_tick(scheduler, force=args.force))
        print(json.dumps(tick, ensure_ascii=False, default=str))
        remember_tick(tick, code, scheduler.snapshot().get("window"))
        return code
    except Exception as exc:
        logger.exception("자동 수집 실행 실패")
        if once:
            from crawler.status import short_error

            remember_tick({"status": "error", "message": f"자동 수집 실행 실패 — {short_error(exc)}"}, 1)
        return 1
    finally:
        try:
            MySQLPool.reset()
        except Exception:  # noqa: BLE001 — 종료 정리 실패는 결과에 영향 없음
            logger.debug("MySQL 풀 정리 실패", exc_info=True)
        logger.info("crawler.auto_run 종료")


if __name__ == "__main__":
    raise SystemExit(main())
