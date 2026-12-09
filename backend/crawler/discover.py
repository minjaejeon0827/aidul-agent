"""자동 발견(1~3단계) — 새 작품을 찾아 수집 대기열(data/crawler/sources.yaml)에 올립니다.

자동 수집 스케줄러(app/services/crawl_scheduler.py)가 '수집할 대기열이 비었고, 마지막 작품 찾기에서 20시간이 지났을 때'
이 모듈을 별도 프로세스로 실행합니다. 사람이 질문을 입력하지 않습니다.

    1단계 작품 제안   OpenAI Structured Outputs(키가 있을 때) → 모자라면 기본 목록(seed_works.yaml)으로 채움
    2단계 실제 확인   Wikidata·Gutendex 로 작가 사망 연도(국내 저작권 만료) 확인 → MediaWiki Action API 로 위키문헌 문서·하위 문서
                     (XML 로 오면 JSON 으로 변환) — LLM 이 말한 사망 연도는 믿지 않고 확인한 값만 씀
    3단계 중복 확인   완료(completed_sources.yaml = DB status collected)·대기·최근 제외 작품과 같은 URL 은 뺌
                     → 새 페이지만 crawl_work_pages(status queued)에 넣고 sources.yaml 을 다시 만듦

    4단계(수집)·5단계(DB 저장 → 완료 목록 → 대기열 비우기)는 스케줄러가 ``crawler.run_crawl --config data/crawler/sources.yaml`` 로 합니다.

사용(backend 폴더에서):
    python -m crawler.discover --mysql                                  # 실제 API(인터넷 필요)
    python -m crawler.discover --mysql --fixtures tests/fixtures/crawler # 오프라인 재현(가짜 API)
"""

from __future__ import annotations

import argparse
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from crawler.discovery.fixtures import FixtureTransport, load_catalog
from crawler.discovery.http import ApiCall, PoliteApiClient
from crawler.discovery.models import SuggestedWork, WorkOutcome, url_hash, work_key
from crawler.discovery.registry import DiscoveryRepository, KnownCatalog, load_curated
from crawler.discovery.resolvers import create_resolvers
from crawler.discovery.suggesters import (
    SuggestionError,
    WorkSuggester,
    create_suggesters,
)
from crawler.signals import STOP_EXIT_CODE, CrawlStopped, install_stop_handlers
from crawler.status import now_iso, record, short_error, write_result

logger = logging.getLogger("crawler.discover")
ROOT = Path(__file__).resolve().parents[1]
CURATED_PATH = ROOT / "crawler" / "sources.yaml"
REGIONS = ("kr", "en")


def gather_suggestions(chain: list[WorkSuggester], per_region: int, known: KnownCatalog
                       ) -> tuple[list[SuggestedWork], dict[str, str], list[str]]:
    """전략을 앞에서부터 시도해 지역별 per_region 편을 채웁니다(LLM 이 모자라게 주면 기본 목록으로 채움).

    Returns:
        (고른 작품, 작품 키별 제안 전략, 실제로 쓴 전략 이름)
    """
    picked: list[SuggestedWork] = []
    origin: dict[str, str] = {}
    used: list[str] = []
    keys = set(known.keys)
    for strategy in chain:
        need = {r: per_region - sum(1 for w in picked if w.region == r) for r in REGIONS}
        if all(n <= 0 for n in need.values()):
            break
        try:
            works = strategy.suggest(per_region, known.titles + [f"{w.author} — {w.title}" for w in picked], keys)
        except SuggestionError as exc:
            logger.warning("작품 제안 실패(%s) — 다음 전략으로: %s", strategy.name, exc)
            continue
        added = 0
        for w in works:
            key = work_key(w.author, w.title)
            if key in keys or need[w.region] <= 0:
                continue
            keys.add(key)
            need[w.region] -= 1
            origin[key] = strategy.name
            picked.append(w)
            added += 1
        if added:
            used.append(strategy.name)
    return picked, origin, used


def resolve_all(works: list[SuggestedWork], origin: dict[str, str], resolvers: dict[str, Any],
                known: KnownCatalog) -> list[WorkOutcome]:
    """2단계: 작품마다 저작권·위키문헌 문서를 확인합니다(한 작품 오류가 나머지를 막지 않음)."""
    outcomes: list[WorkOutcome] = []
    for w in works:
        key = work_key(w.author, w.title)
        try:
            outcome = resolvers[w.region].resolve(w)
        except CrawlStopped:
            raise
        except Exception as exc:
            logger.exception("작품 확인 실패: %s — %s", w.author, w.title)
            outcome = WorkOutcome(w, key, "rejected", "error", evidence={"error": short_error(exc)})
        outcome.origin = origin.get(key)
        if outcome.pages:  # 3단계: 이미 등록된 URL(기본 수집처·다른 작품의 같은 문서)은 뺌
            fresh = [p for p in outcome.pages if url_hash(p.url) not in known.urls]
            known.urls.update(url_hash(p.url) for p in fresh)
            if not fresh:
                outcome.status, outcome.reason = "duplicate", "duplicate"
            outcome.pages = fresh
        outcomes.append(outcome)
    return outcomes


def summarize_outcomes(outcomes: list[WorkOutcome]) -> dict[str, Any]:
    """결과 요약(스케줄러 메시지·대시보드용)."""
    rejected = Counter(o.reason or "error" for o in outcomes if o.status == "rejected")
    return {
        "suggested": len(outcomes),
        "by_region": {r: sum(1 for o in outcomes if o.work.region == r) for r in REGIONS},
        "queued_works": sum(1 for o in outcomes if o.status == "queued"),
        "queued_pages": sum(len(o.pages) for o in outcomes if o.status == "queued"),
        "rejected": dict(rejected),
        "duplicates": sum(1 for o in outcomes if o.status == "duplicate"),
        "works": [{"region": o.work.region, "author": o.work.author, "title": o.work.title, "status": o.status,
                   "reason": o.reason, "death_year": o.death_year, "origin": o.origin, "pages": len(o.pages)}
                  for o in outcomes],
    }


def call_stats(calls: list[ApiCall]) -> dict[str, dict[str, int]]:
    """API 별 성공·실패·건너뜀 수."""
    out: dict[str, dict[str, int]] = {}
    for c in calls:
        row = out.setdefault(c.api, {"success": 0, "failure": 0, "skipped": 0})
        row[c.status] = row.get(c.status, 0) + 1
    return out


def local_today(settings: Any, now: datetime) -> Any:
    """저작권 판정 기준일(수집 시간대 기준 날짜 — 한국은 1월 1일 0시에 해가 바뀜)."""
    from app.services.crawl_scheduler import resolve_timezone

    return now.astimezone(resolve_timezone(settings.crawl_timezone)).date()


def run_discovery(settings: Any, pool: Any, *, fixtures: Path | None = None, run_id: int | None = None,
                  per_region: int | None = None, now: datetime | None = None, result: dict[str, Any] | None = None,
                  transport: Any = None, openai_http_client: Any = None) -> dict[str, Any]:
    """1~3단계를 실행하고 요약을 돌려줍니다.

    Args:
        fixtures: 오프라인 재현 폴더(가짜 API·LLM 대신 기본 목록).
        run_id: 스케줄러 실행 번호(crawl_api_calls.run_id 로 남김).
        result: 진행 중 요약을 채울 dict(멈춤 신호로 중간에 끝나도 지금까지의 결과를 남기기 위해).
    """
    now = now or datetime.now(timezone.utc)
    out = result if result is not None else {}
    repo = DiscoveryRepository(pool)
    curated = load_curated(CURATED_PATH)
    per_region = max(1, per_region or settings.crawl_discovery_works_per_region)
    out.update(per_region=per_region, suggesters=[], api_calls={})
    backlog = repo.review_backlog()
    out["review_backlog"] = backlog
    if backlog >= settings.crawl_discovery_review_backlog:
        out["skipped"] = (f"검토 대기 후보가 {backlog}건이라(기준 {settings.crawl_discovery_review_backlog}건) "
                          "새 작품 찾기를 쉬어요.")
        out["export"] = repo.export(settings.crawl_discovery_dir, curated)
        return out
    known = repo.known(now, curated)
    out["known_works"] = len(known.keys)
    if fixtures is not None and transport is None:
        transport = FixtureTransport(load_catalog(fixtures))
    client = PoliteApiClient(str(curated.get("user_agent") or "AidulQuoteCollector/1.0"),
                             interval_s=0.0 if fixtures else settings.crawl_discovery_api_interval_s,
                             transport=transport)
    outcomes: list[WorkOutcome] = []
    try:
        if fixtures is not None:  # 오프라인 재현: 인터넷(LLM)을 부르지 않고 기본 목록만
            client.record(ApiCall("openai", "suggest", "skipped", "llm_unavailable", target="오프라인 재현(--fixtures)"))
            from crawler.discovery.suggesters import SeedWorkSuggester

            chain: list[WorkSuggester] = [SeedWorkSuggester()]
        else:
            chain = create_suggesters(settings, client, openai_http_client)
        works, origin, used = gather_suggestions(chain, per_region, known)
        out["suggesters"] = used
        resolvers = create_resolvers(client, settings.crawl_discovery_pages_per_work, local_today(settings, now))
        outcomes = resolve_all(works, origin, resolvers, known)
        out.update(summarize_outcomes(outcomes))
        return out
    finally:
        # 멈춤 신호·오류로 중간에 끝나도 확인한 작품과 API 호출 기록은 남깁니다(다음 실행이 같은 작업을 반복하지 않게).
        try:
            if outcomes:
                out["saved"] = repo.save_outcomes(outcomes, "seed", run_id, now,
                                                  settings.crawl_discovery_reject_recheck_days)
            repo.record_calls(client.calls, run_id)
            repo.prune_calls(now - timedelta(days=max(settings.crawl_api_call_retention_days, 30)))
            out["export"] = repo.export(settings.crawl_discovery_dir, curated)
        finally:
            out["api_calls"] = call_stats(client.calls)
            client.close()


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description="자동 발견: 새 작품 찾기 → 수집 대기열(sources.yaml)")
    parser.add_argument("--mysql", action="store_true", help="MySQL 에 기록(필수 — 대기열·완료 목록의 원본)")
    parser.add_argument("--fixtures", type=Path, default=None, help="오프라인 재현 폴더(가짜 API)")
    parser.add_argument("--per-region", type=int, default=None, help="지역별 작품 수(기본 CRAWL_DISCOVERY_WORKS_PER_REGION)")
    parser.add_argument("--run-id", type=int, default=None, help="스케줄러 실행 번호(기록용)")
    parser.add_argument("--trigger", choices=["cli", "schedule", "startup", "manual"], default="cli")
    parser.add_argument("--result-file", type=Path, default=None, help="결과 JSON 경로(스케줄러가 읽음)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_stop_handlers()
    run: dict[str, Any] = {"started_at": now_iso(), "ok": False, "trigger": args.trigger,
                           "mode": "fixtures" if args.fixtures else "live", "error": None}
    try:
        if not args.mysql:
            run["error"] = "--mysql 이 필요해요(대기열·완료 목록의 원본이 MySQL 입니다)."
            return 2
        from app.core.config import get_settings
        from app.db.mysql import MySQLPool

        settings = get_settings()
        pool = MySQLPool.instance(settings)
        run_discovery(settings, pool, fixtures=args.fixtures, run_id=args.run_id, per_region=args.per_region,
                      result=run)
        run["ok"] = True
        logger.info("자동 발견 끝: 제안 %s편 · 대기열 %s편(%s쪽) · 제외 %s · 중복 %s", run.get("suggested", 0),
                    run.get("queued_works", 0), run.get("queued_pages", 0), run.get("rejected", {}),
                    run.get("duplicates", 0))
        return 0
    except CrawlStopped:
        run["error"] = "멈춤 신호로 중간에 끝냈어요(확인한 작품까지는 저장)."
        logger.warning("자동 발견 중단(멈춤 신호)")
        return STOP_EXIT_CODE
    except Exception as exc:
        run["error"] = short_error(exc)
        logger.exception("자동 발견 실패")
        return 1
    finally:
        final = {**run, "finished_at": now_iso()}
        record("discover", final)
        if args.result_file:
            write_result(args.result_file, final)


if __name__ == "__main__":
    raise SystemExit(main())
