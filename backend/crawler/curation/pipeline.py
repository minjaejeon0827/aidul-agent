"""후보 문장 선별 실행(템플릿 메서드) — 잠금 → 규칙 검사 → AI 판정 → 등록 → 기록.

한 번 실행(자동 수집의 빈 칸 하나 = 최대 9분)에 AI 판정은 ``limit``(CURATION_PER_RUN, 기본 120)문장까지,
규칙 검사는 그보다 넓게(최대 3,000문장) 봅니다. 규칙에서 빠진 문장은 바로 기록해 다시 보지 않고,
AI 판정을 못 한 문장(시간·실패)은 기록하지 않아 다음 실행이 이어서 봅니다.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from crawler.curation.judges import JudgeError, create_judges
from crawler.curation.models import Screened, Verdict
from crawler.curation.screen import RuleScreen
from crawler.curation.store import CurationRepository
from crawler.discovery.http import ApiCall

logger = logging.getLogger("crawler.curation")
MAX_SCAN = 3000


class CallRecorder:
    """OpenAI 호출 기록 모음(PoliteApiClient.record 와 같은 모양 — 대시보드 crawl_api_calls 로 저장)."""

    def __init__(self) -> None:
        """빈 기록."""
        self.calls: list[ApiCall] = []

    def record(self, call: ApiCall) -> None:
        """호출 1건(키·본문 없음)."""
        self.calls.append(call)
        logger.info("API %s/%s %s%s", call.api, call.purpose, call.status, f"({call.reason})" if call.reason else "")


def _now() -> datetime:
    """UTC naive."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def run_curation(settings: Any, pool: Any, *, limit: int | None = None, offline: bool = False,
                 run_id: int | None = None, http_client: Any = None, max_seconds: float = 480.0,
                 result: dict[str, Any] | None = None, repo: CurationRepository | None = None) -> dict[str, Any]:
    """후보 문장을 선별해 추천 후보로 올립니다.

    Args:
        limit: AI 판정할 문장 수 상한(없으면 CURATION_PER_RUN).
        offline: 인터넷(LLM)을 부르지 않음(오프라인 재현).
        run_id: 자동 실행 번호(crawl_runs.run_id) — 기록에 남김.
        http_client: openai SDK 전송 클라이언트(테스트용).
        max_seconds: 이 시간이 지나면 새 판정을 시작하지 않음(자동 실행 9분 안에 끝나게).
        result: 진행 중 요약을 채울 dict(멈춤 신호로 끝나도 지금까지의 결과를 남기기 위해).
    """
    out = result if result is not None else {}
    started = time.monotonic()
    limit = max(1, int(limit or settings.curation_per_run))
    repo = repo or CurationRepository(pool)
    recorder = CallRecorder()
    out.update(screened=0, rule_rejected=0, needs_human=0, judged=0, passed=0, rejected=0, promoted=0,
               judge_failed=0, engine=None, reasons={}, mode="offline" if offline else "live")
    try:
        with repo.lock() as got:
            if not got:
                out["skipped"] = "다른 후보 선별이 실행 중이라 이번에는 쉬어요."
                return out
            repo.ensure_codes()
            rows = repo.pending(min(MAX_SCAN, max(limit * 15, 300)))
            out["screened"] = len(rows)
            screen = RuleScreen(settings.curation_min_chars, settings.curation_max_chars)
            screened = [screen.check(r) for r in rows]
            held = [s for s in screened if s.stage != "passed"]
            passed = [s for s in screened if s.stage == "passed"]
            reasons = Counter(code for s in held for code in s.reasons)
            out.update(rule_rejected=sum(s.stage == "rule_rejected" for s in held),
                       needs_human=sum(s.stage == "needs_human" for s in held))
            repo.record_screened(held, run_id)
            judges = create_judges(settings, recorder, http_client, offline)
            require_llm = bool(settings.curation_llm_required) and not offline
            if passed and require_llm and not any(j.is_llm for j in judges):
                out["skipped"] = (f"규칙 검사 {len(rows)}건(통과 {len(passed)}건) — 운영에서는 AI 판정(LLM)으로만 추천 후보에 "
                                  "올려요. OPENAI_API_KEY·LLM_PROVIDER 를 확인하세요.")
                return out
            todo = passed[:limit]
            pool_size = repo.pool_size()
            max_pool = max(0, int(settings.curation_max_pool))
            batch_size = max(1, min(int(settings.curation_batch), 30))
            engines: Counter[str] = Counter()
            for i in range(0, len(todo), batch_size):
                if time.monotonic() - started > max_seconds:
                    logger.info("선별 시간 %ss 를 넘겨 남은 %s건은 다음 칸에 이어서 해요", max_seconds, len(todo) - i)
                    break
                batch = todo[i:i + batch_size]
                verdicts = _judge(judges, batch, require_llm, out)
                if verdicts is None:
                    break  # 운영에서 LLM 실패 → 남은 문장은 다음 칸에(규칙 판정으로 올리지 않음)
                by_id = {s.row.candidate_id: s for s in batch}
                records: list[tuple[Screened, Verdict]] = []
                for v in verdicts:
                    s = by_id.get(v.candidate_id)
                    if s is None:
                        continue
                    engines[v.engine] += 1
                    out["judged"] += 1
                    if v.stage == "passed" and pool_size < max_pool:
                        repo.promote(s, v, run_id)
                        pool_size += 1
                        out["passed"] += 1
                        out["promoted"] += 1
                        continue
                    if v.stage == "passed":
                        v.reasons = [*v.reasons, "pool_full"]
                        out["passed"] += 1
                    elif v.stage == "needs_human":
                        out["needs_human"] += 1
                    else:
                        out["rejected"] += 1
                    reasons.update(v.reasons)
                    records.append((s, v))
                repo.record_verdicts(records, run_id)
            out["engine"] = ",".join(engines) or None
            out["reasons"] = dict(reasons)
            out["pool"] = pool_size
            return out
    finally:
        out["api_calls"] = dict(Counter(f"{c.api}:{c.status}" for c in recorder.calls))
        try:
            if recorder.calls:
                from crawler.discovery.registry import DiscoveryRepository

                DiscoveryRepository(pool).record_calls(recorder.calls, run_id)
        except Exception:  # 호출 기록 실패가 선별 결과를 망치지 않게
            logger.exception("선별 API 호출 기록 저장 실패")
        logger.info("후보 선별 끝: 규칙 검사 %s · 규칙 제외 %s · AI 판정 %s · 등록 %s · %.1fs", out.get("screened"),
                    out.get("rule_rejected"), out.get("judged"), out.get("promoted"), time.monotonic() - started)


def _judge(judges: list[Any], batch: list[Screened], require_llm: bool, out: dict[str, Any]) -> list[Verdict] | None:
    """앞 전략부터 판정. 운영(require_llm)에서 LLM 이 실패하면 None(규칙 판정으로 넘기지 않음)."""
    for judge in judges:
        if require_llm and not judge.is_llm:
            return None
        try:
            return judge.judge(batch)
        except JudgeError as exc:
            out["judge_failed"] = int(out.get("judge_failed") or 0) + 1
            logger.warning("AI 판정 실패(%s) — %s", judge.name, exc)
            continue
    return None
