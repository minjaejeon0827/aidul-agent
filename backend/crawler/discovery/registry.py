"""3단계(중복 확인)·5단계(완료 처리) — 수집 대상 목록의 원본(MySQL)과 사람이 읽는 사본(YAML).

왜 YAML 파일이 아니라 DB 가 원본인가요?
- 웹 서버 워커 2개(Dockerfile ``--workers 2``)나 Cloud Run Job 이 같은 파일을 동시에 고치면 목록이 깨질 수 있고,
  Cloud Run Job 은 실행이 끝나면 컨테이너 파일이 사라집니다. MySQL 은 여러 서버가 함께 쓰고 트랜잭션으로 안전합니다.
- 그래서 ``crawl_works``·``crawl_work_pages`` 가 원본이고, ``data/crawler/sources.yaml``(대기열)과
  ``completed_sources.yaml``(완료 목록)은 바뀔 때마다 DB 에서 다시 만드는 사본입니다(같은 9개 항목 형식).
- 기본 수집처 ``crawler/sources.yaml``(사람이 승인한 목록)은 지우거나 고치지 않고, 중복 확인에만 씁니다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from crawler.discovery.http import ApiCall, classify_http_error
from crawler.discovery.models import (
    PageSource,
    SuggestedWork,
    WorkOutcome,
    host_of,
    url_hash,
    work_key,
)

logger = logging.getLogger("crawler.discovery")

QUEUE_FILE = "sources.yaml"
COMPLETED_FILE = "completed_sources.yaml"
QUEUE_HOSTS = ["ko.wikisource.org", "en.wikisource.org"]  # + 대기열 페이지의 승인 도메인(export 때 합침)
SOURCE_ORIGINS = frozenset({"openai_search", "official_api", "seed_source"})


def _json(value: Any) -> dict[str, Any]:
    """DB JSON 칸 → dict(PyMySQL 은 문자열로 돌려줌)."""
    if isinstance(value, dict):
        return value
    try:
        data = json.loads(value or "{}")
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def retry_work(row: dict[str, Any]) -> SuggestedWork:
    """다시 확인할 문학 작품(crawl_works 행) → SuggestedWork."""
    return SuggestedWork(title=row["title"], author=row["author"], region=row["region"], author_death_year=None,
                         genre=str(row["evidence"].get("source_type") or "literature"), why_for_teens="일시 장애 후 재확인")


def to_db(moment: datetime | None) -> datetime | None:
    """UTC aware → DB DATETIME(UTC, 시간대 표시 없음)."""
    return moment.replace(tzinfo=None) if moment else None


@dataclass
class KnownCatalog:
    """이미 알고 있는 작품·페이지(중복 제외 기준)."""

    keys: set[str] = field(default_factory=set)  # 수집 완료·대기·실패·최근 제외(재확인 전)·승인 대기 작품·출처
    urls: set[str] = field(default_factory=set)  # 이미 등록된 페이지 URL 해시
    metas: set[str] = field(default_factory=set)  # 출처 중복 기준: 말한 사람|날짜|자료명(crawl_page_meta.dedupe_key)
    titles: list[str] = field(default_factory=list)  # LLM 에 '이미 수집한 작품'으로 보낼 목록(작가 — 작품)
    source_titles: list[str] = field(default_factory=list)  # 웹 검색에 '이미 찾은 출처'로 보낼 목록(말한 사람 — 자료명)


def load_curated(path: Path) -> dict[str, Any]:
    """기본 수집처(crawler/sources.yaml) — 읽기만 합니다."""
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}


def crawl_failure_reason(outcome: dict[str, Any]) -> str:
    """수집기 결과(by_source 한 줄) → 실패 사유 코드."""
    status = outcome.get("status")
    error = str(outcome.get("error") or "")
    if status == "blocked":
        return "robots_blocked"
    if status == "stopped":
        return "stopped"
    if status == "timeout" or "Timeout" in error:
        return "timeout"
    match = re.search(r"\b([45]\d\d)\b", error)
    if match:
        return classify_http_error(status=int(match.group(1)))
    if "Connect" in error or "Network" in error:
        return "network"
    return "error"


class DiscoveryRepository:
    """자동 발견·수집 완료 기록 저장소(PyMySQL ``%s`` 바인딩만 사용)."""

    def __init__(self, pool: Any) -> None:
        """app.db.mysql.MySQLPool 을 받습니다."""
        self.pool = pool

    # ── 3단계: 중복 확인 ─────────────────────────────────────
    def known(self, now: datetime, curated: dict[str, Any]) -> KnownCatalog:
        """완료·대기·최근 제외 작품과 등록된 URL, 기본 수집처를 모읍니다."""
        cat = KnownCatalog()
        rows = self.pool.fetch_all(
            "SELECT work_key, title, author, status, recheck_at_utc, origin FROM crawl_works ORDER BY updated_at_utc DESC")
        naive_now = to_db(now)
        for r in rows:
            active_reject = r["status"] in {"rejected", "failed"} and (
                r["recheck_at_utc"] is None or r["recheck_at_utc"] > naive_now)
            if r["status"] in {"queued", "collected", "partial", "held"} or active_reject:
                cat.keys.add(r["work_key"])
                if r["status"] != "rejected":
                    target = cat.source_titles if r.get("origin") in SOURCE_ORIGINS else cat.titles
                    target.append(f"{r['author']} — {r['title']}")
        cat.urls.update(r["url_hash"] for r in self.pool.fetch_all("SELECT url_hash FROM crawl_work_pages"))
        cat.metas.update(r["dedupe_key"] for r in self.pool.fetch_all(
            "SELECT dedupe_key FROM crawl_page_meta WHERE dedupe_key IS NOT NULL"))
        for src in curated.get("sources", []):
            cat.keys.add(work_key(str(src.get("author", "")), str(src.get("work", ""))))
            cat.urls.add(url_hash(str(src.get("url", ""))))
            cat.titles.append(f"{src.get('author')} — {src.get('work')}")
        cat.titles = list(dict.fromkeys(cat.titles))
        cat.source_titles = list(dict.fromkeys(cat.source_titles))
        return cat

    def due_retries(self, now: datetime, limit: int = 40) -> list[dict[str, Any]]:
        """확인 API 일시 장애로 판정을 미룬 작품·출처 중 다시 확인할 때가 된 것(오래된 순)."""
        rows = self.pool.fetch_all(
            "SELECT work_key, title, author, region, origin, evidence FROM crawl_works WHERE status='rejected' "
            "AND reason='verify_unavailable' AND (recheck_at_utc IS NULL OR recheck_at_utc <= %s) "
            "ORDER BY updated_at_utc LIMIT %s", (to_db(now), limit))
        for r in rows:
            r["evidence"] = _json(r.get("evidence"))
        return rows

    def release_held(self, policy: Any, now: datetime) -> dict[str, int]:
        """승인 대기(held) 출처 중 도메인이 승인된 것은 '지금 다시 확인'으로, 차단된 것은 제외로 옮깁니다.

        승인됐다고 바로 대기열에 넣지 않습니다. 승인 대기 때는 페이지를 열어 보지 않았으므로(robots·라이선스·개인정보·
        ISBN 확인 전) 같은 실행의 '다시 확인'(retry_pending)이 2단계 확인을 처음부터 다시 합니다.
        """
        out = {"released": 0, "blocked": 0, "waiting": 0}
        for r in self.pool.fetch_all("SELECT work_key, evidence FROM crawl_works WHERE status='held'"):
            evidence = _json(r.get("evidence"))
            data = evidence.get("page") if isinstance(evidence.get("page"), dict) else None
            if not data:
                continue
            verdict = policy.status(str(data.get("url", "")))
            if verdict.status == "approved":
                self.pool.execute("UPDATE crawl_works SET status='rejected', reason='verify_unavailable', "
                                  "recheck_at_utc=%s, updated_at_utc=%s WHERE work_key=%s",
                                  (to_db(now - timedelta(seconds=1)), to_db(now), r["work_key"]))  # DATETIME(3) 반올림 대비
                out["released"] += 1
            elif verdict.status == "blocked":
                self.pool.execute("UPDATE crawl_works SET status='rejected', reason=%s, recheck_at_utc=NULL, "
                                  "updated_at_utc=%s WHERE work_key=%s", (verdict.reason, to_db(now), r["work_key"]))
                out["blocked"] += 1
            else:
                out["waiting"] += 1
        if out["released"]:
            logger.info("승인된 도메인의 출처 %s건을 다시 확인해요.", out["released"])
        return out

    def _insert_page(self, key: str, p: PageSource, now: datetime) -> int:
        """대기열 페이지 1개 + 추가 정보(crawl_page_meta)."""
        added = self.pool.execute(
            "INSERT IGNORE INTO crawl_work_pages (source_id, work_key, origin, api, name, url, url_hash, "
            "language, author, work, rights, mode, selector, status, queued_at_utc, updated_at_utc) "
            "VALUES (%s,%s,'discovered',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued',%s,%s)",
            (p.id, key, p.api[:24], p.name[:255], p.url[:500], url_hash(p.url), p.language, p.author[:100], p.work[:200],
             p.rights[:255], p.mode, p.selector[:255], to_db(now), to_db(now)))
        if added:
            row = self.pool.fetch_one("SELECT page_id FROM crawl_work_pages WHERE source_id=%s", (p.id,))
            if row:
                m = p.meta()
                self.pool.execute(
                    "INSERT IGNORE INTO crawl_page_meta (page_id, source_type, usage_status, collect_mode, organization, "
                    "published_on, translation, primary_score, domain, dedupe_key) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (row["page_id"], m["source_type"], m["usage_status"], m["collect_mode"], m["organization"] or None,
                     (m["published_on"] or None) and str(m["published_on"])[:10], m["translation"], m["primary_score"],
                     m["domain"], m["dedupe_key"]))
        return added

    def review_backlog(self) -> int:
        """사람 검토를 기다리는 후보 수(quote_candidates.status = collected)."""
        row = self.pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates WHERE status = 'collected'")
        return int((row or {}).get("n") or 0)

    def queued_ids(self) -> list[str]:
        """대기열 페이지 id(등록 순)."""
        return [r["source_id"] for r in self.pool.fetch_all(
            "SELECT source_id FROM crawl_work_pages WHERE status = 'queued' ORDER BY page_id")]

    def save_outcomes(self, outcomes: list[WorkOutcome], origin: str, run_id: int | None, now: datetime,
                      recheck_days: int, transient_minutes: int = 30) -> dict[str, int]:
        """작품·출처와 페이지를 저장합니다(새 것만 — 중복은 이미 걸렀음).

        일시 장애(verify_unavailable)로 못 본 것은 30일이 아니라 transient_minutes 뒤 다시 확인하고,
        승인 대기(held) 출처는 다시 확인 시각 없이 도메인이 승인될 때까지 둡니다.
        """
        works = pages = 0
        recheck = to_db(now + timedelta(days=recheck_days))
        soon = to_db(now + timedelta(minutes=max(transient_minutes, 1)))
        for o in outcomes:
            if o.status == "duplicate":
                continue
            o.evidence.setdefault("source_type", o.source_type)
            recheck_at = (soon if o.transient else recheck) if o.status == "rejected" else None
            self.pool.execute(
                "INSERT INTO crawl_works (work_key, title, author, region, language, author_death_year, origin, "
                "verified_by, status, reason, rights, evidence, recheck_at_utc, discover_run_id, first_seen_at_utc, "
                "updated_at_utc) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE status=VALUES(status), reason=VALUES(reason), "
                "author_death_year=VALUES(author_death_year), verified_by=VALUES(verified_by), rights=VALUES(rights), "
                "evidence=VALUES(evidence), recheck_at_utc=VALUES(recheck_at_utc), "
                "discover_run_id=VALUES(discover_run_id), updated_at_utc=VALUES(updated_at_utc)",
                (o.key, o.work.title[:200], o.work.author[:100], o.work.region, "ko" if o.work.region == "kr" else "en",
                 o.death_year, (o.origin or origin)[:16], (o.verified_by or "")[:40] or None, o.status, o.reason,
                 (o.rights or "")[:255], json.dumps(o.evidence, ensure_ascii=False, default=str), recheck_at, run_id,
                 to_db(now), to_db(now)))
            works += 1
            if o.status == "held" and isinstance(o.evidence.get("page"), dict):
                domain = host_of(str(o.evidence["page"].get("url", "")))
                if domain:
                    from crawler.discovery.domains import DomainRepository

                    DomainRepository(self.pool).note_pending(domain, str(o.evidence["page"]["url"]), o.source_type,
                                                             (o.origin or origin)[:16], now)
            for p in o.pages:
                pages += self._insert_page(o.key, p, now)
        return {"works": works, "pages": pages}

    def record_calls(self, calls: list[ApiCall], run_id: int | None) -> int:
        """API 호출 기록(대시보드 통계)."""
        rows = [(to_db(c.called_at), c.api, c.purpose, c.status, c.reason, c.http_status, c.duration_ms,
                 (c.target or "")[:255] or None, c.response_format, run_id) for c in calls]
        if not rows:
            return 0
        return self.pool.execute_many(
            "INSERT INTO crawl_api_calls (called_at_utc, api, purpose, status, reason, http_status, duration_ms, "
            "target, response_format, run_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)

    def prune_calls(self, older_than: datetime) -> int:
        """보관 기간이 지난 호출 기록 삭제(한 번에 최대 5000행 — 긴 잠금 방지)."""
        return self.pool.execute("DELETE FROM crawl_api_calls WHERE called_at_utc < %s LIMIT 5000", (to_db(older_than),))

    # ── 5단계: 수집 결과 반영 ────────────────────────────────
    def complete(self, source_ids: list[str], by_source: dict[str, Any], texts_dir: Path | None,
                 curated: dict[str, Any], run_id: int | None, now: datetime, max_attempts: int,
                 text_max_chars: int, outcome_status: str) -> dict[str, int]:
        """수집기 결과를 페이지·작품 상태와 호출 기록에 반영합니다.

        Args:
            source_ids: 이번 실행에서 수집하려던 소스 id.
            by_source: 수집기 result.json 의 by_source(소스별 ok·blocked·failed·stopped·후보 수·저장 수).
            texts_dir: 수집기가 남긴 본문 파일 폴더(<id>.txt).
            curated: 기본 수집처 설정(처음 수집한 기본 수집처도 게시판에 올리기 위해).
            outcome_status: 프로세스 상태(timeout 이면 결과가 없는 소스는 timeout 으로 봄).
        """
        curated_by_id = {s["id"]: s for s in curated.get("sources", [])}
        counts = {"collected": 0, "failed": 0, "retry": 0}
        calls: list[ApiCall] = []
        touched: set[str] = set()
        for sid in source_ids:
            out = dict(by_source.get(sid) or {"status": "timeout" if outcome_status == "timeout" else "failed",
                                                "error": "결과 없음"})
            row = self.pool.fetch_one("SELECT page_id, work_key, origin, attempts, status, name FROM crawl_work_pages "
                                      "WHERE source_id = %s", (sid,))
            if row is None and sid in curated_by_id:
                row = self._ensure_curated(curated_by_id[sid], now)
            if row is None:
                continue
            touched.add(row["work_key"])
            ok = out.get("status") == "ok"
            candidates = int(out.get("candidates") or 0)
            body, chars, truncated = self._read_text(texts_dir, sid, text_max_chars)
            fetcher = out.get("fetcher") or "static"
            api = {"selenium": "crawl_selenium", "pdf": "crawl_pdf", "openapi": "crawl_openapi"}.get(fetcher, "crawl_static")
            if ok and (candidates > 0 or row["origin"] == "curated"):
                self._sync_curated_url(row, curated_by_id.get(sid))
                self.pool.execute(
                    "UPDATE crawl_work_pages SET status='collected', attempts=attempts+1, last_error=NULL, "
                    "candidates=%s, saved=%s, body_text=%s, body_chars=%s, body_truncated=%s, collect_run_id=%s, "
                    "collected_at_utc=%s, updated_at_utc=%s WHERE page_id=%s",
                    (candidates, out.get("saved"), body, chars, int(truncated), run_id, to_db(now), to_db(now),
                     row["page_id"]))
                counts["collected"] += 1
                calls.append(ApiCall(api, "collect", "success", None, None, None, row["name"][:255], now))
                continue
            reason = "no_text" if ok else crawl_failure_reason(out)
            give_up = reason in {"no_text", "robots_blocked"} or (
                reason != "stopped" and row["attempts"] + 1 >= max_attempts)
            if row["status"] == "collected":  # 이미 모은 기본 수집처의 재수집 실패: 상태는 유지하고 오류만 남김
                new_status = "collected"
            else:
                new_status = "failed" if give_up else "queued"
            self.pool.execute(
                "UPDATE crawl_work_pages SET status=%s, attempts=attempts+%s, last_error=%s, collect_run_id=%s, "
                "updated_at_utc=%s WHERE page_id=%s",
                (new_status, 0 if reason == "stopped" else 1, f"{reason}: {out.get('error') or ''}"[:200], run_id,
                 to_db(now), row["page_id"]))
            counts["failed" if new_status == "failed" else "retry"] += 1
            calls.append(ApiCall(api, "collect", "failure", reason, None, None, row["name"][:255], now))
        for key in touched:
            self._refresh_work(key, now)
        self.record_calls(calls, run_id)
        return counts

    def _sync_curated_url(self, row: dict[str, Any], src: dict[str, Any] | None) -> None:
        """기본 수집처 주소를 sources.yaml 에서 고쳤으면 게시판 주소도 맞춥니다.

        E2E 2차 F-05(2026-12-22): 윤동주 시집 주소를 판본 목록 → 1948년 초판 목차로 바꿈. 페이지 행은 source_id 로
        찾고 주소는 처음 넣을 때만 적어서, 고치지 않으면 게시판 링크가 옛 주소로 남습니다.
        """
        if not src or row.get("origin") != "curated" or not src.get("url"):
            return
        try:
            current = self.pool.fetch_one("SELECT url FROM crawl_work_pages WHERE page_id = %s", (row["page_id"],))
            if current and current.get("url") != src["url"]:
                self.pool.execute("UPDATE crawl_work_pages SET url=%s, url_hash=%s WHERE page_id=%s",
                                  (src["url"], url_hash(src["url"]), row["page_id"]))
                logger.info("기본 수집처 주소 갱신 source=%s", src.get("id"))
        except Exception:  # 주소 갱신 실패가 수집 결과 반영을 막지 않게(같은 주소가 이미 있으면 UNIQUE 충돌)
            logger.warning("기본 수집처 주소 갱신 실패 source=%s", src.get("id"), exc_info=True)

    def _ensure_curated(self, src: dict[str, Any], now: datetime) -> dict[str, Any] | None:
        """기본 수집처를 처음 수집할 때 작품·페이지 행을 만듭니다(게시판에 함께 보이도록)."""
        key = work_key(str(src.get("author", "")), str(src.get("work", "")))
        lang = str(src.get("language", "ko"))
        self.pool.execute(
            "INSERT IGNORE INTO crawl_works (work_key, title, author, region, language, origin, verified_by, status, "
            "rights, first_seen_at_utc, updated_at_utc) VALUES (%s,%s,%s,%s,%s,'curated','manual','queued',%s,%s,%s)",
            (key, str(src.get("work", ""))[:200], str(src.get("author", ""))[:100], "kr" if lang == "ko" else "en",
             lang, str(src.get("rights", ""))[:255], to_db(now), to_db(now)))
        self.pool.execute(
            "INSERT IGNORE INTO crawl_work_pages (source_id, work_key, origin, api, name, url, url_hash, language, "
            "author, work, rights, mode, selector, status, queued_at_utc, updated_at_utc) "
            "VALUES (%s,%s,'curated','manual',%s,%s,%s,%s,%s,%s,%s,%s,%s,'queued',%s,%s)",
            (src["id"], key, str(src.get("name", src["id"]))[:255], src["url"], url_hash(src["url"]), lang,
             str(src.get("author", ""))[:100], str(src.get("work", ""))[:200], str(src.get("rights", ""))[:255],
             src.get("mode", "static"), src.get("selector", "p"), to_db(now), to_db(now)))
        return self.pool.fetch_one("SELECT page_id, work_key, origin, attempts, status, name FROM crawl_work_pages "
                                   "WHERE source_id = %s", (src["id"],))

    def _refresh_work(self, key: str, now: datetime) -> None:
        """페이지 상태로 작품 상태를 다시 정합니다(모두 완료 → collected, 일부 → partial, 모두 실패 → failed)."""
        rows = self.pool.fetch_all("SELECT status, last_error FROM crawl_work_pages WHERE work_key = %s", (key,))
        states = {r["status"] for r in rows}
        if not states:
            return
        reason = None
        if "queued" in states:
            status = "queued"
        elif states == {"collected"}:
            status = "collected"
        elif "collected" in states:
            status = "partial"
        else:
            status = "failed"
            errors = [str(r["last_error"] or "").split(":", 1)[0] for r in rows if r["last_error"]]
            reason = max(set(errors), key=errors.count) if errors else "error"  # 가장 많은 페이지 실패 사유
        self.pool.execute("UPDATE crawl_works SET status=%s, reason=%s, updated_at_utc=%s WHERE work_key=%s",
                          (status, reason, to_db(now), key))

    @staticmethod
    def _read_text(texts_dir: Path | None, sid: str, limit: int) -> tuple[str | None, int | None, bool]:
        """수집기가 남긴 본문(최대 limit 자)."""
        if texts_dir is None:
            return None, None, False
        path = texts_dir / f"{sid}.txt"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None, None, False
        meta = texts_dir / f"{sid}.json"
        total = len(text)
        if meta.exists():
            try:
                total = int(json.loads(meta.read_text(encoding="utf-8")).get("chars", total))
            except (ValueError, OSError):
                logger.debug("본문 메타 읽기 실패: %s", meta)
        return text[:limit], total, total > min(len(text), limit)

    # ── YAML 사본 ─────────────────────────────────────────────
    def export(self, out_dir: Path, curated: dict[str, Any]) -> dict[str, int]:
        """대기열(sources.yaml)과 완료 목록(completed_sources.yaml)을 DB 에서 다시 만듭니다."""
        out_dir.mkdir(parents=True, exist_ok=True)
        cols = "source_id, name, url, language, author, work, rights, mode, selector"
        queued = self.pool.fetch_all(f"SELECT {cols} FROM crawl_work_pages WHERE status='queued' "  # nosec B608 - 고정 컬럼 목록
                                     "AND origin='discovered' ORDER BY page_id")
        done = self.pool.fetch_all(f"SELECT {cols}, origin, api, candidates, saved, collected_at_utc "  # nosec B608
                                   "FROM crawl_work_pages WHERE status='collected' ORDER BY collected_at_utc, page_id")
        hosts = sorted({*QUEUE_HOSTS, *(host_of(r["url"]) for r in queued if host_of(r["url"]))})
        header = {"user_agent": curated.get("user_agent", "AidulQuoteCollector/1.0"),
                  "request_interval_seconds": curated.get("request_interval_seconds", 3.0),
                  "max_bytes": curated.get("max_bytes", 3_000_000), "allowed_hosts": hosts}
        queue_doc = {**header, "sources": [self._item(r) for r in queued]}
        done_doc = {"sources": [{**self._item(r), "origin": r["origin"], "api": r["api"],
                                 "candidates": r["candidates"], "saved": r["saved"],
                                 "collected_at_utc": (r["collected_at_utc"].replace(tzinfo=UTC).isoformat(timespec="seconds")
                                                      if r["collected_at_utc"] else None)}
                                for r in done]}
        write_yaml(out_dir / QUEUE_FILE, queue_doc,
                   "# 자동 발견 수집 대기열(4단계 입력) — MySQL crawl_work_pages(status=queued)에서 자동으로 만듭니다.\n"
                   "# 직접 고치지 마세요. 수집이 끝나면 completed_sources.yaml 로 옮겨지고 이 목록은 비워집니다.\n")
        write_yaml(out_dir / COMPLETED_FILE, done_doc,
                   "# 문구 후보 수집 완료 목록(3단계 중복 확인 기준) — MySQL crawl_work_pages(status=collected) 사본.\n"
                   "# origin: discovered(자동 발견) | curated(crawler/sources.yaml 기본 수집처)\n")
        return {"queued": len(queued), "completed": len(done)}

    @staticmethod
    def _item(r: dict[str, Any]) -> dict[str, Any]:
        return PageSource(id=r["source_id"], name=r["name"], url=r["url"], language=r["language"],
                          author=r["author"], work=r["work"], rights=r["rights"], mode=r["mode"],
                          selector=r["selector"]).as_yaml_item()


def write_yaml(path: Path, data: dict[str, Any], header: str) -> None:
    """임시 파일에 쓴 뒤 바꿔치기(중간에 꺼져도 반쯤 쓴 파일이 남지 않음)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(header)
            yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False, width=120)
        os.replace(tmp, path)
    except Exception:
        logger.exception("YAML 쓰기 실패: %s", path)
        raise
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
