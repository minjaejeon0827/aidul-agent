"""데이터 활용 기록(2026-12-20) — 수집한 글·공공데이터 항목이 '어디에 쓰였는지'.

「웹크롤러」 수집한 글 게시판과 「공공 데이터」 저장한 공공 데이터 게시판의 **데이터 활용** 칸이 같은 코드·같은 이름을 씁니다.

    target_kind  = crawl_page(crawl_work_pages.page_id) | openapi_item(openapi_items.item_id)
    usage_type   = 아래 USAGE_TYPES 의 코드(화면 이름은 USAGE_TYPES 값)

기록 원칙
    - 대상·용도마다 1행(UNIQUE) — 같은 용도로 또 쓰이면 use_count·last_used_at 만 늘립니다(표가 커지지 않음).
    - 요청 응답을 늦추지 않게 '나중에·최선을 다해' 기록합니다(실패해도 추천·'참고'는 그대로).
    - 학생 글·계정은 남기지 않습니다(어느 글·항목이 어떤 기능에 쓰였는지만).

예전 공공데이터 항목은 처음 부른 곳(first_caller)으로 용도를 짐작합니다(``legacy_usage``) — 기록이 쌓이면 실제 기록이 앞섭니다.

이 모듈은 웹 서버 이미지와 수집기 이미지(Dockerfile.crawler 의 ``COPY backend/app/db``) 모두에 들어갑니다.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any, Literal

logger = logging.getLogger(__name__)

TargetKind = Literal["crawl_page", "openapi_item"]
TARGET_KINDS: tuple[str, ...] = ("crawl_page", "openapi_item")

# 코드 → 화면 이름(두 게시판 공통). 순서 = 화면 표시 순서
USAGE_TYPES: dict[str, str] = {
    "quote_answer": "오늘의 문장 - AI 답변",
    "quote_pool": "오늘의 문장 - 추천 후보",
    "quote_reference": "오늘의 문장 - '참고'",
    "drawing_answer": "무슨 그림일까? - AI 답변",  # 예약(지금은 기록하지 않음 — docs/DESIGN.md D32)
    "drawing_reference": "무슨 그림일까? - '참고'",
    "crawler_discovery": "웹크롤러 - 출처 찾기",
    "integration": "연동 상태 - 점검",
    "proxy": "Open API 조회",
    "agent": "MCP·AI 에이전트",
    "warmup": "'참고' 예열",
}
ORDER = {code: i for i, code in enumerate(USAGE_TYPES)}

# 예전 항목: openapi_items.first_caller(처음 부른 곳) → 용도. reference 는 데이터셋으로 화면을 가립니다.
CALLER_USAGE: dict[str, str] = {
    "crawler": "crawler_discovery", "integration": "integration", "proxy": "proxy", "agent": "agent",
    "warmup": "warmup",
}
DRAWING_DATASETS = frozenset({"careernet:junior_jobs"})  # '무슨 그림일까?' '참고'만 쓰는 데이터셋


def legacy_usage(first_caller: str | None, dataset: str | None) -> str | None:
    """기록이 없는 예전 공공데이터 항목의 용도를 처음 부른 곳으로 짐작합니다."""
    caller = str(first_caller or "")
    if caller == "reference":
        return "drawing_reference" if str(dataset or "") in DRAWING_DATASETS else "quote_reference"
    return CALLER_USAGE.get(caller)


SERVICE_USAGE = frozenset({"quote_answer", "quote_pool", "quote_reference", "drawing_answer", "drawing_reference"})


def item_codes(recorded: Iterable[str], first_caller: str | None, dataset: str | None) -> list[str]:
    """공공데이터 항목의 '데이터 활용' 칸 값: 기록 + 처음 부른 곳 짐작.

    서비스 화면에 실제로 쓰인 기록(오늘의 문장·무슨 그림일까?)이 있으면 그것만 보여 줍니다
    — 예: 처음엔 웹크롤러가 받은 국회 연설 항목이 '오늘의 문장' 답으로 쓰였으면 '웹크롤러' 대신 '오늘의 문장 - AI 답변'.
    """
    codes = set(recorded)
    legacy = legacy_usage(first_caller, dataset)
    if legacy:
        codes.add(legacy)
    if codes & SERVICE_USAGE:
        codes &= SERVICE_USAGE
    return sort_codes(codes)


def legacy_condition(usage_type: str) -> tuple[str, list[str]] | None:
    """기록이 없던 예전 항목을 usage_type 으로 거를 SQL 조건(openapi_items 컬럼 기준, %s 바인딩)."""
    drawing = sorted(DRAWING_DATASETS)
    marks = ",".join(["%s"] * len(drawing))
    if usage_type == "quote_reference":
        return f"(first_caller = 'reference' AND dataset NOT IN ({marks}))", drawing
    if usage_type == "drawing_reference":
        return f"(first_caller = 'reference' AND dataset IN ({marks}))", drawing
    callers = [c for c, code in CALLER_USAGE.items() if code == usage_type]
    if callers:
        return f"first_caller IN ({','.join(['%s'] * len(callers))})", callers
    return None


def sort_codes(codes: Iterable[str]) -> list[str]:
    """중복을 빼고 화면 순서로 정렬(모르는 코드는 뒤로)."""
    return sorted({c for c in codes if c}, key=lambda c: (ORDER.get(c, 99), c))


def usage_labels(codes: Iterable[str]) -> list[str]:
    """코드 목록 → 화면 이름 목록."""
    return [USAGE_TYPES.get(c, c) for c in sort_codes(codes)]


def _now() -> datetime:
    """UTC naive(DATETIME(3) 컬럼용)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DataUsageRepository:
    """data_usage 표 접근(파라미터 바인딩만). 표가 아직 없으면(새 schema.sql 적용 전) 조용히 빈 결과."""

    def __init__(self, pool: Any) -> None:
        """MySQLPool(또는 같은 메서드를 가진 테스트용 풀)."""
        self.pool = pool

    def record(self, kind: str, target_ids: Iterable[int], usage_type: str, at: datetime | None = None) -> int:
        """대상들을 usage_type 으로 한 번 썼다고 기록합니다(없으면 넣고, 있으면 횟수+1).

        Returns:
            기록한 대상 수(실패하면 0 — 호출한 기능은 그대로 진행).
        """
        ids = sorted({int(i) for i in target_ids if i is not None and int(i) > 0})
        written = 0
        try:
            if kind not in TARGET_KINDS or usage_type not in USAGE_TYPES or not ids:
                return 0
            moment = at or _now()
            self.pool.execute_many(
                "INSERT INTO data_usage (target_kind, target_id, usage_type, use_count, first_used_at_utc, "
                "last_used_at_utc) VALUES (%s,%s,%s,1,%s,%s) ON DUPLICATE KEY UPDATE use_count = use_count + 1, "
                "last_used_at_utc = VALUES(last_used_at_utc)",
                [(kind, i, usage_type, moment, moment) for i in ids])
            written = len(ids)
            return written
        except Exception:  # 활용 기록 실패가 추천·'참고'를 막지 않게
            logger.warning("데이터 활용 기록 실패 kind=%s usage=%s n=%s", kind, usage_type, len(ids), exc_info=True)
            return 0
        finally:
            logger.debug("데이터 활용 기록 kind=%s usage=%s %s건", kind, usage_type, written)

    def items_by_url(self, url: str | None) -> list[int]:
        """원문 주소가 같은 공공데이터 항목 id(수집한 연설 글 ↔ 국회·외교부 Open API 항목)."""
        try:
            if not url:
                return []
            digest = hashlib.sha1(str(url).encode("utf-8"), usedforsecurity=False).hexdigest()
            rows = self.pool.fetch_all("SELECT item_id FROM openapi_items WHERE url_hash=%s LIMIT 5", (digest,))
            return [int(r["item_id"]) for r in rows]
        except Exception:
            logger.warning("같은 주소의 공공데이터 항목 조회 실패", exc_info=True)
            return []

    def record_page_and_items(self, page_id: int | None, url: str | None, usage_type: str,
                              at: datetime | None = None) -> int:
        """수집한 글 + 같은 원문 주소의 공공데이터 항목에 함께 기록(두 게시판의 '데이터 활용'이 같은 사실을 보여 줌)."""
        written = self.record("crawl_page", [page_id] if page_id else [], usage_type, at)
        return written + self.record("openapi_item", self.items_by_url(url), usage_type, at)

    def for_targets(self, kind: str, target_ids: Iterable[int]) -> dict[int, list[str]]:
        """대상별 용도 코드(화면 순서) — 게시판 한 쪽(최대 100행)을 한 번에 조회."""
        ids = sorted({int(i) for i in target_ids if i is not None})
        out: dict[int, list[str]] = {}
        try:
            if kind not in TARGET_KINDS or not ids:
                return out
            placeholders = ",".join(["%s"] * len(ids))
            rows = self.pool.fetch_all(
                f"SELECT target_id, usage_type FROM data_usage WHERE target_kind=%s AND target_id IN ({placeholders})",  # nosec B608 - 자리표시자만 조립
                [kind, *ids])
            raw: dict[int, list[str]] = {}
            for r in rows:
                raw.setdefault(int(r["target_id"]), []).append(str(r["usage_type"]))
            out = {k: sort_codes(v) for k, v in raw.items()}
            return out
        except Exception:  # 표가 없으면 빈 칸(게시판은 그대로 보임)
            logger.warning("데이터 활용 조회 실패 kind=%s", kind, exc_info=True)
            return out

    def targets_with(self, kind: str, usage_type: str) -> list[int]:
        """usage_type 으로 쓰인 대상 id 목록(게시판 '데이터 활용' 필터용, 최대 5,000)."""
        try:
            rows = self.pool.fetch_all("SELECT target_id FROM data_usage WHERE target_kind=%s AND usage_type=%s "
                                       "ORDER BY last_used_at_utc DESC LIMIT 5000", (kind, usage_type))
            return [int(r["target_id"]) for r in rows]
        except Exception:
            logger.warning("데이터 활용 필터 조회 실패 kind=%s usage=%s", kind, usage_type, exc_info=True)
            return []

    def counts(self, kind: str) -> dict[str, int]:
        """용도별 대상 수(대시보드 카드용)."""
        try:
            rows = self.pool.fetch_all("SELECT usage_type, COUNT(*) AS n FROM data_usage WHERE target_kind=%s "
                                       "GROUP BY usage_type", (kind,))
            return {str(r["usage_type"]): int(r["n"] or 0) for r in rows}
        except Exception:
            logger.warning("데이터 활용 건수 조회 실패 kind=%s", kind, exc_info=True)
            return {}
