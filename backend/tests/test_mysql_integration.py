"""MySQL 통합 테스트(실제 DB). AIDEUL_TEST_MYSQL=1 이고 aideul_test DB 에 접속될 때만 실행합니다.

검증: 스키마 적용, 파라미터 바인딩(SQL 인젝션 문자열이 데이터로만 저장), 추천 저장·조회, 로그인 실패 잠금.
"""

from __future__ import annotations

import os
import uuid

import pytest

from app.core.security import hash_password, verify_password
from tests.conftest import make_settings

pytestmark = pytest.mark.skipif(os.environ.get("AIDEUL_TEST_MYSQL") != "1" or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDEUL_TEST_MYSQL=1 과 MYSQL_PASSWORD 가 있을 때만 실행")


@pytest.fixture(scope="module")
def store():
    from app.db.mysql import MySQLPool
    from app.db.store import MySQLStore

    settings = make_settings(use_mysql=True, mysql_database="aideul_test",
                             mysql_password=os.environ["MYSQL_PASSWORD"])
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    store = MySQLStore(pool)
    from app.services.quote_service import load_quotes

    store.sync_quotes(load_quotes(settings.quotes_path))  # FK(quote_id) 충족
    yield store
    MySQLPool.reset()


def test_sql_injection_strings_are_stored_as_plain_data(store):
    rec_id = "rec_" + uuid.uuid4().hex[:16]
    evil = "'); DROP TABLE recommendations; -- 그리고 \\' OR 1=1 #"
    store.save_recommendation({"recommendation_id": rec_id, "conversation_id": None, "summary_hash": "0" * 64,
                               "masked_summary": evil, "quote_id": "Q001", "status": "ok", "reason": evil,
                               "matched_topics": ["STUDY"], "matched_messages": [], "engine": "test", "latency_ms": 1})
    got = store.get_recommendation(rec_id)
    assert got["masked_summary"] == evil and got["reason"] == evil
    assert store.pool.fetch_one("SELECT COUNT(*) AS n FROM recommendations")["n"] >= 1  # 테이블이 살아 있음


def test_lookup_with_injection_returns_nothing(store):
    assert store.get_recommendation("rec_x' OR '1'='1") is None


def test_login_failures_lock_the_account(store):
    name = "lock_" + uuid.uuid4().hex[:8]
    store.upsert_user(name, hash_password("right-password"))
    for _ in range(5):
        store.record_login(name, success=False, max_failures=5, lock_minutes=15)
    user = store.get_user(name)
    assert user["locked_until"] is not None
    assert verify_password("right-password", user["password_hash"])
    assert user["password_hash"].startswith("$argon2id$")


def test_candidate_last_collected_time_is_real_utc_regardless_of_server_time_zone(store):
    """collected_at(TIMESTAMP)은 서버 시간대가 KST 든 UTC 든 실제 시각과 같아야 함(9시간 밀림 방지)."""
    from datetime import datetime, timezone

    marker = "tz-check-" + uuid.uuid4().hex[:8]
    store.pool.execute("INSERT INTO quote_candidates (raw_text, normalized_hash, source_name, source_url, status) "
                       "VALUES (%s, %s, %s, 'https://example.org/tz', 'collected')",
                       ("시간대 확인용 문장", uuid.uuid4().hex, marker))
    try:
        last = datetime.fromisoformat(store.candidate_stats()["last_at"])
        assert last.tzinfo is not None
        assert abs((datetime.now(timezone.utc) - last).total_seconds()) < 120
    finally:
        store.pool.execute("DELETE FROM quote_candidates WHERE source_name = %s", (marker,))
