"""컨테이너 시작 프로그램 — FastAPI(uvicorn) + (선택) 같은 컨테이너의 Celery 워커(2026-12-17).

왜 필요한가요?
    GCP Cloud Run 에는 Docker Compose 의 ``worker`` 같은 '두 번째 서버'가 없어서, 지금까지 운영은
    ``JOB_RUNNER=background``(카드 이미지 작업을 웹 프로세스 안 BackgroundTasks 로)로만 돌았습니다.
    이 프로그램은 같은 컨테이너 안에서 웹 서버와 Celery 워커를 함께 켜고 지켜봅니다.

    - 항상: uvicorn — 예전 Dockerfile CMD 와 똑같은 인자(PORT·FORWARDED_ALLOW_IPS·UVICORN_WORKERS·
      UVICORN_WORKER_HEALTHCHECK_S). 그래서 Docker Compose 의 api(이 이미지 CMD 그대로)는 예전과 같게 동작합니다.
    - ``RUN_CELERY_WORKER=true`` 일 때만: 웹이 포트를 연 뒤(시작 확인 통과 뒤) Celery 워커 1개를 낮은 우선순위로 켬.
      워커가 죽으면 잠시 뒤 다시 켜고(10분에 5번까지), 그래도 안 되면 웹은 그대로 두고 워커만 포기합니다.
      FastAPI 는 워커가 없으면 자동으로 BackgroundTasks 로 처리하므로(AdaptiveJobRunner) 서비스는 멈추지 않습니다.
    - 웹(uvicorn)이 끝나면 워커도 끝내고 같은 종료 코드로 나갑니다(시작 실패를 Cloud Run 이 그대로 알게).
    - SIGTERM(Cloud Run 이 인스턴스를 내릴 때) → 두 프로세스에 전달하고 8초 안에 끝나지 않으면 강제 종료.

보안:
    - 셸을 쓰지 않고 인자 목록으로 실행(운영체제 명령어 삽입 방지). 값은 숫자·정해진 글자만 받습니다.
    - 비밀값을 인자·로그에 넣지 않습니다(브로커 주소 등은 앱이 환경 변수에서 직접 읽음).
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import signal
import socket
import subprocess  # nosec B404 — 고정된 프로그램(uvicorn·celery)을 인자 목록으로만 실행
import sys
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field

logger = logging.getLogger("aidul.serve")

STOP_GRACE_S = 8.0          # Cloud Run 은 SIGTERM 뒤 10초 안에 SIGKILL — 그 안에 정리
READY_WAIT_S = 300.0        # 웹이 포트를 열 때까지 워커 시작을 미루는 최대 시간(시작 확인 기본 240초 + 여유)
RESTART_LIMIT = 5           # 워커 재시작 한도(RESTART_WINDOW_S 안에서)
RESTART_WINDOW_S = 600.0
RESTART_DELAY_S = 5.0
POLL_S = 0.5


def _int_env(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    """숫자 환경 변수(범위 밖·숫자 아님이면 기본값 — 인자에 이상한 글자가 들어가지 않게)."""
    raw = (env.get(name) or "").strip()
    try:
        value = int(raw) if raw else default
        if not low <= value <= high:
            raise ValueError(raw)
        return value
    except ValueError:
        logger.warning("%s=%r 는 %d~%d 숫자가 아니라 기본값 %d 을 씁니다", name, raw, low, high, default)
        return default


def _flag(env: Mapping[str, str], name: str) -> bool:
    """true/1/yes/on 이면 True."""
    return (env.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}


def uvicorn_argv(env: Mapping[str, str]) -> list[str]:
    """예전 Dockerfile CMD 와 같은 uvicorn 인자.

    Args:
        env: 환경 변수.

    Returns:
        실행 인자 목록.
    """
    allow = (env.get("FORWARDED_ALLOW_IPS") or "*").strip() or "*"
    if not re.fullmatch(r"[0-9A-Fa-f.:/,* ]+", allow):  # IP·CIDR·'*' 만
        logger.warning("FORWARDED_ALLOW_IPS 형식이 이상해 '127.0.0.1' 로 씁니다")
        allow = "127.0.0.1"
    return [
        "uvicorn", "app.main:app", "--host", "0.0.0.0",  # nosec B104 — 컨테이너 안(Cloud Run·Compose 가 앞에서 막음)
        "--port", str(_int_env(env, "PORT", 8080, 1, 65535)),
        "--proxy-headers", f"--forwarded-allow-ips={allow}",
        "--workers", str(_int_env(env, "UVICORN_WORKERS", 2, 1, 16)),
        "--timeout-worker-healthcheck", str(_int_env(env, "UVICORN_WORKER_HEALTHCHECK_S", 30, 5, 300)),
        "--no-server-header",
    ]


def worker_name(env: Mapping[str, str]) -> str:
    """Celery 워커 이름 — Cloud Run 인스턴스마다 달라야 「연동 상태」의 워커 수가 맞음(리비전 + 무작위 6자)."""
    where = re.sub(r"[^A-Za-z0-9.-]", "-", env.get("K_REVISION") or socket.gethostname() or "local")[:60]
    return f"aidul@{where}-{secrets.token_hex(3)}"


def celery_argv(env: Mapping[str, str]) -> list[str]:
    """같은 컨테이너의 Celery 워커 인자(스레드 풀 — 프로세스 1개라 메모리가 적음).

    Args:
        env: 환경 변수.

    Returns:
        실행 인자 목록.
    """
    return [
        "celery", "-A", "app.tasks.celery_app.celery_app", "worker", "--loglevel=INFO",
        "--pool=threads", "--concurrency", str(_int_env(env, "CELERY_CONCURRENCY", 2, 1, 8)),
        "--without-gossip", "--without-mingle", "--without-heartbeat",  # 인스턴스끼리 잡담 줄이기(PING 은 그대로 됨)
        "-n", worker_name(env),
    ]


def port_open(port: int, timeout: float = 0.5) -> bool:
    """127.0.0.1:port 가 연결을 받으면 True(웹 준비 신호 — uvicorn 은 앱 시작이 끝난 뒤 포트를 엶)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _lower_priority() -> None:
    """워커 프로세스 우선순위를 낮춤(사용자 요청을 먼저 처리)."""
    try:
        os.nice(5)
    except OSError:
        pass


@dataclass
class Supervisor:
    """uvicorn 과 Celery 워커를 켜고 지켜보는 작은 관리자."""

    env: Mapping[str, str]
    web: subprocess.Popen | None = None
    worker: subprocess.Popen | None = None
    stopping: bool = False
    worker_enabled: bool = False
    worker_given_up: bool = False
    restarts: deque = field(default_factory=deque)
    next_worker_start: float = 0.0
    started_at: float = field(default_factory=time.monotonic)

    def start_web(self) -> None:
        """uvicorn 시작."""
        argv = uvicorn_argv(self.env)
        logger.info("웹 서버 시작: %s", " ".join(argv[:2] + argv[4:6] + argv[8:10]))
        self.web = subprocess.Popen(argv)  # nosec B603 — 고정 프로그램·검증된 숫자 인자

    def start_worker(self) -> None:
        """Celery 워커 시작(낮은 우선순위)."""
        argv = celery_argv(self.env)
        concurrency = argv[argv.index("--concurrency") + 1] if "--concurrency" in argv else "?"
        logger.info("Celery 워커 시작(같은 컨테이너): 동시 %s개 · 이름 %s", concurrency, argv[-1])
        self.worker = subprocess.Popen(argv, preexec_fn=_lower_priority)  # nosec B603  # noqa: PLW1509

    def handle_signal(self, signum: int, _frame: object) -> None:
        """SIGTERM·SIGINT → 정리 시작."""
        if not self.stopping:
            logger.info("종료 신호(%s) — 웹 서버·워커를 정리합니다", signal.Signals(signum).name)
        self.stopping = True

    def _stop_all(self) -> None:
        """두 프로세스에 SIGTERM, 시간 안에 안 끝나면 SIGKILL."""
        procs = [p for p in (self.worker, self.web) if p is not None and p.poll() is None]
        for proc in procs:
            try:
                proc.terminate()
            except OSError:
                pass
        deadline = time.monotonic() + STOP_GRACE_S
        for proc in procs:
            try:
                proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                logger.warning("%s 가 %.0f초 안에 끝나지 않아 강제 종료", proc.args[0], STOP_GRACE_S)
                proc.kill()

    def _worker_failed(self, now: float, why: str) -> None:
        """워커가 멈췄거나 켜지지 못함 → 한도 안이면 잠시 뒤 다시, 넘으면 포기(웹은 그대로)."""
        self.worker = None
        while self.restarts and now - self.restarts[0] > RESTART_WINDOW_S:
            self.restarts.popleft()
        if len(self.restarts) >= RESTART_LIMIT:
            logger.error("Celery 워커가 %d분 안에 %d번 멈춰 다시 켜지 않아요(%s). 카드 작업은 FastAPI 안에서 처리돼요",
                         int(RESTART_WINDOW_S // 60), RESTART_LIMIT, why)
            self.worker_given_up = True
            return
        logger.warning("Celery 워커가 멈췄어요(%s) — %.0f초 뒤 다시 켬", why, RESTART_DELAY_S)
        self.restarts.append(now)
        self.next_worker_start = now + RESTART_DELAY_S

    def _tick_worker(self, now: float) -> None:
        """워커를 켤 때가 됐으면 켜고, 죽었으면 한도 안에서 다시 켬. 워커 문제로 웹을 멈추지 않음."""
        if not self.worker_enabled or self.worker_given_up or self.stopping:
            return
        if self.worker is not None:
            code = self.worker.poll()
            if code is not None:
                self._worker_failed(now, f"종료 코드 {code}")
            return
        if now < self.next_worker_start:
            return
        port = _int_env(self.env, "PORT", 8080, 1, 65535)
        if port_open(port) or now - self.started_at > READY_WAIT_S:
            try:
                self.start_worker()
            except (OSError, ValueError) as exc:   # celery 실행 파일 없음 등 — 워커만 실패로 셈
                self._worker_failed(now, f"시작 실패 {type(exc).__name__}")

    def run(self) -> int:
        """시작 → 지켜보기 → 정리. 종료 코드는 웹 서버의 것."""
        self.worker_enabled = _flag(self.env, "RUN_CELERY_WORKER")
        code = 1
        try:
            self.start_web()
            if self.worker_enabled:
                logger.info("RUN_CELERY_WORKER=true — 웹이 준비되면 같은 컨테이너에 Celery 워커를 켭니다")
            while True:
                if self.stopping:
                    code = 0
                    break
                if self.web is None:  # start_web 이 실패하면 예외로 이미 나감 — 방어용
                    raise RuntimeError("웹 서버 프로세스가 없어요")
                web_code = self.web.poll()
                if web_code is not None:
                    code = web_code
                    logger.log(logging.ERROR if web_code else logging.INFO, "웹 서버 종료(코드 %s) — 워커도 정리합니다", web_code)
                    break
                self._tick_worker(time.monotonic())
                time.sleep(POLL_S)
            return code
        except Exception:
            logger.exception("시작 프로그램 오류")
            return 1
        finally:
            self._stop_all()
            logger.info("시작 프로그램 끝(종료 코드 %s)", code)


def main() -> int:
    """진입점."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    sup = Supervisor(env=dict(os.environ))
    signal.signal(signal.SIGTERM, sup.handle_signal)
    signal.signal(signal.SIGINT, sup.handle_signal)
    return sup.run()


if __name__ == "__main__":
    sys.exit(main())
