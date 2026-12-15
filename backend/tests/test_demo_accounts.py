"""데모 계정(demo·demo1~3 / 0000) — 설정 읽기·비밀번호 규칙·동기화(세대·잠금)·로그인(기한)·클라이언트 IP 테스트."""

from __future__ import annotations

import sys
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core.rate_limit import client_ip, limiter
from app.core.security import verify_password
from app.db.store import MemoryStore
from app.main import create_app
from app.services.demo_accounts import (
    DemoAccountProvisioner,
    demo_login_expired,
    display_name,
    parse_accounts,
    password_weaknesses,
)
from tests.conftest import make_settings

TEAM = "demo1:0000,demo2:0000,demo3:0000"


def _team_settings(**kw):
    """요청한 계정 구성: demo/0000 + demo1~3/0000."""
    base = {"demo_password": "0000", "demo_accounts": TEAM}
    base.update(kw)
    return make_settings(**base)


# ── 설정 읽기 ─────────────────────────────────────────────────
def test_parse_merges_legacy_and_list_and_skips_bad_items():
    accounts, invalid = parse_accounts(_team_settings(demo_accounts=TEAM + "\n demo2:a:b , bad, x:1, :0000"))
    assert [(a.username, a.password.get_secret_value()) for a in accounts] == [
        ("demo", "0000"), ("demo1", "0000"), ("demo2", "a:b"), ("demo3", "0000")]  # 뒤의 값이 이김, 비밀번호에 ':' 허용
    assert invalid == 3 and "0000" not in repr(accounts)  # 비밀번호는 repr 에 안 나옴


@pytest.mark.parametrize("raw", ["", "none", "UNSET", "-"])
def test_empty_markers_mean_no_extra_accounts(raw):
    accounts, invalid = parse_accounts(make_settings(demo_password="", demo_accounts=raw))
    assert accounts == [] and invalid == 0


def test_password_rules_follow_the_secure_coding_guide():
    assert set(password_weaknesses("0000")) == {"TOO_FEW_KINDS", "TOO_SHORT", "REPEATED"}
    assert password_weaknesses("abcd1234") == ["TOO_SHORT"]  # 2종류는 10자 이상
    assert password_weaknesses("abcd12345678") == []
    assert password_weaknesses("Ab1!xyz9") == []  # 3종류는 8자 이상


# ── 동기화 ───────────────────────────────────────────────────
def test_sync_creates_the_four_requested_accounts_and_is_idempotent():
    store = MemoryStore()
    report = DemoAccountProvisioner(_team_settings()).sync(store)
    assert report.active == ["demo", "demo1", "demo2", "demo3"] and report.created == report.active
    hashes = {u: store.get_user(u)["password_hash"] for u in report.active}
    assert all(h.startswith("$argon2") and verify_password("0000", h) for h in hashes.values())
    again = DemoAccountProvisioner(_team_settings()).sync(store)
    assert again.unchanged == report.active and again.created == []
    assert {u: store.get_user(u)["password_hash"] for u in report.active} == hashes  # 해시를 다시 만들지 않음


def test_removed_account_is_turned_off_and_comes_back_unlocked():
    store = MemoryStore()
    DemoAccountProvisioner(_team_settings()).sync(store)
    for _ in range(5):
        store.record_login("demo3", False, 5, 10)
    off = DemoAccountProvisioner(_team_settings(demo_accounts="demo1:0000,demo2:0000")).sync(store)
    assert off.deactivated == ["demo3"] and store.get_user("demo3")["is_active"] == 0
    back = DemoAccountProvisioner(_team_settings()).sync(store)
    assert back.reactivated == ["demo3"]
    user = store.get_user("demo3")
    assert user["is_active"] == 1 and user["locked_until"] is None  # 다시 켜면 잠금도 풂


def test_other_roles_are_never_touched():
    store = MemoryStore()
    store.upsert_user("ops-lead", "x", role="ops")
    DemoAccountProvisioner(_team_settings(demo_accounts="", demo_password="")).sync(store)
    assert store.get_user("ops-lead")["is_active"] == 1


def test_weak_password_is_rejected_in_production_unless_allowed():
    prod = {"env": "production", "mysql_password": "x", "allowed_hosts": "testserver"}
    store = MemoryStore()
    report = DemoAccountProvisioner(_team_settings(**prod)).sync(store)
    assert report.active == [] and report.rejected_weak == ["demo", "demo1", "demo2", "demo3"]
    allowed = DemoAccountProvisioner(_team_settings(demo_allow_weak_password=True, **prod)).sync(store)
    assert allowed.active == ["demo", "demo1", "demo2", "demo3"]
    strong = DemoAccountProvisioner(make_settings(demo_password="", demo_accounts="lead:Str0ng!pass", **prod)).sync(store)
    assert strong.active == ["lead"]


def test_ops_tab_overlap_logs_error_only_for_weak_password(caplog):
    """운영 정보 탭(OPS_USERNAMES): 0000 계정이면 오류 로그, 강한 비밀번호 ops 계정이면 정보 로그(2026-12-15 오후)."""
    prod = {"env": "production", "mysql_password": "x", "allowed_hosts": "testserver", "demo_allow_weak_password": True}
    caplog.set_level("INFO", logger="app.services.demo_accounts")
    DemoAccountProvisioner(_team_settings(ops_usernames="demo1", **prod)).sync(MemoryStore())
    assert any(r.levelname == "ERROR" and "OPS_USERNAMES" in r.getMessage() and "demo1" in r.getMessage()
               for r in caplog.records)
    caplog.clear()
    strong = _team_settings(demo_accounts=TEAM + ",ops:Ops-Str0ng-Pass_2026", ops_usernames="ops", **prod)
    report = DemoAccountProvisioner(strong).sync(MemoryStore())
    assert "ops" in report.active
    assert not any(r.levelname == "ERROR" and "OPS_USERNAMES" in r.getMessage() for r in caplog.records)
    assert any(r.levelname == "INFO" and "운영 정보 탭 계정" in r.getMessage() and "ops" in r.getMessage()
               for r in caplog.records)
    assert "Ops-Str0ng-Pass_2026" not in caplog.text


def test_older_revision_does_not_overwrite_newer_accounts():
    """배포 중 옛 리비전(세대 3)이 늦게 켜져도 새 설정(세대 4)의 demo4 를 끄지 않음."""
    store = MemoryStore()
    DemoAccountProvisioner(_team_settings(demo_accounts=TEAM + ",demo4:0000", demo_accounts_version=4)).sync(store)
    old = DemoAccountProvisioner(_team_settings(demo_accounts_version=3)).sync(store)
    assert old.skipped_reason == "NEWER_IN_DB:4" and store.get_user("demo4")["is_active"] == 1
    assert store.get_account_sync("demo_accounts")["generation"] == 4


def test_sync_waits_for_the_lock_and_skips_when_busy():
    store = MemoryStore()
    with store.account_sync_lock(0) as got:
        assert got
        report = DemoAccountProvisioner(_team_settings(), lock_timeout_s=0.05).sync(store)
    assert report.skipped_reason == "LOCK_TIMEOUT" and store.get_user("demo1") is None


# ── 기한·로그 ───────────────────────────────────────────────
def test_expiry_is_end_of_day_in_korea_and_bad_format_fails_closed():
    s = _team_settings(demo_accounts_expire_at="2027-01-14")
    assert not demo_login_expired(s, datetime(2027, 1, 14, 14, 59, tzinfo=timezone.utc))  # 23:59 KST 전
    assert demo_login_expired(s, datetime(2027, 1, 14, 15, 0, tzinfo=timezone.utc))
    assert not demo_login_expired(_team_settings())
    assert demo_login_expired(_team_settings(demo_accounts_expire_at="1월 말"))


def test_display_name_masks_unknown_usernames():
    s = _team_settings()
    assert display_name("demo2", s) == "demo2" and display_name("someone@mail.com", s) == "so***"


# ── 로그인(API) ──────────────────────────────────────────────
@pytest.fixture()
def team_client():
    """demo·demo1~3 / 0000 으로 띄운 앱(서버가 켜질 때 계정 동기화)."""
    limiter.reset()
    with TestClient(create_app(_team_settings())) as c:
        yield c
    limiter.reset()


@pytest.mark.parametrize("username", ["demo", "demo1", "demo2", "demo3"])
def test_each_team_account_can_log_in_with_0000(team_client, username):
    limiter.reset()
    res = team_client.post("/api/v1/auth/token", data={"username": username, "password": "0000"})
    assert res.status_code == 200, res.text
    me = team_client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {res.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["subject"] == username


def test_old_demo_password_no_longer_works(team_client):
    res = team_client.post("/api/v1/auth/token", data={"username": "demo", "password": "demo-pass-1234"})
    assert res.status_code == 401


def test_one_person_locking_their_account_does_not_lock_teammates(team_client):
    for _ in range(5):
        limiter.reset()
        team_client.post("/api/v1/auth/token", data={"username": "demo1", "password": "1234"})
    limiter.reset()
    assert team_client.post("/api/v1/auth/token", data={"username": "demo1", "password": "0000"}).status_code == 423
    assert team_client.post("/api/v1/auth/token", data={"username": "demo2", "password": "0000"}).status_code == 200


def test_expired_demo_login_gets_a_clear_403_only_with_the_right_password():
    limiter.reset()
    with TestClient(create_app(_team_settings(demo_accounts_expire_at="2020-01-01"))) as c:
        ok_pw = c.post("/api/v1/auth/token", data={"username": "demo1", "password": "0000"})
        bad_pw = c.post("/api/v1/auth/token", data={"username": "demo1", "password": "1111"})
    limiter.reset()
    assert ok_pw.status_code == 403 and "기간" in ok_pw.json()["detail"]
    assert bad_pw.status_code == 401  # 비밀번호가 틀리면 기한 여부를 알려 주지 않음


# ── 클라이언트 IP(로그인 속도 제한 키) ──────────────────────────
def _request(xff: str | None, peer: str = "10.0.0.9") -> Request:
    headers = [(b"x-forwarded-for", xff.encode())] if xff is not None else []
    return Request({"type": "http", "method": "POST", "path": "/api/v1/auth/token", "headers": headers,
                    "client": (peer, 1234), "query_string": b"", "server": ("testserver", 80), "scheme": "http"})


def test_client_ip_uses_the_address_cloud_run_appended(monkeypatch):
    from app.core import rate_limit

    monkeypatch.setattr(rate_limit, "get_settings", lambda: make_settings(trusted_proxy_hops=1))
    assert client_ip(_request("6.6.6.6, 203.0.113.7")) == "203.0.113.7"  # 왼쪽(위조 가능)은 무시
    assert client_ip(_request("203.0.113.7")) == "203.0.113.7"
    assert client_ip(_request(None)) == "10.0.0.9"
    monkeypatch.setattr(rate_limit, "get_settings", lambda: make_settings(trusted_proxy_hops=0))
    assert client_ip(_request("6.6.6.6, 203.0.113.7")) == "10.0.0.9"  # 로컬·Compose: 접속 주소 그대로


# ── 배포 확인 스크립트(deploy/gcp/verify_login.py)가 앱과 같은 규칙으로 계정을 읽는지 ──
def _verify_login_module():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "deploy" / "gcp" / "verify_login.py"
    spec = importlib.util.spec_from_file_location("verify_login", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_login"] = module  # dataclass 가 자기 모듈을 찾을 수 있게
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("raw", [TEAM, "none", TEAM + ",bad,x:1, demo2:a:b", "\n demo9:Pw:1 \n"])
def test_verify_login_script_parses_like_the_app(raw):
    module = _verify_login_module()
    script = [(a.username, a.password) for a in module.parse_accounts("demo", "0000", raw)]
    app_side = [(a.username, a.password.get_secret_value())
                for a in parse_accounts(make_settings(demo_password="0000", demo_accounts=raw))[0]]
    assert script == app_side


def test_verify_login_script_reads_env_files(tmp_path):
    module = _verify_login_module()
    env = tmp_path / ".env"
    env.write_text("DEMO_USERNAME=demo\nDEMO_PASSWORD=0000   # 시연용\nDEMO_ACCOUNTS=demo1:0000,demo2:0000\n", encoding="utf-8")
    values = module.read_env_file(env)
    names = [a.username for a in module.parse_accounts(values["DEMO_USERNAME"], values["DEMO_PASSWORD"],
                                                        values["DEMO_ACCOUNTS"])]
    assert names == ["demo", "demo1", "demo2"] and values["DEMO_PASSWORD"] == "0000"
