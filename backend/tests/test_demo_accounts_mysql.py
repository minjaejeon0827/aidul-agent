"""데모 계정 동기화 — 실제 MySQL 통합 테스트(선택 실행): 만들기·끄기·세대 보호·GET_LOCK·로그인 잠금.

실행 조건: ``AIDUL_TEST_MYSQL=1``과 ``MYSQL_PASSWORD``.
DB 는 ``MYSQL_TEST_DATABASE``(기본 aidul_test). 이 테스트가 만든 계정(t_demo…)과 동기화 기록만 지웁니다.
"""

from __future__ import annotations

import os
import threading

import pytest

from tests.conftest import make_settings

FLAG = os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDUL_TEST_MYSQL=1과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aidul_test")
TEAM = "t_demo1:0000,t_demo2:0000,t_demo3:0000"


@pytest.fixture()
def store():
    """테스트 DB 저장소(이 테스트의 계정·기록만 정리)."""
    from app.db.mysql import MySQLPool
    from app.db.store import MySQLStore

    settings = make_settings(use_mysql=True, mysql_database=TEST_DB, mysql_password=os.environ["MYSQL_PASSWORD"])
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()

    def clean() -> None:
        pool.execute("DELETE FROM users WHERE username LIKE %s", ("t\\_demo%",))
        pool.execute("DELETE FROM account_sync_state WHERE source=%s", ("demo_accounts",))

    clean()
    try:
        yield MySQLStore(pool)
    finally:
        clean()
        MySQLPool.reset()


def _settings(**kw):
    base = {"demo_password": "", "demo_username": "demo", "demo_accounts": TEAM}
    base.update(kw)
    return make_settings(**base)


def test_sync_writes_users_and_the_sync_record(store):
    from app.core.security import verify_password
    from app.services.demo_accounts import DemoAccountProvisioner

    report = DemoAccountProvisioner(_settings(demo_accounts_version=7, demo_accounts_expire_at="2027-01-31")).sync(store)
    assert report.created == ["t_demo1", "t_demo2", "t_demo3"]
    row = store.get_user("t_demo2")
    assert row["role"] == "demo" and row["is_active"] == 1 and verify_password("0000", row["password_hash"])
    sync = store.get_account_sync("demo_accounts")
    assert sync["generation"] == 7 and sync["account_count"] == 3 and sync["expires_at_utc"].year == 2027


def test_removed_account_is_turned_off_and_old_generation_is_ignored(store):
    from app.services.demo_accounts import DemoAccountProvisioner

    DemoAccountProvisioner(_settings(demo_accounts_version=2)).sync(store)
    DemoAccountProvisioner(_settings(demo_accounts="t_demo1:0000,t_demo2:0000", demo_accounts_version=3)).sync(store)
    assert store.get_user("t_demo3")["is_active"] == 0
    stale = DemoAccountProvisioner(_settings(demo_accounts_version=2)).sync(store)  # 배포 중 옛 리비전
    assert stale.skipped_reason == "NEWER_IN_DB:3" and store.get_user("t_demo3")["is_active"] == 0


def test_reactivating_clears_the_login_lock(store):
    from app.services.demo_accounts import DemoAccountProvisioner

    DemoAccountProvisioner(_settings()).sync(store)
    for _ in range(5):
        store.record_login("t_demo1", False, 5, 10)
    assert store.get_user("t_demo1")["locked_until"] is not None
    DemoAccountProvisioner(_settings(demo_accounts="t_demo2:0000")).sync(store)
    DemoAccountProvisioner(_settings()).sync(store)
    row = store.get_user("t_demo1")
    assert row["is_active"] == 1 and row["locked_until"] is None and row["failed_login_count"] == 0


def test_get_lock_lets_only_one_instance_sync_at_a_time(store):
    """두 인스턴스가 동시에 켜져도 GET_LOCK 으로 하나씩."""
    from app.services.demo_accounts import DemoAccountProvisioner

    holder_ready, release = threading.Event(), threading.Event()

    def hold() -> None:
        with store.account_sync_lock(5) as got:
            assert got
            holder_ready.set()
            release.wait(5)

    t = threading.Thread(target=hold)
    t.start()
    holder_ready.wait(5)
    busy = DemoAccountProvisioner(_settings(), lock_timeout_s=1).sync(store)
    release.set()
    t.join()
    after = DemoAccountProvisioner(_settings(), lock_timeout_s=5).sync(store)
    assert busy.skipped_reason == "LOCK_TIMEOUT" and after.created == ["t_demo1", "t_demo2", "t_demo3"]
