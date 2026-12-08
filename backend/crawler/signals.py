"""수집기 프로세스의 '정리하고 멈추기' 신호 처리.

자동 수집 스케줄러(app/services/crawl_scheduler.py)는 수집기를 별도 프로세스로 띄우고,
시간 제한(기본 9분)·수집 시간대 종료(06:00)·서버 종료 때 아래 신호로 먼저 '정중하게' 멈추라고 알립니다.

- 리눅스·macOS: SIGTERM
- Windows: CTRL_BREAK_EVENT (프로세스 그룹으로 띄웠을 때 SIGBREAK 로 도착)

파이썬은 SIGTERM 을 받으면 기본적으로 finally 블록도 실행하지 않고 바로 끝납니다.
그러면 헤드리스 크롬·chromedriver 가 남아 메모리를 계속 차지하므로, 신호를 받으면 ``CrawlStopped`` 를 일으켜
``finally`` 에서 브라우저를 닫고(driver.quit) 실행 기록을 남긴 뒤 끝나게 합니다.

``CrawlStopped`` 는 ``BaseException`` 을 상속합니다. 수집 루프의 ``except Exception`` 에 잡혀
'소스 하나 실패'로 처리되고 다음 소스를 계속 수집하는 일이 없게 하기 위해서입니다.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
from types import FrameType

logger = logging.getLogger(__name__)

STOP_EXIT_CODE = 143  # 128 + SIGTERM(15): 셸 관례상 '종료 신호로 멈춤'


class CrawlStopped(BaseException):
    """스케줄러(또는 운영자)가 수집을 멈추라고 신호를 보냈을 때."""


def _raise_stopped(signum: int, _frame: FrameType | None) -> None:
    """신호 처리기: 다음 파이썬 명령에서 CrawlStopped 를 일으킵니다."""
    logger.warning("멈춤 신호 수신(signal=%s) — 브라우저를 닫고 기록을 남긴 뒤 끝냅니다.", signum)
    raise CrawlStopped(f"signal {signum}")


def install_stop_handlers() -> list[str]:
    """SIGTERM(리눅스·macOS)·SIGBREAK(Windows) 처리기를 등록합니다.

    Returns:
        등록한 신호 이름 목록. 메인 스레드가 아니면(테스트에서 스레드로 부를 때) 아무것도 하지 않습니다.
    """
    installed: list[str] = []
    try:
        if threading.current_thread() is not threading.main_thread():
            return installed
        names = ["SIGTERM"] + (["SIGBREAK"] if sys.platform == "win32" else [])
        for name in names:
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, _raise_stopped)
                installed.append(name)
            except (OSError, ValueError):
                logger.warning("신호 처리기 등록 실패: %s", name)
        return installed
    finally:
        logger.debug("멈춤 신호 처리기: %s", installed or "없음")
