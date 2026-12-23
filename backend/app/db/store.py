"""데이터 저장소(Repository) — MySQL 구현과 메모리 구현.

디자인 패턴:
    - 전략(Strategy) + 리포지토리: 서비스 계층은 ``DataStore`` 인터페이스만 사용합니다.
      운영·E2E 는 ``MySQLStore``, 단위 테스트는 ``MemoryStore`` 를 주입합니다(FastAPI Depends 로 교체 가능).

SQL 인젝션 방어:
    모든 쿼리는 ``%s`` 파라미터 바인딩만 사용합니다(문자열 포매팅으로 SQL 을 만들지 않음).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from app.db.mysql import MySQLPool
from app.schemas.quotes import MESSAGE_LABELS, TOPIC_LABELS, Quote

logger = logging.getLogger(__name__)
ACCOUNT_SYNC_LOCK = "aidul_account_sync"  # 데모 계정 동기화 잠금 이름(MySQL GET_LOCK)

CAUTION_LABELS = {
    "GRIEF": ("상실·애도", "가족·친구·반려동물을 잃은 상황 — 다시 만남·긍정·행복을 말하는 문구 제외"),
    "PRESSURE": ("학업·성과 압박", "성적·시험 압박이 큰 상황 — 공부를 재촉하거나 즐기라는 문구 제외"),
    "FAMILY_CONFLICT": ("가족 갈등 직후", "부모·형제와 다툰 직후 — 부모 편들기·훈계로 들리는 문구 제외"),
    "UNSAFE_HOME": ("가정이 안전하지 않음", "집이 무섭거나 폭력이 언급된 상황 — '집이 최고' 류 문구 제외"),
    "BULLYING": ("따돌림·괴롭힘 피해", "피해 학생에게 탓·인내를 요구하는 문구 제외"),
    "SELF_BLAME": ("강한 자책", "더 노력하라는 문구 제외"),
    "EXHAUSTION": ("심한 지침", "행동을 재촉하는 문구 제외"),
    "TOXIC_POSITIVITY": ("감정 축소 위험", "슬픔·실망 직후 긍정을 강요하는 문구 제외"),
    "CLEAR_CAUSE": ("원인이 분명한 고민", "사용자가 '이유 없이'라고 말하지 않았으면 '이유 없는 괴로움' 공감 문구 제외"),
}


class DataStore(ABC):
    """저장소 인터페이스."""

    backend: str = "base"

    # ── 문구 ──
    @abstractmethod
    def sync_quotes(self, quotes: list[Quote]) -> int: ...

    # ── 추천·리포트 ──
    @abstractmethod
    def ensure_conversation(self, conversation_id: str) -> None: ...
    @abstractmethod
    def find_recommendation(self, conversation_id: str | None, summary_hash: str) -> dict | None: ...
    @abstractmethod
    def save_recommendation(self, rec: dict) -> None: ...
    @abstractmethod
    def get_recommendation(self, recommendation_id: str) -> dict | None: ...
    @abstractmethod
    def save_report(self, report: dict) -> None: ...
    @abstractmethod
    def get_report(self, report_id: str) -> dict | None: ...

    # ── 그림 놀이 메타 ──
    @abstractmethod
    def upsert_drawing_session(self, meta: dict) -> None: ...
    @abstractmethod
    def upsert_drawing_dialogue(self, meta: dict) -> None:
        """그림 놀이 대화 요약(세션당 1행: 동의·질문 종류·결과·말한 횟수)."""
    @abstractmethod
    def add_drawing_turns(self, rows: list[dict]) -> int:
        """대화 차례 기록(글자는 동의한 세션만, 개인정보 가림). 같은 (세션, 차례)는 한 번만."""
    @abstractmethod
    def purge_drawing_turns(self, before: datetime) -> int:
        """보관 기간이 지난 대화 기록 삭제."""

    # ── 감사·작업·사용자 ──
    @abstractmethod
    def add_guard_event(self, event: dict) -> None: ...
    @abstractmethod
    def create_job(self, job: dict) -> None: ...
    @abstractmethod
    def update_job(self, job_id: str, **fields: Any) -> None: ...
    @abstractmethod
    def get_job(self, job_id: str) -> dict | None: ...
    @abstractmethod
    def get_user(self, username: str) -> dict | None: ...
    @abstractmethod
    def upsert_user(self, username: str, password_hash: str, role: str = "demo") -> None: ...
    @abstractmethod
    def record_login(self, username: str, success: bool, max_failures: int, lock_minutes: int) -> None: ...
    # ── 데모 계정 동기화(2026-12-15) ──
    @abstractmethod
    def list_users(self, role: str) -> list[dict]:
        """역할별 계정 목록(username·is_active만, 해시 제외)."""
    @abstractmethod
    def set_user_active(self, username: str, active: bool) -> None:
        """계정 사용 여부 변경. 다시 켤 때는 실패 횟수·잠금도 지웁니다."""
    @abstractmethod
    def get_account_sync(self, source: str) -> dict | None:
        """마지막으로 반영한 계정 설정 세대·지문."""
    @abstractmethod
    def save_account_sync(self, source: str, generation: int, fingerprint: str, account_count: int,
                          expires_at: datetime | None, synced_by: str) -> None:
        """계정 설정 반영 기록(있으면 덮어씀)."""
    @abstractmethod
    def account_sync_lock(self, timeout_s: float) -> AbstractContextManager[bool]:
        """여러 인스턴스가 동시에 계정을 바꾸지 않도록 잡는 잠금(잡으면 True)."""
    @abstractmethod
    def counts(self) -> dict[str, int]: ...

    def candidate_stats(self) -> dict[str, Any] | None:
        """수집기(--mysql)가 저장한 quote_candidates 건수·마지막 수집 시각. MySQL 이 아니면 None."""
        return None

    # ── 수집 문장 활용(2026-12-20) — 기본은 '없음'(MySQL 이 아니면 quotes.json 만) ──
    def pool_version(self, mode: str) -> str:
        """추천 후보 수집 문장 묶음의 버전(바뀌었는지 보는 값)."""
        return "off"

    def pool_quotes(self, mode: str, quote_ids: list[str] | None = None) -> list[dict]:
        """추천 후보 수집 문장(quotes 행 + 태그 + page_id) — app/db/quote_pool.py."""
        return []

    def record_gap(self, kind: str, topics: list[str], modes: list[str], cautions: list[str], candidates: int) -> bool:
        """추천 결과 없음을 코드만으로 기록(학생 글 없음)."""
        return False

    def record_data_usage(self, kind: str, target_ids: list[int], usage_type: str) -> int:
        """데이터 활용 기록(게시판 '데이터 활용' 칸) — app/db/data_usage.py."""
        return 0

    def record_answer_usage(self, page_id: int | None, source_url: str | None) -> int:
        """수집 문장이 '오늘의 문장' 답으로 쓰였음(글 + 같은 주소의 공공데이터 항목)."""
        return 0

    # ── 음성 사용 기록(2026-12-23, 숫자만 — 글·소리·아이디 없음) ──
    def add_voice_event(self, event: dict) -> None:
        """받아쓰기·낭독 1건(길이·글자 수·첫 반응 시간·결과)."""

    def voice_audio_ms(self, kind: str, since: datetime) -> int:
        """``since``(UTC) 뒤로 쓴 소리 길이 합(하루 상한 확인)."""
        return 0

    def purge_voice_events(self, before: datetime) -> int:
        """오래된 음성 사용 기록 삭제. 지운 행 수."""
        return 0

    # ── 비동기 래퍼(블로킹 DB 호출을 스레드로 위임) ──
    async def arun(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """동기 메서드를 스레드 풀에서 실행합니다."""
        return await asyncio.to_thread(getattr(self, method), *args, **kwargs)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: datetime) -> datetime:
    """UTC naive 로 맞춤(DATETIME 컬럼·비교용)."""
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


class MemoryStore(DataStore):
    """테스트·오프라인용 메모리 저장소(스레드 안전)."""

    backend = "memory"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.quotes: dict[str, dict] = {}
        self.conversations: set[str] = set()
        self.recommendations: dict[str, dict] = {}
        self.reports: dict[str, dict] = {}
        self.drawing_sessions: dict[str, dict] = {}
        self.drawing_dialogues: dict[str, dict] = {}
        self.drawing_turns: dict[tuple[str, int], dict] = {}
        self.guard_events: list[dict] = []
        self.jobs: dict[str, dict] = {}
        self.users: dict[str, dict] = {}
        self.account_sync: dict[str, dict] = {}
        self._account_sync_lock = threading.Lock()
        self.pool_rows: list[dict] = []  # 테스트용 수집 문장 묶음(quote_pool.load_pool_rows 와 같은 모양)
        self.gaps: list[dict] = []
        self.usage: list[tuple[str, int, str]] = []
        self.voice_events: list[dict] = []

    def sync_quotes(self, quotes: list[Quote]) -> int:
        with self._lock:
            for q in quotes:
                self.quotes[q.quote_id] = q.model_dump()
        return len(quotes)

    def ensure_conversation(self, conversation_id: str) -> None:
        with self._lock:
            self.conversations.add(conversation_id)

    def find_recommendation(self, conversation_id: str | None, summary_hash: str) -> dict | None:
        with self._lock:
            for rec in reversed(list(self.recommendations.values())):
                if rec["summary_hash"] == summary_hash and rec.get("conversation_id") == conversation_id and conversation_id:
                    return dict(rec)
        return None

    def save_recommendation(self, rec: dict) -> None:
        with self._lock:
            self.recommendations[rec["recommendation_id"]] = {**rec, "created_at": _now().isoformat()}

    def get_recommendation(self, recommendation_id: str) -> dict | None:
        with self._lock:
            rec = self.recommendations.get(recommendation_id)
            return dict(rec) if rec else None

    def save_report(self, report: dict) -> None:
        with self._lock:
            self.reports[report["report_id"]] = {**report, "created_at": _now().isoformat()}

    def get_report(self, report_id: str) -> dict | None:
        with self._lock:
            rep = self.reports.get(report_id)
            return dict(rep) if rep else None

    def upsert_drawing_session(self, meta: dict) -> None:
        with self._lock:
            self.drawing_sessions[meta["session_id"]] = {**self.drawing_sessions.get(meta["session_id"], {}), **meta}

    def upsert_drawing_dialogue(self, meta: dict) -> None:
        """대화 요약 저장(처음 시작 시각은 유지)."""
        with self._lock:
            self.drawing_dialogues[meta["session_id"]] = {**self.drawing_dialogues.get(meta["session_id"], {}), **meta}

    def add_drawing_turns(self, rows: list[dict]) -> int:
        """대화 차례 묶음 저장(같은 세션·차례는 무시)."""
        with self._lock:
            added = 0
            for row in rows:
                key = (row["session_id"], int(row["turn_no"]))
                if key not in self.drawing_turns:
                    self.drawing_turns[key] = {**row, "created_at_utc": row.get("created_at_utc") or _now()}
                    added += 1
            return added

    def purge_drawing_turns(self, before: datetime) -> int:
        """보관 기간이 지난 대화 차례 삭제."""
        with self._lock:
            old = [k for k, v in self.drawing_turns.items() if _naive(v["created_at_utc"]) < _naive(before)]
            for k in old:
                self.drawing_turns.pop(k, None)
            return len(old)

    def add_guard_event(self, event: dict) -> None:
        with self._lock:
            self.guard_events.append({**event, "created_at": _now().isoformat()})

    def create_job(self, job: dict) -> None:
        with self._lock:
            self.jobs[job["job_id"]] = {**job, "created_at": _now().isoformat()}

    def update_job(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            if job_id in self.jobs:
                self.jobs[job_id].update(fields)

    def get_job(self, job_id: str) -> dict | None:
        with self._lock:
            job = self.jobs.get(job_id)
            return dict(job) if job else None

    def get_user(self, username: str) -> dict | None:
        with self._lock:
            user = self.users.get(username)
            return dict(user) if user else None

    def upsert_user(self, username: str, password_hash: str, role: str = "demo") -> None:
        with self._lock:
            self.users[username] = {"username": username, "password_hash": password_hash, "role": role,
                                    "is_active": 1, "failed_login_count": 0, "locked_until": None}

    def record_login(self, username: str, success: bool, max_failures: int, lock_minutes: int) -> None:
        with self._lock:
            user = self.users.get(username)
            if not user:
                return
            if success:
                user["failed_login_count"], user["locked_until"] = 0, None
            else:
                user["failed_login_count"] += 1
                if user["failed_login_count"] >= max_failures:
                    user["locked_until"] = _now() + timedelta(minutes=lock_minutes)

    def list_users(self, role: str) -> list[dict]:
        """역할별 계정(username·is_active)."""
        with self._lock:
            return [{"username": u["username"], "is_active": u.get("is_active", 1)}
                    for u in self.users.values() if u.get("role") == role]

    def set_user_active(self, username: str, active: bool) -> None:
        """계정 켜기·끄기(켤 때 잠금 해제)."""
        with self._lock:
            user = self.users.get(username)
            if not user:
                return
            user["is_active"] = 1 if active else 0
            if active:
                user["failed_login_count"], user["locked_until"] = 0, None

    def get_account_sync(self, source: str) -> dict | None:
        """마지막 계정 설정 반영 기록."""
        with self._lock:
            row = self.account_sync.get(source)
            return dict(row) if row else None

    def save_account_sync(self, source: str, generation: int, fingerprint: str, account_count: int,
                          expires_at: datetime | None, synced_by: str) -> None:
        """계정 설정 반영 기록 저장."""
        with self._lock:
            self.account_sync[source] = {"source": source, "generation": generation, "fingerprint": fingerprint,
                                         "account_count": account_count,
                                         "expires_at_utc": _naive(expires_at) if expires_at else None,
                                         "synced_by": synced_by, "synced_at_utc": _now()}

    @contextmanager
    def account_sync_lock(self, timeout_s: float) -> Iterator[bool]:
        """프로세스 안 잠금(메모리 저장소는 인스턴스 하나)."""
        got = self._account_sync_lock.acquire(timeout=max(0.0, timeout_s))
        try:
            yield got
        finally:
            if got:
                self._account_sync_lock.release()

    def pool_version(self, mode: str) -> str:
        """메모리 묶음 버전(건수와 내용)."""
        from app.db.quote_pool import POOL_STATUSES

        statuses = POOL_STATUSES.get(mode, ())
        if not statuses:
            return "off"
        rows = [r for r in self.pool_rows if r.get("servable") and r.get("review_status") in statuses]
        digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
        return f"{len(rows)}:{digest[:12]}"

    def pool_quotes(self, mode: str, quote_ids: list[str] | None = None) -> list[dict]:
        """메모리 묶음에서 상태(또는 ID)로 고릅니다."""
        from app.db.quote_pool import POOL_STATUSES

        if quote_ids:
            wanted = set(quote_ids)
            return [dict(r) for r in self.pool_rows if r["quote_id"] in wanted]
        statuses = POOL_STATUSES.get(mode, ())
        return [dict(r) for r in self.pool_rows if r.get("servable") and r.get("review_status") in statuses]

    def record_gap(self, kind: str, topics: list[str], modes: list[str], cautions: list[str], candidates: int) -> bool:
        with self._lock:
            self.gaps.append({"kind": kind, "topics": sorted(set(topics)), "modes": sorted(set(modes)),
                              "cautions": sorted(set(cautions)), "candidates": candidates})
        return True

    def record_data_usage(self, kind: str, target_ids: list[int], usage_type: str) -> int:
        ids = sorted({int(i) for i in target_ids if i})
        with self._lock:
            self.usage.extend((kind, i, usage_type) for i in ids)
        return len(ids)

    def record_answer_usage(self, page_id: int | None, source_url: str | None) -> int:
        return self.record_data_usage("crawl_page", [page_id] if page_id else [], "quote_answer")

    def add_voice_event(self, event: dict) -> None:
        with self._lock:
            self.voice_events.append({**event, "created_at_utc": _now()})

    def voice_audio_ms(self, kind: str, since: datetime) -> int:
        with self._lock:
            return sum(int(e["audio_ms"]) for e in self.voice_events
                       if e["kind"] == kind and e["created_at_utc"] >= _naive(since))

    def purge_voice_events(self, before: datetime) -> int:
        with self._lock:
            keep = [e for e in self.voice_events if e["created_at_utc"] >= _naive(before)]
            removed = len(self.voice_events) - len(keep)
            self.voice_events = keep
            return removed

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {"quotes": len(self.quotes), "recommendations": len(self.recommendations),
                    "reports": len(self.reports), "drawing_sessions": len(self.drawing_sessions),
                    "guard_events": len(self.guard_events), "jobs": len(self.jobs)}


class MySQLStore(DataStore):
    """MySQL(PyMySQL) 저장소."""

    backend = "mysql"

    def __init__(self, pool: MySQLPool) -> None:
        self.pool = pool

    def seed_codes(self) -> None:
        """주제·메시지·주의 코드 테이블을 채웁니다(멱등)."""
        self.pool.execute_many(
            "INSERT INTO topics (code, label, description) VALUES (%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE label=VALUES(label), description=VALUES(description)",
            [(c, l, f"수집·라벨링 주제: {l}") for c, l in TOPIC_LABELS.items()],
        )
        self.pool.execute_many(
            "INSERT INTO message_tags (code, label, definition) VALUES (%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE label=VALUES(label)",
            [(c, l, f"문장이 전하는 메시지: {l}") for c, l in MESSAGE_LABELS.items()],
        )
        self.pool.execute_many(
            "INSERT INTO caution_tags (code, label, definition) VALUES (%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE label=VALUES(label), definition=VALUES(definition)",
            [(c, l, d) for c, (l, d) in CAUTION_LABELS.items()],
        )

    def sync_quotes(self, quotes: list[Quote]) -> int:
        """JSON 원천 데이터를 MySQL 로 동기화합니다(태그 테이블 포함)."""
        self.seed_codes()
        rows = [
            (q.quote_id, q.text, q.original_text, q.original_language, q.author, q.author_death_year, q.work_title,
             q.source_type, q.source_detail, q.source_url, q.translator, q.translation_type, q.meaning,
             json.dumps(q.suitable_situations, ensure_ascii=False), q.caution_note, q.difficulty, q.rights_basis,
             q.usage_status, q.review_status, int(q.servable), q.collected_at)
            for q in quotes
        ]
        self.pool.execute_many(
            "INSERT INTO quotes (quote_id,text,original_text,original_language,author,author_death_year,work_title,"
            "source_type,source_detail,source_url,translator,translation_type,meaning,suitable_situations,caution_note,"
            "difficulty,rights_basis,usage_status,review_status,servable,collected_at) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE text=VALUES(text), meaning=VALUES(meaning), servable=VALUES(servable), "
            "usage_status=VALUES(usage_status), review_status=VALUES(review_status), caution_note=VALUES(caution_note), "
            "suitable_situations=VALUES(suitable_situations)",
            rows,
        )
        ids = [q.quote_id for q in quotes]
        with self.pool.connection() as conn, conn.cursor() as cur:
            placeholders = ",".join(["%s"] * len(ids))
            for table in ("quote_topic_tags", "quote_message_tags", "quote_caution_tags"):
                cur.execute(f"DELETE FROM {table} WHERE quote_id IN ({placeholders})", ids)  # nosec B608 - 테이블명은 상수
            cur.executemany("INSERT INTO quote_topic_tags VALUES (%s,%s)",
                            [(q.quote_id, t) for q in quotes for t in q.topic_tags])
            cur.executemany("INSERT INTO quote_message_tags VALUES (%s,%s)",
                            [(q.quote_id, m) for q in quotes for m in q.message_tags])
            cur.executemany("INSERT INTO quote_caution_tags VALUES (%s,%s)",
                            [(q.quote_id, c) for q in quotes for c in q.caution_tags])
        logger.info("MySQL 문구 동기화 %d건", len(quotes))
        return len(quotes)

    def ensure_conversation(self, conversation_id: str) -> None:
        self.pool.execute("INSERT IGNORE INTO conversations (conversation_id) VALUES (%s)", (conversation_id,))

    def find_recommendation(self, conversation_id: str | None, summary_hash: str) -> dict | None:
        if not conversation_id:
            return None
        row = self.pool.fetch_one(
            "SELECT * FROM recommendations WHERE conversation_id=%s AND summary_hash=%s "
            "ORDER BY created_at DESC LIMIT 1", (conversation_id, summary_hash))
        return self._decode_rec(row)

    def save_recommendation(self, rec: dict) -> None:
        self.pool.execute(
            "INSERT INTO recommendations (recommendation_id, conversation_id, summary_hash, masked_summary, quote_id, "
            "status, reason, matched_topics, matched_messages, engine, latency_ms) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (rec["recommendation_id"], rec.get("conversation_id"), rec["summary_hash"], rec["masked_summary"],
             rec.get("quote_id"), rec["status"], rec.get("reason"),
             json.dumps(rec.get("matched_topics", []), ensure_ascii=False),
             json.dumps(rec.get("matched_messages", []), ensure_ascii=False), rec["engine"], rec["latency_ms"]),
        )

    @staticmethod
    def _decode_rec(row: dict | None) -> dict | None:
        if not row:
            return None
        out = dict(row)
        for key in ("matched_topics", "matched_messages"):
            if isinstance(out.get(key), str):
                out[key] = json.loads(out[key])
        if isinstance(out.get("created_at"), datetime):
            out["created_at"] = out["created_at"].isoformat()
        return out

    def get_recommendation(self, recommendation_id: str) -> dict | None:
        return self._decode_rec(self.pool.fetch_one(
            "SELECT * FROM recommendations WHERE recommendation_id=%s", (recommendation_id,)))

    def save_report(self, report: dict) -> None:
        self.pool.execute(
            "INSERT INTO reports (report_id, conversation_id, recommendation_id, title) VALUES (%s,%s,%s,%s)",
            (report["report_id"], report.get("conversation_id"), report["recommendation_id"], report["title"]))

    def get_report(self, report_id: str) -> dict | None:
        row = self.pool.fetch_one("SELECT * FROM reports WHERE report_id=%s", (report_id,))
        if row and isinstance(row.get("created_at"), datetime):
            row["created_at"] = row["created_at"].isoformat()
        return row

    def upsert_drawing_session(self, meta: dict) -> None:
        self.pool.execute(
            "INSERT INTO drawing_sessions (session_id, status, guesses_used, used_hint, outcome, ended_at) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE status=VALUES(status), "
            "guesses_used=VALUES(guesses_used), used_hint=VALUES(used_hint), outcome=VALUES(outcome), "
            "ended_at=VALUES(ended_at)",
            (meta["session_id"], meta["status"], meta.get("guesses_used", 0), int(meta.get("used_hint", False)),
             meta.get("outcome"), meta.get("ended_at")))

    def upsert_drawing_dialogue(self, meta: dict) -> None:
        """그림 대화 요약 1행 저장(있으면 갱신, started_at_utc 는 처음 값 유지). SQL 은 상수 + 바인딩만 사용."""
        self.pool.execute(
            "INSERT INTO drawing_dialogues (session_id, consent, question_type, outcome, guesses_used, hints_given, "
            "child_turns, child_chars, reflection_answered, engine, started_at_utc, closed_at_utc) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
            "consent=VALUES(consent), question_type=VALUES(question_type), outcome=VALUES(outcome), "
            "guesses_used=VALUES(guesses_used), hints_given=VALUES(hints_given), child_turns=VALUES(child_turns), "
            "child_chars=VALUES(child_chars), reflection_answered=VALUES(reflection_answered), "
            "engine=VALUES(engine), closed_at_utc=VALUES(closed_at_utc)",
            (meta["session_id"], int(bool(meta.get("consent"))), meta.get("question_type", "favorite"), meta.get("outcome"),
             int(meta.get("guesses_used", 0)), int(meta.get("hints_given", 0)), int(meta.get("child_turns", 0)),
             int(meta.get("child_chars", 0)), int(bool(meta.get("reflection_answered"))), (meta.get("engine") or "")[:60],
             _naive(meta.get("started_at_utc") or _now()), _naive(meta["closed_at_utc"]) if meta.get("closed_at_utc") else None))

    def add_drawing_turns(self, rows: list[dict]) -> int:
        """대화 차례 묶음 저장(같은 세션·차례는 무시)."""
        if not rows:
            return 0
        return self.pool.execute_many(
            "INSERT IGNORE INTO drawing_turns (session_id, turn_no, speaker, kind, text, char_len, morph_count, "
            "noun_count, verdict, engine, latency_ms, created_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            [(r["session_id"], int(r["turn_no"]), r["speaker"], r["kind"][:24], (r.get("text") or None) and r["text"][:300],
              int(r.get("char_len", 0)), int(r.get("morph_count", 0)), int(r.get("noun_count", 0)),
              (r.get("verdict") or "pass")[:12], (r.get("engine") or "")[:60], r.get("latency_ms"),
              _naive(r.get("created_at_utc") or _now())) for r in rows])

    def purge_drawing_turns(self, before: datetime) -> int:
        """보관 기간이 지난 대화 차례 삭제."""
        return self.pool.execute("DELETE FROM drawing_turns WHERE created_at_utc < %s LIMIT 5000", (_naive(before),))

    def add_guard_event(self, event: dict) -> None:
        self.pool.execute(
            "INSERT INTO guard_events (request_id, graph, guard, verdict, category, detail) VALUES (%s,%s,%s,%s,%s,%s)",
            (event["request_id"], event["graph"], event["guard"], event["verdict"], event.get("category"),
             (event.get("detail") or "")[:300]))

    def create_job(self, job: dict) -> None:
        self.pool.execute(
            "INSERT INTO jobs (job_id, job_type, status, progress, params, created_by) VALUES (%s,%s,%s,%s,%s,%s)",
            (job["job_id"], job["job_type"], job["status"], job.get("progress", 0),
             json.dumps(job.get("params", {}), ensure_ascii=False), job["created_by"]))

    def update_job(self, job_id: str, **fields: Any) -> None:
        allowed = {"status", "progress", "result_path", "error"}
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if not sets:
            return
        clause = ", ".join(f"{k}=%s" for k, _ in sets)  # 컬럼명은 화이트리스트에서만 옴
        self.pool.execute(f"UPDATE jobs SET {clause} WHERE job_id=%s", [v for _, v in sets] + [job_id])  # nosec B608

    def get_job(self, job_id: str) -> dict | None:
        row = self.pool.fetch_one("SELECT * FROM jobs WHERE job_id=%s", (job_id,))
        if row and isinstance(row.get("params"), str):
            row["params"] = json.loads(row["params"])
        return row

    def get_user(self, username: str) -> dict | None:
        return self.pool.fetch_one("SELECT * FROM users WHERE username=%s", (username,))

    def upsert_user(self, username: str, password_hash: str, role: str = "demo") -> None:
        self.pool.execute(
            "INSERT INTO users (username, password_hash, role) VALUES (%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE password_hash=VALUES(password_hash), role=VALUES(role)",
            (username, password_hash, role))

    def record_login(self, username: str, success: bool, max_failures: int, lock_minutes: int) -> None:
        if success:
            self.pool.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE username=%s", (username,))
        else:
            self.pool.execute(
                "UPDATE users SET failed_login_count=failed_login_count+1, "
                "locked_until=IF(failed_login_count>=%s, DATE_ADD(UTC_TIMESTAMP(), INTERVAL %s MINUTE), locked_until) "  # MySQL은 SET 을 왼쪽부터 평가(이미 +1 반영)
                
                "WHERE username=%s", (max_failures, lock_minutes, username))

    def list_users(self, role: str) -> list[dict]:
        """역할별 계정(username·is_active). 해시는 읽지 않습니다."""
        return self.pool.fetch_all("SELECT username, is_active FROM users WHERE role=%s ORDER BY username", (role,))

    def set_user_active(self, username: str, active: bool) -> None:
        """계정 켜기·끄기(켤 때 실패 횟수·잠금 해제)."""
        if active:
            self.pool.execute("UPDATE users SET is_active=1, failed_login_count=0, locked_until=NULL WHERE username=%s",
                              (username,))
        else:
            self.pool.execute("UPDATE users SET is_active=0 WHERE username=%s", (username,))

    def get_account_sync(self, source: str) -> dict | None:
        """마지막 계정 설정 반영 기록."""
        return self.pool.fetch_one("SELECT * FROM account_sync_state WHERE source=%s", (source,))

    def save_account_sync(self, source: str, generation: int, fingerprint: str, account_count: int,
                          expires_at: datetime | None, synced_by: str) -> None:
        """계정 설정 반영 기록 저장(있으면 덮어씀)."""
        self.pool.execute(
            "INSERT INTO account_sync_state (source, generation, fingerprint, account_count, expires_at_utc, synced_by, "
            "synced_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE generation=VALUES(generation), "
            "fingerprint=VALUES(fingerprint), account_count=VALUES(account_count), "
            "expires_at_utc=VALUES(expires_at_utc), synced_by=VALUES(synced_by), synced_at_utc=VALUES(synced_at_utc)",
            (source, generation, fingerprint, account_count, _naive(expires_at) if expires_at else None,
             synced_by[:80], _now()))

    @contextmanager
    def account_sync_lock(self, timeout_s: float) -> Iterator[bool]:
        """MySQL GET_LOCK(같은 연결에서 잡고 풂). 프로세스가 죽어 연결이 끊기면 MySQL 이 자동으로 풉니다."""
        with self.pool.connection() as conn, conn.cursor() as cur:
            got = False
            try:
                cur.execute("SELECT GET_LOCK(%s, %s) AS got", (ACCOUNT_SYNC_LOCK, max(0, int(timeout_s))))
                got = int((cur.fetchone() or {}).get("got") or 0) == 1
                yield got
            finally:
                if got:
                    try:
                        cur.execute("SELECT RELEASE_LOCK(%s) AS released", (ACCOUNT_SYNC_LOCK,))
                    except Exception:  # 연결이 끊겼으면 MySQL 이 이미 풀었음
                        logger.warning("계정 동기화 잠금 해제 실패(연결 종료로 자동 해제)", exc_info=True)

    def pool_version(self, mode: str) -> str:
        from app.db.quote_pool import pool_version

        return pool_version(self.pool, mode)

    def pool_quotes(self, mode: str, quote_ids: list[str] | None = None) -> list[dict]:
        from app.db.quote_pool import load_pool_rows

        return load_pool_rows(self.pool, mode, quote_ids)

    def record_gap(self, kind: str, topics: list[str], modes: list[str], cautions: list[str], candidates: int) -> bool:
        from app.db.quote_pool import record_gap

        return record_gap(self.pool, kind, topics, modes, cautions, candidates)

    def record_data_usage(self, kind: str, target_ids: list[int], usage_type: str) -> int:
        from app.db.data_usage import DataUsageRepository

        return DataUsageRepository(self.pool).record(kind, target_ids, usage_type)

    def record_answer_usage(self, page_id: int | None, source_url: str | None) -> int:
        from app.db.data_usage import DataUsageRepository

        return DataUsageRepository(self.pool).record_page_and_items(page_id, source_url, "quote_answer")

    def add_voice_event(self, event: dict) -> None:
        self.pool.execute(
            "INSERT INTO voice_events (created_at_utc, kind, feature, status, reason, audio_ms, chars, turns, first_ms, model) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (_now(), event["kind"], event["feature"], event["status"], event.get("reason"), int(event.get("audio_ms") or 0),
             int(event.get("chars") or 0), int(event.get("turns") or 0), event.get("first_ms"), event["model"]))

    def voice_audio_ms(self, kind: str, since: datetime) -> int:
        row = self.pool.fetch_one("SELECT COALESCE(SUM(audio_ms), 0) AS ms FROM voice_events "
                                  "WHERE kind=%s AND created_at_utc >= %s", (kind, _naive(since)))
        return int((row or {}).get("ms") or 0)

    def purge_voice_events(self, before: datetime) -> int:
        return int(self.pool.execute("DELETE FROM voice_events WHERE created_at_utc < %s LIMIT 5000", (_naive(before),)) or 0)

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for table in ("quotes", "recommendations", "reports", "drawing_sessions", "guard_events", "jobs"):
            row = self.pool.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")  # nosec B608 - 상수 테이블명
            out[table] = int(row["n"]) if row else 0
        return out

    def candidate_stats(self) -> dict[str, Any] | None:
        # collected_at 은 TIMESTAMP 라 MySQL 이 '세션 시간대(예: 한국 PC 는 KST)'로 바꿔 시간대 없이 돌려줍니다.
        # 그 값을 UTC 로 오해하면 9시간 늦게 보이므로, 시간대와 무관한 UNIX 시각으로 받아 UTC 로 표시합니다.
        row = self.pool.fetch_one("SELECT COUNT(*) AS n, UNIX_TIMESTAMP(MAX(collected_at)) AS last_ts "
                                  "FROM quote_candidates")
        if not row:
            return {"count": 0, "last_at": None}
        last_ts = row.get("last_ts")
        last_at = (datetime.fromtimestamp(float(last_ts), tz=timezone.utc).isoformat(timespec="seconds")
                   if last_ts is not None else None)
        return {"count": int(row.get("n") or 0), "last_at": last_at}


def utcnow() -> datetime:
    """UTC 현재 시각(naive) — 잠금 시간 비교용."""
    return _now()
