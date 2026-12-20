"""후보 선별 저장소(Repository) — quote_candidates·crawl_work_pages 읽기, candidate_reviews·quotes 쓰기.

모든 SQL 은 %s 파라미터 바인딩만 씁니다. 추천 후보 등록(quotes·태그·candidate_reviews)은 한 트랜잭션으로 묶어
중간에 멈춰도 '반쯤 등록된 문장'이 남지 않게 합니다. 동시에 두 선별이 돌지 않게 MySQL GET_LOCK 을 겁니다.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Any

from app.db.data_usage import DataUsageRepository
from app.db.quote_pool import CRAWL_QUOTE_START
from crawler.curation.models import CandidateRow, PageInfo, Screened, Verdict

logger = logging.getLogger("crawler.curation")

LOCK_NAME = "aidul_curation"
SOURCE_TYPE_TEXT = {"literature": "문학", "speech": "연설", "interview": "인터뷰", "publisher_intro": "출판사 소개",
                    "institution_record": "기관 기록"}
SITE_TEXT = {"mediawiki": "위키문헌", "gutendex": "Project Gutenberg"}
SCREENED_NOTE = "AI 1차 선별(사람 검토 전)"
REVIEWED_NOTE = "사람 검토 완료"


def _now() -> datetime:
    """UTC naive(DATETIME(3) 컬럼용)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def https_or_none(url: str | None) -> str | None:
    """https 주소만(화면 링크로 쓰임)."""
    value = str(url or "").strip()
    return value[:500] if value.startswith("https://") else None


class CurationRepository:
    """선별 단계의 SQL 모음."""

    def __init__(self, pool: Any) -> None:
        """MySQLPool."""
        self.pool = pool

    @contextmanager
    def lock(self) -> Iterator[bool]:
        """선별 잠금(기다리지 않음). 이미 다른 선별이 돌면 False."""
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT GET_LOCK(%s, 0) AS got", (LOCK_NAME,))
            got = int((cur.fetchone() or {}).get("got") or 0) == 1
            try:
                yield got
            finally:
                if got:
                    try:
                        cur.execute("SELECT RELEASE_LOCK(%s)", (LOCK_NAME,))
                    except Exception:  # 연결이 끝나면 잠금은 저절로 풀림
                        logger.warning("선별 잠금 해제 실패(연결 종료로 자동 해제)", exc_info=True)

    def pages(self) -> tuple[dict[str, PageInfo], dict[str, PageInfo]]:
        """수집 완료 글(주소별, 이름별) — 후보 문장의 언어·이용 확인 상태·작가를 알기 위해."""
        rows = self.pool.fetch_all(
            "SELECT p.page_id, p.url, p.name, p.language, p.author, p.work, p.rights, p.api, "
            "m.source_type, m.usage_status, w.author_death_year FROM crawl_work_pages p "
            "LEFT JOIN crawl_page_meta m ON m.page_id = p.page_id LEFT JOIN crawl_works w ON w.work_key = p.work_key "
            "WHERE p.status = 'collected'")
        by_url: dict[str, PageInfo] = {}
        by_name: dict[str, PageInfo] = {}
        for r in rows:
            info = PageInfo(int(r["page_id"]), str(r["url"]), str(r["name"]), str(r["language"] or ""),
                            str(r["author"] or ""), str(r["work"] or ""), str(r["rights"] or ""),
                            str(r["source_type"] or "literature"), str(r["usage_status"] or "public_domain"),
                            str(r["api"] or ""), r.get("author_death_year"))
            by_url[info.url] = info
            by_name[info.name[:100]] = info
        return by_url, by_name

    def pending(self, limit: int) -> list[CandidateRow]:
        """아직 선별하지 않은 후보 문장(오래된 순)."""
        by_url, by_name = self.pages()
        rows = self.pool.fetch_all(
            "SELECT c.candidate_id, c.raw_text, c.author, c.work_title, c.source_name, c.source_url, c.collected_at "
            "FROM quote_candidates c LEFT JOIN candidate_reviews r ON r.candidate_id = c.candidate_id "
            "WHERE c.status = 'collected' AND r.candidate_id IS NULL ORDER BY c.candidate_id LIMIT %s",
            (max(1, int(limit)),))
        out: list[CandidateRow] = []
        for r in rows:
            page = by_url.get(str(r["source_url"])) or by_name.get(str(r["source_name"])[:100])
            collected = r.get("collected_at")
            out.append(CandidateRow(int(r["candidate_id"]), str(r["raw_text"]), str(r["author"] or ""),
                                    str(r["work_title"] or ""), str(r["source_name"]), str(r["source_url"]),
                                    collected.date() if isinstance(collected, datetime) else collected, page))
        return out

    def record_screened(self, items: list[Screened], run_id: int | None, now: datetime | None = None) -> int:
        """규칙 판정(제외·사람 확인)을 남깁니다 — 다음 실행이 같은 문장을 다시 보지 않게."""
        moment = now or _now()
        rows = [(s.row.candidate_id, s.row.page.page_id if s.row.page else None, s.stage, ",".join(s.reasons)[:120],
                 "rule", run_id, moment, moment) for s in items]
        return self.pool.execute_many(
            "INSERT INTO candidate_reviews (candidate_id, page_id, stage, reason, engine, run_id, created_at_utc, "
            "updated_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE stage=VALUES(stage), "
            "reason=VALUES(reason), engine=VALUES(engine), run_id=VALUES(run_id), updated_at_utc=VALUES(updated_at_utc)",
            rows)

    def record_verdicts(self, pairs: list[tuple[Screened, Verdict]], run_id: int | None,
                        now: datetime | None = None) -> int:
        """AI 판정(제외·사람 확인·통과 대기)을 남깁니다(등록한 문장은 promote 가 따로 남김)."""
        moment = now or _now()
        rows = []
        for s, v in pairs:
            rows.append((v.candidate_id, s.row.page.page_id if s.row.page else None, v.stage, ",".join(v.reasons)[:120],
                         v.score, json.dumps(v.judge_json(), ensure_ascii=False),
                         json.dumps(v.labels_json(), ensure_ascii=False), v.engine[:48], run_id, moment, moment))
        return self.pool.execute_many(
            "INSERT INTO candidate_reviews (candidate_id, page_id, stage, reason, score, judge, labels, engine, run_id, "
            "created_at_utc, updated_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
            "stage=VALUES(stage), reason=VALUES(reason), score=VALUES(score), judge=VALUES(judge), labels=VALUES(labels), "
            "engine=VALUES(engine), run_id=VALUES(run_id), updated_at_utc=VALUES(updated_at_utc)", rows)

    def pool_size(self) -> int:
        """지금 서비스 중인 수집 문장 수(AI 선별 + 사람 승인)."""
        row = self.pool.fetch_one(
            "SELECT COUNT(*) AS n FROM quotes q JOIN candidate_reviews r ON r.quote_id = q.quote_id "
            "WHERE q.servable = 1 AND q.review_status IN ('ai_screened','human_reviewed')")
        return int((row or {}).get("n") or 0)

    def ensure_codes(self) -> None:
        """주제·메시지·주의 코드 표(FK 대상)를 채웁니다 — 웹 서버를 MySQL 로 켜기 전에도 선별이 되게."""
        from app.db.store import MySQLStore

        MySQLStore(self.pool).seed_codes()

    def promote(self, s: Screened, v: Verdict, run_id: int | None, now: datetime | None = None) -> str:
        """추천 후보로 등록: quotes(Q10001~) + 태그 + candidate_reviews(promoted) — 한 트랜잭션.

        Returns:
            새 quote_id.
        """
        moment = now or _now()
        row, page = s.row, s.row.page
        if page is None:
            raise ValueError("출처 글 정보 없는 문장은 등록하지 않아요.")
        with self.pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT MAX(CAST(SUBSTRING(quote_id, 2) AS UNSIGNED)) AS n FROM quotes "
                        "WHERE quote_id REGEXP '^Q1[0-9]{4}$'")
            last = int((cur.fetchone() or {}).get("n") or 0)
            number = max(last + 1, CRAWL_QUOTE_START)
            if number > 19999:
                raise ValueError("수집 문장 ID(Q10001~Q19999)를 모두 썼어요.")
            quote_id = f"Q{number}"
            site = SITE_TEXT.get(page.api) or (row.source_name or page.name)[:40]
            collected = row.collected_at if isinstance(row.collected_at, date) else moment.date()
            cur.execute(
                "INSERT INTO quotes (quote_id,text,original_text,original_language,author,author_death_year,work_title,"
                "source_type,source_detail,source_url,translator,translation_type,meaning,suitable_situations,"
                "caution_note,difficulty,rights_basis,usage_status,review_status,servable,collected_at) "
                "VALUES (%s,%s,NULL,'ko',%s,%s,%s,%s,%s,%s,NULL,'none',%s,%s,NULL,%s,%s,'pd_expired_candidate',"
                "'ai_screened',1,%s)",
                (quote_id, row.text[:500], (row.author or page.author or "작자 미상")[:100], page.author_death_year,
                 (row.work_title or page.work or page.name)[:200], SOURCE_TYPE_TEXT.get(page.source_type, "문학"),
                 f"{site} 원문 · 웹크롤러 수집 · {SCREENED_NOTE}"[:300], https_or_none(row.source_url or page.url),
                 v.meaning[:400], json.dumps(v.situations, ensure_ascii=False),
                 "easy" if v.scores.get("easy", 0) >= 0.7 else "medium",
                 (page.rights or "저작권 보호기간 만료 확인(웹크롤러)")[:300], collected))
            cur.executemany("INSERT INTO quote_topic_tags VALUES (%s,%s)", [(quote_id, t) for t in v.topics])
            cur.executemany("INSERT INTO quote_message_tags VALUES (%s,%s)", [(quote_id, m) for m in v.messages])
            cur.executemany("INSERT INTO quote_caution_tags VALUES (%s,%s)", [(quote_id, c) for c in v.cautions])
            cur.execute(
                "INSERT INTO candidate_reviews (candidate_id, page_id, stage, reason, score, judge, labels, engine, "
                "quote_id, run_id, created_at_utc, updated_at_utc) VALUES (%s,%s,'promoted',NULL,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE stage='promoted', reason=NULL, score=VALUES(score), judge=VALUES(judge), "
                "labels=VALUES(labels), engine=VALUES(engine), quote_id=VALUES(quote_id), run_id=VALUES(run_id), "
                "updated_at_utc=VALUES(updated_at_utc)",
                (row.candidate_id, page.page_id, v.score, json.dumps(v.judge_json(), ensure_ascii=False),
                 json.dumps(v.labels_json(), ensure_ascii=False), v.engine[:48], quote_id, run_id, moment, moment))
        DataUsageRepository(self.pool).record_page_and_items(page.page_id, row.source_url or page.url, "quote_pool",
                                                             moment)
        logger.info("추천 후보 등록 %s ← 후보 %s(글 %s)", quote_id, row.candidate_id, page.page_id)
        return quote_id

    # ── 사람 검토(python -m crawler.curate list|approve|reject|export) ──
    def reviews(self, stage: str | None, limit: int = 50) -> list[dict[str, Any]]:
        """검토 목록(최근 순)."""
        where, params = ("WHERE r.stage = %s", [stage]) if stage else ("", [])
        return self.pool.fetch_all(
            "SELECT r.candidate_id, r.page_id, r.stage, r.reason, r.score, r.labels, r.engine, r.quote_id, "
            "r.reviewed_by, r.updated_at_utc, c.raw_text, c.author, c.work_title, c.source_url "
            f"FROM candidate_reviews r JOIN quote_candidates c ON c.candidate_id = r.candidate_id {where} "  # nosec B608 - 상수 조건만 조립
            "ORDER BY r.updated_at_utc DESC, r.candidate_id DESC LIMIT %s", [*params, max(1, min(int(limit), 5000))])

    def approve(self, quote_id: str, reviewer: str) -> bool:
        """사람 승인: ai_screened → human_reviewed(출처 표시의 '사람 검토 전'도 바꿈)."""
        with self.pool.connection() as conn, conn.cursor() as cur:
            n = cur.execute(
                "UPDATE quotes SET review_status='human_reviewed', servable=1, "
                "source_detail=REPLACE(source_detail, %s, %s) WHERE quote_id=%s",
                (SCREENED_NOTE, REVIEWED_NOTE, quote_id))
            cur.execute("UPDATE candidate_reviews SET stage='approved', reviewed_by=%s, updated_at_utc=%s "
                        "WHERE quote_id=%s", (reviewer[:64], _now(), quote_id))
        return bool(n)

    def reject(self, quote_id: str, reviewer: str, reason: str) -> bool:
        """사람 제외: 서비스에서 내림(servable=0, rejected). 지난 추천 기록을 위해 행은 지우지 않음."""
        with self.pool.connection() as conn, conn.cursor() as cur:
            n = cur.execute("UPDATE quotes SET review_status='rejected', servable=0 WHERE quote_id=%s", (quote_id,))
            cur.execute("UPDATE candidate_reviews SET stage='human_rejected', reviewed_by=%s, reason=%s, "
                        "updated_at_utc=%s WHERE quote_id=%s", (reviewer[:64], reason[:120], _now(), quote_id))
        return bool(n)

    def stage_counts(self) -> dict[str, int]:
        """단계별 건수(대시보드·회의 자료)."""
        rows = self.pool.fetch_all("SELECT stage, COUNT(*) AS n FROM candidate_reviews GROUP BY stage")
        return {str(r["stage"]): int(r["n"] or 0) for r in rows}
