"""자동 발견(1~3단계) — 새 작품·출처를 찾아 수집 대기열(data/crawler/sources.yaml)에 올립니다.

2026-12-10 개선: 문학 작품만 찾던 흐름에 '출처형'(출판사·작가 공식 소개, 공식 인터뷰·연설·기관 기록)을 더했습니다.
    - literature: 기존 문학 작품 흐름(퍼블릭 도메인) — 그대로 하나의 유형
    - official  : 공식 연설 Open API(16 외교부 연설문, 15·17·18 국회 연설 포함 회의록) — LLM 없이 원출처·권리 근거가 분명
    - web       : OpenAI 웹 검색(검색 호출) → Structured Outputs(JSON 정리 호출) → 유형별 확인기(수집 허용·라이선스·ISBN·P856·Wikiquote)
    새 도메인은 '승인 대기'(held)로 두고, 사람이 승인하면 다음 실행에 대기열로 옮깁니다(python -m crawler.domains approve …).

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
    python -m crawler.discover --mysql --ignore-backlog --lanes official,web   # 검토 대기 기준 무시·방식 골라 시험
"""

from __future__ import annotations

import argparse
import logging
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.db.quote_pool import gap_focus
from crawler.discovery.domains import DomainPolicy, DomainRepository, load_domain_file
from crawler.discovery.fixtures import FixtureTransport, load_catalog
from crawler.discovery.http import ApiCall, ApiPolicy, PoliteApiClient
from crawler.discovery.models import SuggestedWork, WorkOutcome, url_hash, work_key
from crawler.discovery.official import (
    ExpiredWorksClient,
    OfficialItem,
    OfficialSpeechFinder,
    OpenApiBridge,
)
from crawler.discovery.registry import (
    DiscoveryRepository,
    KnownCatalog,
    load_curated,
    retry_work,
)
from crawler.discovery.resolvers import WikidataClient, create_resolvers
from crawler.discovery.sources import (
    SeedSourceSuggester,
    SourceLead,
    SourceSuggestionError,
    create_source_suggesters,
)
from crawler.discovery.suggesters import (
    SeedWorkSuggester,
    SuggestionError,
    WorkSuggester,
    create_suggesters,
)
from crawler.discovery.verifiers import SourceVerifier, WikiquoteClient
from crawler.signals import STOP_EXIT_CODE, CrawlStopped, install_stop_handlers
from crawler.status import now_iso, record, short_error, write_result

logger = logging.getLogger("crawler.discover")
ROOT = Path(__file__).resolve().parents[1]
CURATED_PATH = ROOT / "crawler" / "sources.yaml"
REGIONS = ("kr", "en")
LANES = ("literature", "official", "web")  # 문학 작품 · 공식 연설 Open API · OpenAI 웹 검색 출처
FIXTURE_KEY = "fixture-key"  # 오프라인 재현에서 공공 Open API 를 가짜 응답으로 부를 때만 쓰는 자리표시 키(실제 호출 없음)
API_TEXTS_DIR = "api_texts"  # Open API 가 준 본문(4단계 입력) — data/crawler/api_texts/<id>.txt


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
        outcomes.append(dedupe_pages(outcome, known))
    return outcomes


def dedupe_pages(outcome: WorkOutcome, known: KnownCatalog) -> WorkOutcome:
    """3단계: 이미 등록된 URL 이나 같은 (말한 사람·날짜·자료명)은 뺍니다(기본 수집처·다른 출처의 같은 연설 포함)."""
    if not outcome.pages:
        return outcome
    fresh = [p for p in outcome.pages if url_hash(p.url) not in known.urls and (not p.dedupe or p.dedupe not in known.metas)]
    known.urls.update(url_hash(p.url) for p in fresh)
    known.metas.update(p.dedupe for p in fresh if p.dedupe)
    if not fresh:
        outcome.status, outcome.reason = "duplicate", "duplicate"
    outcome.pages = fresh
    return outcome


def summarize_outcomes(outcomes: list[WorkOutcome]) -> dict[str, Any]:
    """결과 요약(스케줄러 메시지·대시보드용)."""
    rejected = Counter(o.reason or "error" for o in outcomes if o.status == "rejected")
    return {
        "suggested": len(outcomes),
        "by_region": {r: sum(1 for o in outcomes if o.work.region == r) for r in REGIONS},
        "by_type": dict(Counter(o.source_type for o in outcomes)),
        "usage": dict(Counter(p.usage_status for o in outcomes if o.status == "queued" for p in o.pages)),
        "queued_works": sum(1 for o in outcomes if o.status == "queued"),
        "queued_pages": sum(len(o.pages) for o in outcomes if o.status == "queued"),
        "held": sum(1 for o in outcomes if o.status == "held"),
        "transient": sum(1 for o in outcomes if o.transient),
        "retried": sum(1 for o in outcomes if o.origin == "retry"),
        # 확인 API 가 일시 장애라 아무것도 올리지 못했으면 스케줄러가 20시간이 아니라 30분 뒤 다시 찾게 함(partial)
        "degraded": bool(outcomes) and not any(o.status == "queued" for o in outcomes)
        and any(o.transient for o in outcomes),
        "rejected": dict(rejected),
        "duplicates": sum(1 for o in outcomes if o.status == "duplicate"),
        "works": [{"region": o.work.region, "author": o.work.author, "title": o.work.title, "status": o.status,
                   "reason": o.reason, "death_year": o.death_year, "origin": o.origin, "pages": len(o.pages),
                   "source_type": o.source_type, "usage": [p.usage_status for p in o.pages]} for o in outcomes],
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


def build_client(settings: Any, curated: dict[str, Any], fixtures: Path | None, transport: Any) -> PoliteApiClient:
    """검색 API 호출기 — API 별 정책(Gutendex 시간 제한·연속 실패 차단, 재시도 횟수)."""
    retries = max(0, settings.crawl_discovery_api_retries)
    policies = {name: ApiPolicy(retries=retries) for name in ("wikidata", "mediawiki", "wikiquote", "nl_isbn",
                                                              "copyright_expired", "mofa_speech", "assembly_policy",
                                                              "assembly_inaugural", "assembly_guest")}
    policies["gutendex"] = ApiPolicy(timeout_s=max(settings.crawl_discovery_gutendex_timeout_s, 5.0), retries=1,
                                     breaker_threshold=2)
    policies["page_check"] = ApiPolicy(timeout_s=20.0, retries=1, breaker_threshold=3)
    return PoliteApiClient(str(curated.get("user_agent") or "AidulQuoteCollector/1.0"),
                           interval_s=0.0 if fixtures else settings.crawl_discovery_api_interval_s,
                           transport=transport, policies=policies,
                           max_wait_s=0.01 if fixtures else settings.crawl_discovery_api_max_wait_s,
                           sleep=(lambda _s: None) if fixtures else time.sleep)


def stage_texts(outcomes: list[WorkOutcome], items: dict[str, OfficialItem], out_dir: Path) -> int:
    """Open API 가 본문을 준 출처(외교부 연설문)는 본문을 대기열 옆 파일로 둡니다(4단계 수집기가 정제, 5단계에서 지움)."""
    count = 0
    folder = out_dir / API_TEXTS_DIR
    for o in outcomes:
        for page in o.pages:
            item = items.get(page.url)
            if page.mode != "openapi" or item is None or not item.text:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{page.id}.txt").write_text(item.text, encoding="utf-8")
            count += 1
    return count


def lanes_of(settings: Any, override: str | list[str] | None = None) -> list[str]:
    """실행할 찾기 방식(설정 또는 --lanes). 알 수 없는 이름은 무시하고, 하나도 없으면 문학 작품만."""
    raw = override if override is not None else str(getattr(settings, "crawl_discovery_lanes", ",".join(LANES)))
    names = {x.strip() for x in (raw.split(",") if isinstance(raw, str) else raw)}
    return [lane for lane in LANES if lane in names] or ["literature"]


def _fixture_registry(settings: Any) -> Any:
    """오프라인 재현용 Open API 레지스트리(키 자리표시 — 가짜 전송기만 부름)."""
    from app.openapi_clients.registry import OpenApiRegistry

    registry = OpenApiRegistry(settings)
    for client in registry.clients.values():
        client.api_key = client.api_key or FIXTURE_KEY
    return registry


def public_data_sink(settings: Any, pool: Any) -> Any:
    """공공 데이터 기록기(Open API 호출을 「공공 데이터」 탭 표에도 남김). PUBLIC_DATA_STORE=false 여도 호출 기록은 남김."""
    try:
        from app.public_data.repository import PublicDataRecorder, PublicDataRepository

        return PublicDataRecorder(PublicDataRepository(pool), bool(getattr(settings, "public_data_store", True)),
                                  int(getattr(settings, "public_data_call_retention_days", 400) or 400))
    except Exception:
        logger.exception("공공 데이터 기록기 준비 실패 — crawl_api_calls 만 남깁니다")
        return None


def run_discovery(settings: Any, pool: Any, *, fixtures: Path | None = None, run_id: int | None = None,
                  per_region: int | None = None, now: datetime | None = None, result: dict[str, Any] | None = None,
                  transport: Any = None, openai_http_client: Any = None, ignore_backlog: bool = False,
                  lanes: str | list[str] | None = None, registry: Any = None) -> dict[str, Any]:
    """0~3단계를 실행하고 요약을 돌려줍니다.

    Args:
        fixtures: 오프라인 재현 폴더(가짜 API·LLM 대신 기본 목록).
        run_id: 스케줄러 실행 번호(crawl_api_calls.run_id 로 남김).
        result: 진행 중 요약을 채울 dict(멈춤 신호로 중간에 끝나도 지금까지의 결과를 남기기 위해).
        ignore_backlog: 검토 대기 기준을 이번만 무시(수동 실행용 --ignore-backlog).
        lanes: 찾기 방식(쉼표) — 없으면 CRAWL_DISCOVERY_LANES.
        registry: Open API 레지스트리(테스트용).
    """
    now = now or datetime.now(timezone.utc)
    out = result if result is not None else {}
    repo = DiscoveryRepository(pool)
    curated = load_curated(CURATED_PATH)
    per_region = max(1, per_region or settings.crawl_discovery_works_per_region)
    chosen = lanes_of(settings, lanes)
    out.update(per_region=per_region, lanes=chosen, suggesters=[], api_calls={})
    backlog = repo.review_backlog()
    out["review_backlog"] = backlog
    if backlog >= settings.crawl_discovery_review_backlog and not ignore_backlog:
        out["skipped"] = (f"검토 대기 후보가 {backlog}건이라(기준 {settings.crawl_discovery_review_backlog}건) "
                          "새 출처 찾기를 쉬어요. 지금 꼭 찾으려면 --ignore-backlog 를 붙이세요.")
        logger.warning("%s", out["skipped"])  # 예전에는 '제안 0편'만 찍혀 이유가 보이지 않았음
        out["export"] = repo.export(settings.crawl_discovery_dir, curated)
        return out
    domains = DomainRepository(pool)
    domain_file = load_domain_file()
    domains.seed(domain_file, now)
    policy = DomainPolicy(domain_file, domains.status_map())
    out["held_release"] = repo.release_held(policy, now)
    known = repo.known(now, curated)
    out["known_works"] = len(known.keys)
    # 2026-12-20: '오늘의 문장'이 결과 없음으로 끝난 주제(코드만 — 학생 글 없음)를 LLM 질문에 넣어 부족한 주제부터 찾음
    focus = [] if fixtures is not None else gap_focus(pool)
    if focus:
        out["focus_topics"] = focus
    if fixtures is not None and transport is None:
        transport = FixtureTransport(load_catalog(fixtures))
    user_agent = str(curated.get("user_agent") or "AidulQuoteCollector/1.0")
    client = build_client(settings, curated, fixtures, transport)
    maxlag = int(getattr(settings, "crawl_discovery_wikidata_maxlag", 0) or 0) or None
    outcomes: list[WorkOutcome] = []
    try:
        if registry is None and fixtures is not None:
            registry = _fixture_registry(settings)
        bridge = OpenApiBridge(settings, client, registry, sink=public_data_sink(settings, pool))
        today = local_today(settings, now)
        wikidata = WikidataClient(client, maxlag)
        verifier = SourceVerifier(client, policy, user_agent=user_agent, bridge=bridge, wikidata=wikidata,
                                  wikiquote=WikiquoteClient(client), today=today)
        resolvers = create_resolvers(client, settings.crawl_discovery_pages_per_work, today, maxlag,
                                     ExpiredWorksClient(bridge))
        outcomes += retry_pending(repo, now, resolvers, verifier, known)
        if "literature" in chosen:
            outcomes += literature_lane(settings, client, known, per_region, resolvers, outcomes, out, fixtures,
                                        openai_http_client, focus)
        if "official" in chosen:
            finder = OfficialSpeechFinder(bridge, [e.strip() for e in settings.crawl_discovery_eraco.split(",")],
                                          settings.crawl_discovery_official_per_run)
            items = {i.url: i for i in finder.find(known.urls)}
            official = [dedupe_pages(verifier.verify_official(item), known) for item in items.values()]
            out["staged_texts"] = stage_texts(official, items, settings.crawl_discovery_dir)
            outcomes += official
        if "web" in chosen:
            outcomes += web_lane(settings, client, known, policy, verifier, out, fixtures, openai_http_client, focus)
        out.update(summarize_outcomes(outcomes))
        if out.get("degraded"):
            logger.warning("확인 API 가 응답하지 않아 %s건을 판정하지 못했어요 — %s분 뒤 다시 확인해요(30일 묶지 않음).",
                           out.get("transient"), settings.crawl_discovery_transient_recheck_minutes)
        return out
    finally:
        # 멈춤 신호·오류로 중간에 끝나도 확인한 작품과 API 호출 기록은 남깁니다(다음 실행이 같은 작업을 반복하지 않게).
        try:
            if outcomes:
                out["saved"] = repo.save_outcomes(outcomes, "seed", run_id, now,
                                                  settings.crawl_discovery_reject_recheck_days,
                                                  settings.crawl_discovery_transient_recheck_minutes)
            repo.record_calls(client.calls, run_id)
            repo.prune_calls(now - timedelta(days=max(settings.crawl_api_call_retention_days, 30)))
            out["export"] = repo.export(settings.crawl_discovery_dir, curated)
            out["domains"] = domains.counts()
        finally:
            out["api_calls"] = call_stats(client.calls)
            client.close()


def retry_pending(repo: DiscoveryRepository, now: datetime, resolvers: dict[str, Any], verifier: SourceVerifier,
                  known: KnownCatalog) -> list[WorkOutcome]:
    """일시 장애로 판정을 미룬 작품·출처를 먼저 다시 확인합니다(LLM 에 새로 묻지 않아 비용·중복이 줄어듦)."""
    outcomes: list[WorkOutcome] = []
    for row in repo.due_retries(now):
        known.keys.discard(row["work_key"])
        lead = row["evidence"].get("lead")
        try:
            if isinstance(lead, dict):
                outcome = verifier.verify(SourceLead(**lead), "retry")
            else:
                outcome = resolvers[row["region"]].resolve(retry_work(row))
                outcome.origin = "retry"
        except CrawlStopped:
            raise
        except Exception as exc:
            logger.exception("다시 확인 실패: %s — %s", row["author"], row["title"])
            outcome = WorkOutcome(retry_work(row), row["work_key"], "rejected", "error",
                                  evidence={"error": short_error(exc)}, origin="retry")
        outcomes.append(dedupe_pages(outcome, known))
    if outcomes:
        logger.info("일시 장애로 미뤘던 %s건을 다시 확인했어요.", len(outcomes))
    return outcomes


def literature_lane(settings: Any, client: PoliteApiClient, known: KnownCatalog, per_region: int,
                    resolvers: dict[str, Any], done: list[WorkOutcome], out: dict[str, Any], fixtures: Path | None,
                    openai_http_client: Any, focus: list[str] | None = None) -> list[WorkOutcome]:
    """문학 작품(퍼블릭 도메인) 흐름 — 12-09 의 작품 찾기 그대로(재확인한 문학 작품 수만큼 덜 찾음)."""
    redone = Counter(o.work.region for o in done if o.source_type == "literature" and o.origin == "retry")
    need = max(0, per_region - max(redone.values(), default=0))
    if need == 0:
        return []
    if fixtures is not None:  # 오프라인 재현: 인터넷(LLM)을 부르지 않고 기본 목록만
        client.record(ApiCall("openai", "suggest", "skipped", "llm_unavailable", target="오프라인 재현(--fixtures)"))
        chain: list[WorkSuggester] = [SeedWorkSuggester()]
    else:
        chain = create_suggesters(settings, client, openai_http_client, focus)
    works, origin, used = gather_suggestions(chain, need, known)
    out["suggesters"] = list(dict.fromkeys([*out.get("suggesters", []), *used]))
    return resolve_all(works, origin, resolvers, known)


def web_lane(settings: Any, client: PoliteApiClient, known: KnownCatalog, policy: DomainPolicy,
             verifier: SourceVerifier, out: dict[str, Any], fixtures: Path | None,
             openai_http_client: Any, focus: list[str] | None = None) -> list[WorkOutcome]:
    """출처형(출판사·작가 공식 소개, 공식 인터뷰·연설·기관 기록) — 웹 검색 → JSON 정리 → 유형별 확인."""
    count = max(1, settings.crawl_discovery_sources_per_run)
    scope = getattr(settings, "crawl_discovery_web_scope", "open")
    filters = ({"allowed_domains": policy.allowed_domains()} if scope == "approved"
               else {"blocked_domains": policy.blocked_domains()})
    if fixtures is not None:
        client.record(ApiCall("openai_search", "search", "skipped", "llm_unavailable", target="오프라인 재현(--fixtures)"))
        seed = fixtures / "discovery" / "seed_sources.yaml"  # 재현용 목록(승인 대기·차단 예시 포함)이 있으면 그것을
        chain: list[Any] = [SeedSourceSuggester(seed) if seed.exists() else SeedSourceSuggester()]
    else:
        chain = create_source_suggesters(settings, client, filters, openai_http_client, focus=focus)
    leads: list[SourceLead] = []
    origin = "seed_source"
    for strategy in chain:
        try:
            leads = strategy.suggest(count, known.source_titles, known.urls)
        except SourceSuggestionError as exc:
            logger.warning("출처 후보 실패(%s) — 다음 전략으로: %s", strategy.name, exc)
            continue
        if leads:
            origin = "openai_search" if strategy.name == "openai_search" else "seed_source"
            out["suggesters"] = list(dict.fromkeys([*out.get("suggesters", []), strategy.name]))
            break
    outcomes: list[WorkOutcome] = []
    for lead in leads:
        key = work_key(lead.speaker, lead.title)
        if key in known.keys:
            continue
        known.keys.add(key)
        try:
            outcome = verifier.verify(lead, origin)
        except CrawlStopped:
            raise
        except Exception as exc:
            logger.exception("출처 확인 실패: %s — %s", lead.speaker, lead.title)
            outcome = WorkOutcome(SourceVerifier.work_of(lead), key, "rejected", "error",
                                  evidence={"error": short_error(exc)}, origin=origin, source_type=lead.source_type)
        outcomes.append(dedupe_pages(outcome, known))
    held = [o for o in outcomes if o.status == "held"]
    if held:
        logger.info("승인 목록에 없는 새 도메인 %s곳은 '승인 대기'로 두었어요: %s — python -m crawler.domains list "
                    "--status pending", len(held), ", ".join(sorted({str(o.evidence.get('domain')) for o in held}))[:200])
    return outcomes


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description="자동 발견: 새 작품 찾기 → 수집 대기열(sources.yaml)")
    parser.add_argument("--mysql", action="store_true", help="MySQL 에 기록(필수 — 대기열·완료 목록의 원본)")
    parser.add_argument("--fixtures", type=Path, default=None, help="오프라인 재현 폴더(가짜 API)")
    parser.add_argument("--per-region", type=int, default=None, help="지역별 작품 수(기본 CRAWL_DISCOVERY_WORKS_PER_REGION)")
    parser.add_argument("--run-id", type=int, default=None, help="스케줄러 실행 번호(기록용)")
    parser.add_argument("--trigger", choices=["cli", "schedule", "startup", "manual"], default="cli")
    parser.add_argument("--result-file", type=Path, default=None, help="결과 JSON 경로(스케줄러가 읽음)")
    parser.add_argument("--ignore-backlog", action="store_true",
                        help="검토 대기 후보가 기준(CRAWL_DISCOVERY_REVIEW_BACKLOG) 이상이어도 이번 한 번은 찾기(시험용)")
    parser.add_argument("--lanes", default=None,
                        help="찾기 방식(쉼표): literature,official,web — 기본 CRAWL_DISCOVERY_LANES")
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
        pool.apply_schema()  # 새 표(crawl_page_meta·crawl_domains)가 없으면 만듦(CREATE TABLE IF NOT EXISTS, 멱등)
        lanes = [x.strip() for x in args.lanes.split(",")] if args.lanes else None
        run_discovery(settings, pool, fixtures=args.fixtures, run_id=args.run_id, per_region=args.per_region,
                      result=run, ignore_backlog=args.ignore_backlog, lanes=lanes)
        run["ok"] = True
        if run.get("skipped"):
            logger.warning("자동 발견 쉼: %s", run["skipped"])
        else:
            logger.info("자동 발견 끝: 후보 %s건(%s) · 대기열 %s건(%s쪽) · 승인 대기 %s건 · 일시 장애 %s건(곧 다시 확인) · "
                        "제외 %s · 중복 %s", run.get("suggested", 0), run.get("by_type", {}), run.get("queued_works", 0),
                        run.get("queued_pages", 0), run.get("held", 0), run.get("transient", 0),
                        run.get("rejected", {}), run.get("duplicates", 0))
            logger.info("검색 API 호출: %s", run.get("api_calls", {}))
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
