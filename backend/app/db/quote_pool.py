"""수집 문장 추천 후보 묶음(quote pool)·추천 결과 없음 기록(2026-12-20) — SQL 한곳 모음.

수집기(crawler.curate)가 AI 1차 선별한 문장은 ``quotes`` 표에 ID ``Q10001``부터 들어갑니다(추천 기록 recommendations 의
FK 가 quotes 를 가리키므로 같은 표를 씁니다). 어느 문장이 수집 문장인지는 ``candidate_reviews.quote_id`` 로 압니다.

    review_status
        ai_screened     : AI 1차 선별(LLM-as-a-Judge 통과) — 사람 검토 전. 출처 표시에 '사람 검토 전'을 붙임
        human_reviewed  : 사람이 승인(python -m crawler.curate approve)
        rejected        : 사람이 제외(servable=0)

웹 서버(QuoteService)와 수집기 이미지 모두 이 모듈을 씁니다(Dockerfile.crawler 의 ``COPY backend/app/db``).
모든 SQL 은 %s 파라미터 바인딩만 사용합니다.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)

POOL_STATUSES: dict[str, tuple[str, ...]] = {
    "off": (),
    "reviewed": ("human_reviewed",),
    "screened": ("human_reviewed", "ai_screened"),
}
CRAWL_QUOTE_START = 10001  # 수집 문장 ID 시작(Q10001) — quotes.json(Q001~Q999)과 겹치지 않음
CRAWL_QUOTE_RE = re.compile(r"^Q1\d{4}$")
GAP_KINDS = ("no_candidate", "llm_none", "exhausted")
GAP_RETENTION_DAYS = 90
QUOTE_COLUMNS = ("quote_id, text, original_text, original_language, author, author_death_year, work_title, "
                 "source_type, source_detail, source_url, translator, translation_type, meaning, "
                 "suitable_situations, caution_note, difficulty, rights_basis, usage_status, review_status, "
                 "servable, collected_at")


def is_crawl_quote(quote_id: str | None) -> bool:
    """수집 문장(Q10001~Q19999)인지."""
    return bool(quote_id and CRAWL_QUOTE_RE.match(quote_id))


def _now() -> datetime:
    """UTC naive(DATETIME(3) 컬럼용)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _in(values: tuple[str, ...] | list[Any]) -> str:
    """IN 절 자리표시자(%s,%s,…)."""
    return ",".join(["%s"] * len(values))


def pool_version(pool: Any, mode: str) -> str:
    """추천 후보 묶음이 바뀌었는지 보는 값('건수:마지막 수정 시각'). 표가 없거나 꺼져 있으면 'off'."""
    statuses = POOL_STATUSES.get(mode, ())
    if not statuses:
        return "off"
    try:
        row = pool.fetch_one(
            "SELECT COUNT(*) AS n, MAX(q.updated_at) AS m FROM quotes q JOIN candidate_reviews r "
            f"ON r.quote_id = q.quote_id WHERE q.servable = 1 AND q.review_status IN ({_in(statuses)})",  # nosec B608 - 자리표시자만 조립
            list(statuses))
        return f"{int((row or {}).get('n') or 0)}:{(row or {}).get('m') or ''}"
    except Exception:  # 표가 없으면(새 schema.sql 적용 전) 묶음 없음
        logger.warning("수집 문장 묶음 버전 조회 실패 — 이번에는 quotes.json 만 써요.", exc_info=True)
        return "off"


def load_pool_rows(pool: Any, mode: str, quote_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """추천 후보 수집 문장(quotes 행 + 태그 + 게시판 page_id).

    Args:
        mode: off | reviewed | screened.
        quote_ids: 주면 상태와 상관없이 그 문장만(지난 추천 기록을 다시 볼 때 — 이제 묶음에 없는 문장도 보여 줌).
    """
    rows: list[dict[str, Any]] = []
    try:
        if quote_ids:
            ids = [q for q in quote_ids if is_crawl_quote(q)][:200]
            if not ids:
                return rows
            where, params = f"q.quote_id IN ({_in(ids)})", list(ids)
        else:
            statuses = POOL_STATUSES.get(mode, ())
            if not statuses:
                return rows
            where, params = f"q.servable = 1 AND q.review_status IN ({_in(statuses)})", list(statuses)
        cols = ", ".join(f"q.{c.strip()}" for c in QUOTE_COLUMNS.split(","))
        rows = pool.fetch_all(
            f"SELECT {cols}, r.page_id FROM quotes q JOIN candidate_reviews r ON r.quote_id = q.quote_id "  # nosec B608 - 상수 컬럼·자리표시자만 조립
            f"WHERE {where} ORDER BY q.quote_id LIMIT 2000", params)
        if not rows:
            return rows
        ids = [r["quote_id"] for r in rows]
        tags: dict[str, dict[str, list[str]]] = {i: {"topic_tags": [], "message_tags": [], "caution_tags": []}
                                                 for i in ids}
        for table, column, key in (("quote_topic_tags", "topic_code", "topic_tags"),
                                   ("quote_message_tags", "message_code", "message_tags"),
                                   ("quote_caution_tags", "caution_code", "caution_tags")):
            for t in pool.fetch_all(f"SELECT quote_id, {column} AS code FROM {table} "  # nosec B608 - 상수 테이블·컬럼
                                    f"WHERE quote_id IN ({_in(ids)})", ids):
                tags[t["quote_id"]][key].append(str(t["code"]))
        for r in rows:
            r.update(tags[r["quote_id"]])
            if isinstance(r.get("suitable_situations"), str | bytes):
                r["suitable_situations"] = json.loads(r["suitable_situations"])
            r["servable"] = bool(r.get("servable"))
            r["collected_at"] = str(r.get("collected_at") or "")[:10]
        return rows
    except Exception:  # 묶음을 못 읽어도 추천은 quotes.json 으로 계속
        logger.warning("수집 문장 묶음 읽기 실패 — 이번에는 quotes.json 만 써요.", exc_info=True)
        return []


def record_gap(pool: Any, kind: str, topics: list[str], modes: list[str], cautions: list[str],
               candidates: int, at: datetime | None = None) -> bool:
    """추천 결과 없음을 코드만으로 남깁니다(학생 글·요약·계정 없음). 90일 지난 기록은 함께 지웁니다."""
    try:
        if kind not in GAP_KINDS:
            return False
        moment = at or _now()
        pool.execute(
            "INSERT INTO recommendation_gaps (created_at_utc, kind, topics, modes, cautions, candidates) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            (moment, kind, json.dumps(sorted(set(topics))[:6]), json.dumps(sorted(set(modes))[:8]),
             json.dumps(sorted(set(cautions))[:10]), max(0, min(int(candidates), 999))))
        pool.execute("DELETE FROM recommendation_gaps WHERE created_at_utc < %s LIMIT 500",
                     (moment - timedelta(days=GAP_RETENTION_DAYS),))
        return True
    except Exception:  # 기록 실패가 추천 응답을 막지 않게
        logger.warning("추천 결과 없음 기록 실패 kind=%s", kind, exc_info=True)
        return False


def gap_focus(pool: Any, days: int = 14, limit: int = 3) -> list[str]:
    """최근 days 일 동안 결과 없음에서 자주 나온 주제 코드(많은 순, 최대 limit) — 다음 작품 찾기 주제."""
    try:
        rows = pool.fetch_all("SELECT topics FROM recommendation_gaps WHERE created_at_utc >= %s "
                              "ORDER BY gap_id DESC LIMIT 2000", (_now() - timedelta(days=days),))
        counter: Counter[str] = Counter()
        for r in rows:
            raw = r.get("topics")
            values = json.loads(raw) if isinstance(raw, str | bytes) else (raw or [])
            counter.update(str(v) for v in values)
        return [code for code, _ in counter.most_common(limit)]
    except Exception:  # 표가 없으면 주제 없이(예전처럼) 찾기
        logger.warning("부족 주제 조회 실패 — 주제 없이 찾아요.", exc_info=True)
        return []


def gap_summary(pool: Any, days: int = 7) -> dict[str, Any]:
    """최근 days 일 결과 없음 요약(종류별·주제별 건수) — 대시보드·회의 자료용."""
    out: dict[str, Any] = {"days": days, "total": 0, "by_kind": {}, "by_topic": {}}
    try:
        rows = pool.fetch_all("SELECT kind, topics FROM recommendation_gaps WHERE created_at_utc >= %s "
                              "ORDER BY gap_id DESC LIMIT 5000", (_now() - timedelta(days=days),))
        kinds: Counter[str] = Counter()
        topics: Counter[str] = Counter()
        for r in rows:
            kinds[str(r["kind"])] += 1
            raw = r.get("topics")
            topics.update(str(v) for v in (json.loads(raw) if isinstance(raw, str | bytes) else (raw or [])))
        out.update(total=len(rows), by_kind=dict(kinds), by_topic=dict(topics))
        return out
    except Exception:
        logger.warning("결과 없음 요약 실패", exc_info=True)
        return out
