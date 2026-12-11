"""공공 데이터 예열 명령 — '참고'에 쓰는 목록을 미리 받아 DB 에 저장합니다(선택, 밤마다 따로 돌릴 필요 없음).

    python -m app.public_data.warmup            # 기본 목록(주니어 직업 1~5쪽·진로심리검사·생활법령 '학교폭력')
    python -m app.public_data.warmup --pages 10 # 주니어 직업 쪽 수

평소에는 화면이 처음 필요할 때 한 번 불러 DB 에 저장하고(질의 캐시 TTL), 다음 사용자부터는 저장된 결과를 씁니다
(지연 동기화). 이 명령은 배포 직후나 첫 사용자 대기를 없애고 싶을 때만 씁니다. 중복 항목은 저장하지 않습니다.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from datetime import timedelta

from app.core.config import get_settings
from app.core.errors import ServiceError
from app.public_data.references import BULLYING_QUERY

logger = logging.getLogger("app.public_data.warmup")

WEEK = timedelta(days=7)


def plan(pages: int) -> list[tuple[str, dict[str, str]]]:
    """예열할 (소스, 요청변수) 목록."""
    jobs: list[tuple[str, dict[str, str]]] = [("careernet", {"kind": "junior_jobs", "pageIndex": str(p)})
                                              for p in range(2, pages + 1)]
    jobs.insert(0, ("careernet", {"kind": "junior_jobs"}))  # 화면 '참고'와 같은 질의(1쪽)
    jobs.append(("careernet", {"kind": "psych_tests"}))
    jobs.append(("easylaw_search", {"txtQuery": BULLYING_QUERY, "kind": "keyword", "pageNo": "1", "numOfRows": "5"}))
    return jobs


async def run(pages: int = 5) -> dict[str, int]:
    """예열 실행. 키가 없는 소스는 건너뜁니다."""
    from app.db.mysql import MySQLPool
    from app.openapi_clients.registry import OpenApiRegistry
    from app.public_data.gateway import build_gateway

    settings = get_settings()
    pool = MySQLPool.instance(settings)
    pool.apply_schema()
    gateway = build_gateway(settings, OpenApiRegistry(settings), pool)
    summary = {"calls": 0, "new": 0, "changed": 0, "duplicate": 0, "failed": 0, "skipped": 0}
    for source, params in plan(max(1, min(pages, 50))):
        if not gateway.has_key(source):
            summary["skipped"] += 1
            continue
        try:
            result = await gateway.fetch(source, params, caller="warmup", query_ttl=WEEK, use_cache=False)
            summary["calls"] += 1
            summary["new"] += result.new_items
            summary["changed"] += result.changed_items
            summary["duplicate"] += result.duplicate_items
        except ServiceError as exc:
            summary["failed"] += 1
            logger.warning("예열 실패 source=%s code=%s", source, exc.code)
        finally:
            await asyncio.sleep(0.3)  # 기관 서버 배려
    logger.info("공공 데이터 예열 결과 %s", summary)
    return summary


def main() -> None:
    """명령줄 진입점."""
    parser = argparse.ArgumentParser(description="공공 데이터 예열(‘참고’ 목록을 미리 저장)")
    parser.add_argument("--pages", type=int, default=5, help="주니어 직업 쪽 수(1~50)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    print(asyncio.run(run(args.pages)))


if __name__ == "__main__":
    main()
