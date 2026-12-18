"""deploy/gcp/run_logs.py — Cloud Run 리비전 로그 요약·원인 안내(2026-12-16 저녁).

배포가 'failed to start and listen on the port' 로 실패하면 gcloud 는 원인 없이 로그 주소만 보여 줌 →
deploy.sh 가 그 리비전 로그를 읽어 시간 순서로 보여 주고 알려진 원인을 한 줄로 안내. 키·토큰처럼 보이는 글자는 가림.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import sys
from pathlib import Path

import pytest

logger = logging.getLogger(__name__)

RUN_LOGS = Path(__file__).resolve().parents[2] / "deploy" / "gcp" / "run_logs.py"


def _load():
    """run_logs.py 를 모듈로 불러옴(패키지가 아니라서 경로로)."""
    spec = importlib.util.spec_from_file_location("run_logs", RUN_LOGS)
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_logs"] = module   # dataclass 가 자기 모듈을 sys.modules 에서 찾음
    try:
        spec.loader.exec_module(module)
        return module
    finally:
        logger.debug("run_logs 불러옴")


run_logs = _load()


def test_summarize_orders_oldest_first_and_finds_causes() -> None:
    """gcloud 는 최신부터 주므로 뒤집어 시간 순서로, 원인 안내는 맞는 것만."""
    entries = [  # 최신 → 과거
        {"timestamp": "2026-12-16T03:32:02Z", "severity": "ERROR",
         "textPayload": "ERROR:    Child process [7] failed to start, stopping the parent process."},
        {"timestamp": "2026-12-16T03:32:01Z", "severity": "ERROR",
         "jsonPayload": {"message": "OpenAI 문서 임베딩 실패", "exc_type": "AuthenticationError"}},
        {"timestamp": "2026-12-16T03:31:50Z", "severity": "DEFAULT", "textPayload": "INFO:     Started parent process [1]"},
    ]
    lines, hints = run_logs.summarize(entries)
    assert "Started parent process" in lines[0] and "stopping the parent process" in lines[-1]
    assert "OpenAI 문서 임베딩 실패 (AuthenticationError)" in lines[1]
    assert [h.code for h in hints] == ["openai_key", "startup_failed"]


@pytest.mark.parametrize(("text", "code"), [
    ("Memory limit of 2048 MiB exceeded with 2101 MiB used.", "memory"),
    ("INFO:     Child process [12] died", "worker_restart"),
    ("pymysql.err.OperationalError: (2003, \"Can't connect to MySQL server\")", "cloud_sql"),
    ("redis.exceptions.ConnectionError: Error 111 connecting to 10.0.0.3:6379.", "redis"),
    ("PermissionError: [Errno 13] Permission denied: '/app/reports/jobs'", "permission"),
])
def test_known_causes(text: str, code: str) -> None:
    """알려진 원인 글자마다 맞는 안내."""
    _, hints = run_logs.summarize([{"timestamp": "2026-12-16T03:40:00Z", "severity": "ERROR", "textPayload": text}])
    assert code in [h.code for h in hints]


def test_secrets_are_masked_and_lines_trimmed() -> None:
    """키·토큰처럼 보이는 글자는 ***, 한 줄은 300자까지, 최근 max_lines 줄만."""
    entries = [{"timestamp": f"2026-12-16T03:40:{i:02d}Z", "severity": "INFO", "textPayload": f"line {i}"}
               for i in range(59, -1, -1)]
    entries.insert(0, {"timestamp": "2026-12-16T03:41:00Z", "severity": "ERROR",
                       "textPayload": "key sk-proj-ABCDEFGHIJKL1234 token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkZW1vIn0.c2lnbmF0dXJlMTIz "
                       + "x" * 500})
    lines, _ = run_logs.summarize(entries, max_lines=10)
    assert len(lines) == 10 and "sk-proj" not in lines[-1] and "eyJhbGci" not in lines[-1] and "***" in lines[-1]
    assert len(lines[-1]) < 330


def test_main_handles_empty_and_bad_input(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """로그가 없으면 안내, JSON 이 아니면 종료 1(배포 스크립트는 계속 진행)."""
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
    assert run_logs.main([]) == 0 and "로그가 아직 없어요" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert run_logs.main([]) == 1
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([{"protoPayload": {"status": {"message": "Ready condition"}}}])))
    assert run_logs.main([]) == 0 and "Ready condition" in capsys.readouterr().out


def test_text_mode_for_crawler_run_log(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """2026-12-18 오후: crawler_job.sh logs 가 버킷의 run.log(일반 글)를 넘김 → 끝부분·키 가림·원인 안내."""
    log = ("Traceback (most recent call last):\n  File \"/app/app/core/errors.py\", line 12\n"
           "ModuleNotFoundError: No module named 'fastapi'\nAuthorization: Bearer sk-abcdefghijklmnop1234\n")
    monkeypatch.setattr(sys, "stdin", io.StringIO(log))
    assert run_logs.main(["--text", "--max-lines", "3"]) == 0
    out = capsys.readouterr().out
    assert "Traceback" not in out and "ModuleNotFoundError" in out and "[module_missing]" in out
    assert "sk-abcdefghijklmnop1234" not in out
    monkeypatch.setattr(sys, "stdin", io.StringIO("httpx.ConnectTimeout: timed out — apis.data.go.kr\n"))
    assert run_logs.main(["--text"]) == 0 and "[egress_timeout]" in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert run_logs.main(["--text"]) == 0 and "비어 있어요" in capsys.readouterr().out
