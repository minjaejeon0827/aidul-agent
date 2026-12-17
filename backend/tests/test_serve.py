"""컨테이너 시작 프로그램(scripts/serve.py): 웹 + 같은 컨테이너 Celery 워커(2026-12-17, 「연동 상태」 Celery 줄).

진짜 uvicorn·celery 대신 잠깐 자는 파이썬 프로세스로 바꿔 '켜기 → 지켜보기 → 다시 켜기 한도 → 정리'만 확인합니다.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import threading
import time
from pathlib import Path

import pytest

logger = logging.getLogger(__name__)
SERVE = Path(__file__).resolve().parents[1] / "scripts" / "serve.py"


@pytest.fixture
def serve(monkeypatch):
    """serve.py 모듈(시험용으로 빠르게: 확인 간격·재시작 대기 짧게)."""
    spec = importlib.util.spec_from_file_location("serve_module_test", SERVE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        monkeypatch.setattr(module, "POLL_S", 0.02)
        monkeypatch.setattr(module, "RESTART_DELAY_S", 0.0)
        monkeypatch.setattr(module, "STOP_GRACE_S", 2.0)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _sleeper(seconds: float, code: int = 0) -> list[str]:
    """seconds 동안 자고 code 로 끝나는 프로세스 인자."""
    return [sys.executable, "-c", f"import sys, time; time.sleep({seconds}); sys.exit({code})"]


def test_uvicorn_args_match_the_old_dockerfile_cmd(serve) -> None:
    argv = serve.uvicorn_argv({"PORT": "8080", "UVICORN_WORKERS": "1"})
    assert argv[:4] == ["uvicorn", "app.main:app", "--host", "0.0.0.0"]  # nosec B104 — 시험 값 비교
    assert "--port" in argv and argv[argv.index("--port") + 1] == "8080" and "--proxy-headers" in argv
    assert "--forwarded-allow-ips=*" in argv and argv[argv.index("--workers") + 1] == "1" and "--no-server-header" in argv


@pytest.mark.parametrize("env, flag, expected", [
    ({"PORT": "80; rm -rf /"}, "--port", "8080"),           # 숫자 아님 → 기본값(명령어 삽입 불가)
    ({"UVICORN_WORKERS": "99"}, "--workers", "2"),           # 범위 밖 → 기본값
    ({"UVICORN_WORKER_HEALTHCHECK_S": "60"}, "--timeout-worker-healthcheck", "60"),
])
def test_numeric_settings_are_validated(serve, env, flag, expected) -> None:
    argv = serve.uvicorn_argv(env)
    assert argv[argv.index(flag) + 1] == expected


def test_forwarded_allow_ips_only_accepts_ip_like_values(serve) -> None:
    assert "--forwarded-allow-ips=10.0.0.0/8,127.0.0.1" in serve.uvicorn_argv({"FORWARDED_ALLOW_IPS": "10.0.0.0/8,127.0.0.1"})
    assert "--forwarded-allow-ips=127.0.0.1" in serve.uvicorn_argv({"FORWARDED_ALLOW_IPS": "$(id)"})


def test_celery_args_use_threads_and_a_unique_name_per_instance(serve) -> None:
    env = {"CELERY_CONCURRENCY": "3", "K_REVISION": "aidul-agent-00042-abc"}
    a, b = serve.celery_argv(env), serve.celery_argv(env)
    assert a[:4] == ["celery", "-A", "app.tasks.celery_app.celery_app", "worker"]
    assert "--pool=threads" in a and a[a.index("--concurrency") + 1] == "3" and "--without-gossip" in a
    assert a[-1].startswith("aidul@aidul-agent-00042-abc-") and a[-1] != b[-1]   # 인스턴스마다 다른 이름
    assert serve.celery_argv({"CELERY_CONCURRENCY": "50"})[a.index("--concurrency") + 1] == "2"


def test_worker_starts_only_after_web_is_ready_and_signal_stops_both(serve, monkeypatch) -> None:
    """RUN_CELERY_WORKER=true: 웹 포트가 열린 뒤 워커 시작 → SIGTERM(handle_signal) → 둘 다 정리, 종료 코드 0."""
    ready = threading.Event()
    monkeypatch.setattr(serve, "uvicorn_argv", lambda env: _sleeper(30))
    monkeypatch.setattr(serve, "celery_argv", lambda env: _sleeper(30))
    monkeypatch.setattr(serve, "port_open", lambda port, timeout=0.5: ready.is_set())
    sup = serve.Supervisor(env={"RUN_CELERY_WORKER": "true"})
    result: dict[str, int] = {}
    thread = threading.Thread(target=lambda: result.setdefault("code", sup.run()))
    thread.start()
    try:
        time.sleep(0.3)
        assert sup.web is not None and sup.worker is None            # 웹 준비 전에는 워커 없음
        ready.set()
        deadline = time.monotonic() + 5
        while sup.worker is None and time.monotonic() < deadline:
            time.sleep(0.05)
        worker = sup.worker
        assert worker is not None and worker.poll() is None
        started = time.monotonic()
        sup.handle_signal(15, None)
        thread.join(timeout=10)
        assert result["code"] == 0 and time.monotonic() - started < 5
        assert sup.web.poll() is not None and worker.poll() is not None
    finally:
        sup.stopping = True
        thread.join(timeout=10)


def test_worker_crash_loop_gives_up_but_web_keeps_running(serve, monkeypatch) -> None:
    """워커가 바로 죽기를 반복 → 한도(5번)까지 다시 켜고 포기, 웹은 계속(FastAPI 는 BackgroundTasks 로 처리)."""
    monkeypatch.setattr(serve, "uvicorn_argv", lambda env: _sleeper(30))
    monkeypatch.setattr(serve, "celery_argv", lambda env: _sleeper(0, 1))
    monkeypatch.setattr(serve, "port_open", lambda port, timeout=0.5: True)
    sup = serve.Supervisor(env={"RUN_CELERY_WORKER": "1"})
    thread = threading.Thread(target=sup.run)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not sup.worker_given_up and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sup.worker_given_up and len(sup.restarts) == serve.RESTART_LIMIT
        assert sup.web is not None and sup.web.poll() is None
    finally:
        sup.handle_signal(15, None)
        thread.join(timeout=10)


def test_web_exit_code_is_passed_through_and_worker_is_not_started_by_default(serve, monkeypatch) -> None:
    """웹이 실패로 끝나면 같은 종료 코드(Cloud Run 이 시작 실패를 앎). RUN_CELERY_WORKER 없으면 워커 없음(Compose api)."""
    monkeypatch.setattr(serve, "uvicorn_argv", lambda env: _sleeper(0.2, 3))
    started: list[str] = []
    monkeypatch.setattr(serve.Supervisor, "start_worker", lambda self: started.append("worker"))
    monkeypatch.setattr(serve, "port_open", lambda port, timeout=0.5: True)
    assert serve.Supervisor(env={}).run() == 3 and started == []


def test_worker_that_cannot_start_never_takes_the_web_down(serve, monkeypatch) -> None:
    """celery 실행 파일이 없는 이미지 등 — 워커 시작 실패는 워커만 포기, 웹은 계속."""
    monkeypatch.setattr(serve, "uvicorn_argv", lambda env: _sleeper(30))
    monkeypatch.setattr(serve, "celery_argv", lambda env: ["/nonexistent/celery", "worker", "-n", "x"])
    monkeypatch.setattr(serve, "port_open", lambda port, timeout=0.5: True)
    sup = serve.Supervisor(env={"RUN_CELERY_WORKER": "true"})
    thread = threading.Thread(target=sup.run)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not sup.worker_given_up and time.monotonic() < deadline:
            time.sleep(0.05)
        assert sup.worker_given_up and sup.web is not None and sup.web.poll() is None
    finally:
        sup.handle_signal(15, None)
        thread.join(timeout=10)
