"""deploy/gcp/sync_keys.py — backend/.env 외부 키 → Secret Manager 판정(값은 출력·명령줄에 없음, 2026-12-17)."""

from __future__ import annotations

import importlib.util
import logging
import subprocess
import sys
from pathlib import Path

import pytest

logger = logging.getLogger(__name__)
SYNC = Path(__file__).resolve().parents[2] / "deploy" / "gcp" / "sync_keys.py"
SECRET = "real-value-0123456789abcdef"


@pytest.fixture
def sync(monkeypatch):
    """sync_keys 모듈(gcloud 대신 가짜 저장소)."""
    spec = importlib.util.spec_from_file_location("sync_keys_test", SYNC)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        store: dict[str, str] = {}
        calls: list[list[str]] = []

        def fake_gcloud(args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess:
            calls.append(list(args))
            if args[:3] == ["secrets", "versions", "access"]:
                name = args[args.index("--secret") + 1]
                return subprocess.CompletedProcess(args, 0 if name in store else 1, store.get(name, "").encode(), b"")
            if args[:2] == ["secrets", "describe"]:
                return subprocess.CompletedProcess(args, 0 if args[2] in store else 1, b"", b"")
            if args[:3] == ["secrets", "versions", "add"] or args[:2] == ["secrets", "create"]:
                name = args[3] if args[1] == "versions" else args[2]
                store[name] = (stdin or b"").decode()
                return subprocess.CompletedProcess(args, 0, b"", b"")
            return subprocess.CompletedProcess(args, 1, b"", b"unknown")

        monkeypatch.setattr(module, "_gcloud", fake_gcloud)
        module.test_store, module.test_calls = store, calls
        yield module
    finally:
        sys.modules.pop(spec.name, None)


@pytest.mark.parametrize("value, problem", [
    ("unset", "자리표시"), ("<생활법령 키>", "<자리표시>"), ("abc def", "띄어쓰기"), ("키값", "한글"), (SECRET, ""),
])
def test_local_problem_explains_without_echoing_the_value(sync, value, problem) -> None:
    got = sync.local_problem(value)
    assert (problem in got) if problem else got == ""
    assert value not in got or value in {"unset"}


def test_plan_states(sync) -> None:
    sync.test_store.update({"s-same": SECRET, "s-differ": "old-value-1", "s-gcp": "gcp-only-1", "s-placeholder": "unset"})
    local = {"A": SECRET, "B": SECRET, "C": SECRET, "E": "has space", "F": "unset"}
    plans = sync.make_plan("p", [("A", "s-same"), ("B", "s-differ"), ("C", "s-new"), ("D", "s-gcp"),
                                 ("E", "s-bad"), ("F", "s-placeholder")], local)
    assert [p.state for p in plans] == ["same", "differ", "local", "gcp", "bad-local", "none"]
    assert all(SECRET not in repr(p) for p in plans)                 # 지문만 — 값을 들고 있지 않음


def test_apply_sends_values_only_through_stdin(sync, tmp_path, capsys) -> None:
    env = tmp_path / ".env"
    env.write_text(f"EASYLAW_API_KEY={SECRET}\nNL_CERT_KEY=unset\nMYSQL_PASSWORD=never\n", encoding="utf-8")
    code = sync.main(["--project", "p", "--env-file", str(env), "--mode", "apply",
                      "EASYLAW_API_KEY=aidul-easylaw-key", "NL_CERT_KEY=aidul-nl-cert-key"])
    out = capsys.readouterr()
    assert code == 0 and sync.test_store == {"aidul-easylaw-key": SECRET}
    assert ["secrets", "create", "aidul-easylaw-key", "--replication-policy=automatic", "--data-file=-", "--project", "p"] \
        in sync.test_calls
    assert all(SECRET not in " ".join(c) for c in sync.test_calls) and SECRET not in out.out + out.err
    assert "never" not in out.out and "MYSQL_PASSWORD" not in out.out    # 허용 목록 밖은 보지도 않음


def test_plan_output_is_machine_readable_and_value_free(sync, tmp_path, capsys) -> None:
    env = tmp_path / ".env"
    env.write_text(f"KOSIS_API_KEY={SECRET}\n", encoding="utf-8")
    assert sync.main(["--project", "p", "--env-file", str(env), "KOSIS_API_KEY=aidul-kosis-key"]) == 0
    assert capsys.readouterr().out == "KOSIS_API_KEY aidul-kosis-key local\n"


@pytest.mark.parametrize("pair", ["easylaw=aidul-easylaw-key", "EASYLAW_API_KEY=Bad Name", "EASYLAW_API_KEY=x;rm"])
def test_bad_pairs_are_rejected(sync, tmp_path, pair) -> None:
    assert sync.main(["--project", "p", "--env-file", str(tmp_path / "none.env"), pair]) == 2
    assert sync.test_calls == []


# ── tidy(2026-12-17 오후): API_KEYS 시크릿 끝 줄바꿈(setup 의 openssl 출력) 정리 ────────────────────────────────
def test_tidy_removes_trailing_newline_via_stdin_only(sync, capsys) -> None:
    sync.test_store["aidul-api-keys"] = SECRET + "\n"
    assert sync.main(["--project", "p", "--mode", "tidy", "API_KEYS=aidul-api-keys"]) == 0
    out = capsys.readouterr()
    assert out.out == "API_KEYS aidul-api-keys tidied\n" and sync.test_store["aidul-api-keys"] == SECRET
    assert all(SECRET not in " ".join(c) for c in sync.test_calls) and SECRET not in out.out + out.err


def test_tidy_leaves_clean_or_missing_secrets_alone(sync, capsys) -> None:
    sync.test_store["aidul-api-keys"] = SECRET
    assert sync.main(["--project", "p", "--mode", "tidy", "API_KEYS=aidul-api-keys", "X_KEY=aidul-missing-key"]) == 0
    assert capsys.readouterr().out == "API_KEYS aidul-api-keys clean\nX_KEY aidul-missing-key none\n"
    assert not [c for c in sync.test_calls if c[:3] == ["secrets", "versions", "add"] or c[:2] == ["secrets", "create"]]
