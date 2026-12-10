"""수집 허용 확인(가장 먼저 지켜야 할 단계) — 사람이 승인한 도메인만 자동 수집합니다.

    domains.yaml(사람이 정한 승인·차단 목록) ─┐
                                              ├─► DomainPolicy.status(url) → approved | pending | blocked
    MySQL crawl_domains(승인 대기·사람 결정) ──┘

- approved: 자동 수집 가능(그래도 수집기는 매번 robots.txt 를 다시 확인).
- pending : 목록에 없는 새 도메인. LLM 웹 검색이 낸 출처는 여기서 멈추고(작품 상태 held), 담당자가 승인하면 다음 실행에 수집.
- blocked : 개인 상담글·커뮤니티·SNS·명언 모음, 또는 담당자가 막은 도메인. 수집하지 않음.

LLM 은 '수집 허용'을 판단하지 않습니다 — robots.txt·이용약관은 오늘 그 사이트에 적힌 사실이라 학습한 기억으로 알 수 없습니다.

CLI(backend 폴더):
    python -m crawler.domains list [--status pending]
    python -m crawler.domains approve www.example.org --types interview --note "이용약관 확인"
    python -m crawler.domains block www.example.org --note "자동 수집 금지 약관"
"""

from __future__ import annotations

import argparse
import fnmatch
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from crawler.discovery.models import host_of

logger = logging.getLogger("crawler.discovery")
DOMAINS_PATH = Path(__file__).with_name("domains.yaml")
STATUSES = ("approved", "pending", "blocked")


@dataclass
class DomainVerdict:
    """도메인 판정."""

    status: str  # approved | pending | blocked
    reason: str | None  # domain_pending | domain_blocked | pii_detected | None
    basis: str = ""
    types: list[str] = field(default_factory=list)


def load_domain_file(path: Path = DOMAINS_PATH) -> dict[str, Any]:
    """domains.yaml 을 읽습니다(없으면 빈 목록)."""
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        return {}


class DomainPolicy:
    """승인·차단 목록 + DB 의 사람 결정을 합쳐 URL 하나를 판정합니다."""

    def __init__(self, data: dict[str, Any] | None = None, db_status: dict[str, dict[str, Any]] | None = None) -> None:
        """data: domains.yaml 내용, db_status: crawl_domains(도메인 → {status, basis, source_types})."""
        data = data if data is not None else load_domain_file()
        self.approved: dict[str, dict[str, Any]] = {}
        for entry in data.get("approved") or []:
            item = entry if isinstance(entry, dict) else {"domain": entry}
            self.approved[str(item["domain"]).lower()] = {"basis": item.get("basis", ""), "types": item.get("types") or []}
        self.blocked = [str(b).lower() for b in data.get("blocked") or []]
        self.counseling = [str(c).lower() for c in data.get("counseling_paths") or []]
        self.db = {k.lower(): v for k, v in (db_status or {}).items()}

    def _blocked_pattern(self, host: str) -> bool:
        for pattern in self.blocked:
            if fnmatch.fnmatch(host, pattern) or (pattern.startswith("*.") and host == pattern[2:]):
                return True
        return False

    def status(self, url: str) -> DomainVerdict:
        """URL 의 수집 허용 판정."""
        host = host_of(url)
        if not host or not url.startswith("https://"):
            return DomainVerdict("blocked", "robots_blocked", "https 주소가 아님")
        if self._blocked_pattern(host):
            return DomainVerdict("blocked", "domain_blocked", "차단 목록(커뮤니티·SNS·명언 모음)")
        path = url.split(host, 1)[-1].lower()
        if any(word in path for word in self.counseling):
            return DomainVerdict("blocked", "pii_detected", "상담·질문 게시판 주소")
        row = self.db.get(host)
        if row and row.get("status") == "blocked":
            return DomainVerdict("blocked", "domain_blocked", str(row.get("basis") or "담당자가 차단"))
        if host in self.approved:
            entry = self.approved[host]
            return DomainVerdict("approved", None, entry["basis"], list(entry["types"]))
        if row and row.get("status") == "approved":
            types = [t for t in str(row.get("source_types") or "").split(",") if t]
            return DomainVerdict("approved", None, str(row.get("basis") or "담당자 승인"), types)
        return DomainVerdict("pending", "domain_pending", "승인 목록에 없는 새 도메인")

    def allowed_domains(self) -> list[str]:
        """웹 검색 allowed_domains(승인 도메인, 최대 100개)."""
        hosts = set(self.approved) | {h for h, r in self.db.items() if r.get("status") == "approved"}
        return sorted(hosts)[:100]

    def blocked_domains(self) -> list[str]:
        """웹 검색 blocked_domains(차단 목록, 최대 100개 — 'https://' 와 '*.' 없이, 하위 도메인 포함)."""
        hosts = {b.removeprefix("*.") for b in self.blocked}
        hosts |= {h for h, r in self.db.items() if r.get("status") == "blocked"}
        return sorted(hosts)[:100]


class DomainRepository:
    """crawl_domains 표(PyMySQL %s 바인딩)."""

    def __init__(self, pool: Any) -> None:
        """MySQLPool."""
        self.pool = pool

    def status_map(self) -> dict[str, dict[str, Any]]:
        """도메인 → 상태 행."""
        return {r["domain"]: r for r in self.pool.fetch_all(
            "SELECT domain, status, source_types, basis FROM crawl_domains")}

    def seed(self, data: dict[str, Any], now: datetime) -> int:
        """domains.yaml 승인 목록을 DB 에 넣습니다(이미 있는 도메인의 사람 결정은 바꾸지 않음)."""
        rows = []
        for entry in data.get("approved") or []:
            item = entry if isinstance(entry, dict) else {"domain": entry}
            rows.append((str(item["domain"]).lower(), ",".join(item.get("types") or []),
                         str(item.get("basis", ""))[:255], _db(now), _db(now)))
        if not rows:
            return 0
        return self.pool.execute_many(
            "INSERT IGNORE INTO crawl_domains (domain, status, source_types, basis, added_by, first_seen_at_utc, "
            "updated_at_utc) VALUES (%s,'approved',%s,%s,'seed',%s,%s)", rows)

    def note_pending(self, host: str, sample_url: str, source_type: str, added_by: str, now: datetime) -> None:
        """새 도메인을 승인 대기로 쌓습니다(이미 있으면 본 횟수만 올림)."""
        self.pool.execute(
            "INSERT INTO crawl_domains (domain, status, source_types, basis, added_by, sample_url, seen_count, "
            "first_seen_at_utc, updated_at_utc) VALUES (%s,'pending',%s,NULL,%s,%s,1,%s,%s) "
            "ON DUPLICATE KEY UPDATE seen_count = seen_count + 1, updated_at_utc = VALUES(updated_at_utc), "
            "sample_url = COALESCE(sample_url, VALUES(sample_url))",
            (host[:120], source_type[:120], added_by[:16], sample_url[:500], _db(now), _db(now)))

    def decide(self, host: str, status: str, note: str, types: str, who: str, now: datetime) -> int:
        """사람의 승인·차단 결정."""
        if status not in STATUSES:
            raise ValueError(status)
        return self.pool.execute(
            "INSERT INTO crawl_domains (domain, status, source_types, basis, added_by, first_seen_at_utc, "
            "updated_at_utc, reviewed_by, reviewed_at_utc) VALUES (%s,%s,%s,%s,'human',%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE status=VALUES(status), basis=VALUES(basis), "
            "source_types=COALESCE(NULLIF(VALUES(source_types),''), source_types), updated_at_utc=VALUES(updated_at_utc), "
            "reviewed_by=VALUES(reviewed_by), reviewed_at_utc=VALUES(reviewed_at_utc)",
            (host.lower()[:120], status, types[:120], note[:255], _db(now), _db(now), who[:60], _db(now)))

    def listing(self, status: str | None = None) -> list[dict[str, Any]]:
        """목록(CLI·대시보드)."""
        sql = ("SELECT domain, status, source_types, basis, added_by, sample_url, seen_count, first_seen_at_utc, "
               "reviewed_by, reviewed_at_utc FROM crawl_domains")
        if status:
            return self.pool.fetch_all(sql + " WHERE status=%s ORDER BY seen_count DESC, domain", (status,))
        return self.pool.fetch_all(sql + " ORDER BY status, domain")

    def counts(self) -> dict[str, int]:
        """상태별 도메인 수."""
        return {r["status"]: int(r["n"]) for r in self.pool.fetch_all(
            "SELECT status, COUNT(*) AS n FROM crawl_domains GROUP BY status")}


def _db(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def main(argv: list[str] | None = None) -> int:
    """도메인 승인 CLI."""
    parser = argparse.ArgumentParser(description="웹크롤러 자동 수집 도메인 승인·차단")
    sub = parser.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="도메인 목록")
    ls.add_argument("--status", choices=STATUSES, default=None)
    for name in ("approve", "block"):
        cmd = sub.add_parser(name, help="승인" if name == "approve" else "차단")
        cmd.add_argument("domain")
        cmd.add_argument("--note", required=True, help="근거(확인한 약관 조항·라이선스 표시·확인 날짜·담당자)")
        cmd.add_argument("--types", default="", help="받을 출처 유형(쉼표): speech,interview,publisher_intro,…")
        cmd.add_argument("--by", default="", help="결정한 사람")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from app.core.config import get_settings
    from app.db.mysql import MySQLPool

    pool = MySQLPool.instance(get_settings())
    pool.apply_schema()
    repo = DomainRepository(pool)
    now = datetime.now(UTC)
    repo.seed(load_domain_file(), now)
    if args.cmd == "list":
        rows = repo.listing(args.status)
        for r in rows:
            print(f"{r['status']:<9} {r['domain']:<36} 본 횟수 {r['seen_count'] or 0:<3} 유형 {r['source_types'] or '-':<24} "
                  f"{(r['basis'] or r['sample_url'] or '')[:70]}")
        print(f"합계 {len(rows)}곳 · {repo.counts()}")
        return 0
    host = args.domain.lower().removeprefix("https://").removeprefix("http://").split("/")[0]
    status = "approved" if args.cmd == "approve" else "blocked"
    repo.decide(host, status, args.note, args.types, args.by or "cli", now)
    print(f"{host} → {status}. 다음 자동 발견 실행부터 반영돼요(승인 대기 중이던 출처는 그때 대기열로 옮겨요).")
    return 0
