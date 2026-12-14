"""그림 대화 기록 — 실제 MySQL 통합 테스트(선택 실행): 요약·차례 저장, 중복 무시, 연쇄 삭제, 보관 기간 삭제.

실행 조건: ``AIDUL_TEST_MYSQL=1``과 ``MYSQL_PASSWORD``.
DB 는 ``MYSQL_TEST_DATABASE``(기본 aidul_test). 테스트가 만든 세션(drw_test…)만 지웁니다.

    $env:AIDUL_TEST_MYSQL="1"; $env:MYSQL_PASSWORD="<비밀번호>"; $env:MYSQL_TEST_DATABASE="aidul_test"
    python -m pytest tests/test_drawing_mysql.py -q
"""

from __future__ import annotations

import asyncio
import io
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PIL import Image

from tests.conftest import make_settings

FLAG = os.environ.get("AIDUL_TEST_MYSQL") == "1"
pytestmark = pytest.mark.skipif(not FLAG or not os.environ.get("MYSQL_PASSWORD"),
                                reason="AIDUL_TEST_MYSQL=1과 MYSQL_PASSWORD 가 있을 때만 실행")
TEST_DB = os.environ.get("MYSQL_TEST_DATABASE", "aidul_test")


@pytest.fixture()
def env():
    """테스트 DB 저장소(이 테스트가 만든 세션만 정리)."""
    from app.db.mysql import MySQLPool
    from app.db.store import MySQLStore

    settings = make_settings(use_mysql=True, mysql_database=TEST_DB, mysql_password=os.environ["MYSQL_PASSWORD"])
    MySQLPool.reset()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    pool.execute("DELETE FROM drawing_sessions WHERE session_id LIKE %s", ("drw_test%",))
    try:
        yield SimpleNamespace(settings=settings, pool=pool, store=MySQLStore(pool))
    finally:
        pool.execute("DELETE FROM drawing_sessions WHERE session_id LIKE %s", ("drw_test%",))
        MySQLPool.reset()


def _session(store, sid: str) -> None:
    store.upsert_drawing_session({"session_id": sid, "status": "guessing", "guesses_used": 1, "used_hint": False,
                                  "outcome": None, "ended_at": None})


def _turn(sid: str, no: int, *, text: str | None = None, at: datetime | None = None) -> dict:
    return {"session_id": sid, "turn_no": no, "speaker": "child", "kind": "hint", "text": text, "char_len": 6,
            "morph_count": 3, "noun_count": 1, "verdict": "pass", "engine": "", "latency_ms": None,
            "created_at_utc": at or datetime.now(timezone.utc)}


def test_turns_are_saved_once_and_follow_the_session(env):
    sid = "drw_test0000000001"
    _session(env.store, sid)
    assert env.store.add_drawing_turns([_turn(sid, 1, text="바다에 사는 동물"), _turn(sid, 2)]) == 2
    assert env.store.add_drawing_turns([_turn(sid, 2, text="다시")]) == 0  # 같은 차례는 무시
    rows = env.pool.fetch_all("SELECT turn_no, text FROM drawing_turns WHERE session_id=%s ORDER BY turn_no", (sid,))
    assert [(r["turn_no"], r["text"]) for r in rows] == [(1, "바다에 사는 동물"), (2, None)]
    env.pool.execute("DELETE FROM drawing_sessions WHERE session_id=%s", (sid,))
    assert env.pool.fetch_one("SELECT COUNT(*) AS n FROM drawing_turns WHERE session_id=%s", (sid,))["n"] == 0


def test_dialogue_summary_keeps_the_first_start_time(env):
    sid = "drw_test0000000002"
    _session(env.store, sid)
    first = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    base = {"session_id": sid, "consent": False, "question_type": "feeling", "outcome": None, "guesses_used": 1,
            "hints_given": 0, "child_turns": 0, "child_chars": 0, "reflection_answered": False, "engine": "offline"}
    env.store.upsert_drawing_dialogue({**base, "started_at_utc": first})
    env.store.upsert_drawing_dialogue({**base, "outcome": "revealed", "child_turns": 3, "reflection_answered": True,
                                       "started_at_utc": datetime.now(timezone.utc),
                                       "closed_at_utc": datetime.now(timezone.utc)})
    row = env.pool.fetch_one("SELECT * FROM drawing_dialogues WHERE session_id=%s", (sid,))
    assert row["outcome"] == "revealed" and row["child_turns"] == 3 and row["reflection_answered"] == 1
    assert row["started_at_utc"] == first.replace(tzinfo=None) and row["closed_at_utc"] is not None


def test_old_turns_are_purged(env):
    sid = "drw_test0000000003"
    _session(env.store, sid)
    old = datetime.now(timezone.utc) - timedelta(days=200)
    env.store.add_drawing_turns([_turn(sid, 1, at=old), _turn(sid, 2)])
    assert env.store.purge_drawing_turns(datetime.now(timezone.utc) - timedelta(days=180)) >= 1
    rows = env.pool.fetch_all("SELECT turn_no FROM drawing_turns WHERE session_id=%s", (sid,))
    assert [r["turn_no"] for r in rows] == [2]


def test_full_game_writes_summary_and_turns(env):
    """서비스로 한 판(틀림 → 힌트 → 공개 → 마무리)을 돌리면 MySQL 에 요약 1행·차례 여러 행이 남는다(이미지 없음)."""
    from app.graphs.common import EventBus
    from app.guards.factory import GuardFactory
    from app.llm.offline_provider import OfflineProvider
    from app.services.drawing_service import DrawingService
    from app.services.session_store import MemorySessionStore

    service = DrawingService(env.settings, env.store, MemorySessionStore(), OfflineProvider(),
                             GuardFactory(env.settings), EventBus())
    buf = io.BytesIO()
    Image.new("RGB", (200, 160), (30, 90, 200)).save(buf, format="PNG")

    async def play() -> str:
        resp = await service.start(buf.getvalue(), "req-mysql", owner="tester", consent=True)
        sid = resp.session_id
        await service.feedback(sid, "wrong", None, "req", owner="tester")
        await service.feedback(sid, "hint", "바다에 사는 큰 동물이야", "req", owner="tester")
        resp = await service.feedback(sid, "wrong", None, "req", owner="tester")
        while resp.status != "awaiting_reveal":
            resp = await service.feedback(sid, "retry" if resp.status == "awaiting_hint" else "wrong", None, "req",
                                          owner="tester")
        await service.reveal(sid, "고래가 자고 있어요", "req", owner="tester")
        await service.reflect(sid, "꼬리가 제일 좋아", False, "req", owner="tester")
        return sid

    sid = asyncio.run(play())
    try:
        summary = env.pool.fetch_one("SELECT * FROM drawing_dialogues WHERE session_id=%s", (sid,))
        turns = env.pool.fetch_all("SELECT speaker, kind, text FROM drawing_turns WHERE session_id=%s", (sid,))
        assert summary["outcome"] == "revealed" and summary["consent"] == 1 and summary["reflection_answered"] == 1
        assert {"hint", "reveal", "reflect"} <= {t["kind"] for t in turns if t["speaker"] == "child"}
        assert any(t["text"] == "고래가 자고 있어요" for t in turns)
    finally:
        env.pool.execute("DELETE FROM drawing_sessions WHERE session_id=%s", (sid,))
