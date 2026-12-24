"""「연동 상태」 점검 서비스(Health Check).

FastAPI 가 지금 실제로 쓰고 있는 구성 요소(MySQL·Redis·Celery)와 MCP 서버, 웹크롤러(Selenium·BS4),
공공 Open API 인증키를 한 번에 점검해, 사람이 읽을 수 있는 결과와 고치는 방법으로 돌려줍니다.

원칙:
    - 비밀값(키·비밀번호·접속 URL 의 계정 부분)은 결과에 넣지 않습니다. 키는 '설정됨/비어 있음'만 알려 줍니다.
    - 항목마다 시간 제한을 둬서, 하나가 멈춰도 전체 점검은 끝납니다.
    - Open API 는 캐시를 건너뛰고 소스마다 1건만 실제로 호출합니다(지금 키가 통하는지가 목적).
    - Redis·Celery 는 스레드에서 동기 PING(워커와 같은 방식)으로 확인해, 이벤트 루프가 바빠도 오판하지 않습니다.

디자인 패턴:
    - 템플릿 메서드: ``_component`` 가 시간 제한·예외 처리를 맡고, 항목별 ``check_*`` 메서드는 판정만 합니다.

GCP Cloud Run(2026-12-17):
    Cloud Run 은 내 PC 의 backend/.env 를 읽지 않습니다. 그래서 운영 서버(``K_SERVICE`` 환경 변수가 있음)에서는
    '고치는 방법'을 '.env 고치고 FastAPI 다시 시작' 대신 배포 명령(``./deploy/gcp/deploy.sh keys``·``deploy``·``crawler``)으로
    안내합니다. 웹크롤러는 운영 웹 이미지에 수집기·크롬이 없으므로(의도), 수집 전용 Cloud Run Job 이 남긴 기록
    (MySQL ``crawl_runs`` + 같은 버킷의 ``reports/crawler_status.json``)을 보여 줍니다.

웹크롤러 '마지막 자동 확인'(2026-12-18):
    운영 12-18 00:20 이후 자동 수집이 밤새 '쉼'만 했는데(작품 찾기 기준 때문) 화면에는 아무 기록이 없어 멈춘 것처럼 보였습니다.
    ``crawler.auto_run`` 이 칸마다 남기는 ``auto_run`` 구역(언제·무엇을·왜)을 보여 주고, 수집 시간대 안에서 기록이
    끊기면(Cloud Scheduler 가 깨우지 않음·시작 전 실패) 경고합니다.

2026-12-18 오후:
    - 실패한 칸은 계획 이유('대기열이 비어 새 작품을 찾아요') 대신 수집기가 남긴 결과(예: ``ModuleNotFoundError … — 고치는 방법``)를
      보여 주고, '깨우기 문제'(스케줄러·시작 전 실패)와 '실행 실패'(run.log 원인)를 다른 안내로 나눔.
    - 공유 IP 풀 안내에 'egress 가 되돌렸어요로 끝났다면' 한 줄 — 예전 egress 는 Cloud Run 이 예약한 /healthz 로 확인해
      늘 되돌렸음(새 deploy.sh 는 /health).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from app.core.errors import ServiceError
from app.schemas.integrations import (
    CheckStatus,
    ComponentCheck,
    IntegrationReport,
    KeyCheck,
    SourceCheck,
    SubCheck,
)
from app.services import infra_probe
from app.services.crawler_labels import SOURCE_CHECK_LABELS

if TYPE_CHECKING:
    from app.services.container import Container

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parents[2]
COMPONENT_TIMEOUT_S: dict[str, float] = {"fastapi": 5.0, "database": 5.0, "redis": 10.0, "celery": 15.0,
                                         "crawler": 10.0}
PROBE_CONCURRENCY = 8  # data.go.kr 초당 제한은 API(서비스)별이라 소스 여러 개를 동시에 불러도 됩니다.
MCP_TOOL_COUNT = 12  # 그림 놀이 마무리 대화(drawing_reflect) 추가로 11 → 12

# 소스별 점검용 최소 호출 파라미터(1건만 요청해 할당량을 아낍니다). 값은 각 기관 활용명세의 예시값입니다.
PROBE_PARAMS: dict[str, dict[str, str]] = {
    "kosis_list": {"vwCd": "MT_ZTITLE", "parentListId": "A"},
    "kcps_survey": {"srvyId": "KPS00001", "pageNo": "1", "numOfRows": "1"},  # 공공데이터포털 '데이터 미리보기' 샘플값
    "kececp_stats": {"stat": "height", "pageNo": "1", "numOfRows": "1"},
    "youth1388": {"page": "1", "perPage": "1"},
    "copyright_expired": {"pageNo": "1", "numOfRows": "1"},
    "careernet": {"kind": "jobs"},
    "law_search": {"target": "law", "query": "청소년보호법", "pageNo": "1", "numOfRows": "1"},
    "easylaw_search": {"kind": "group", "pageNo": "1", "numOfRows": "1"},
    "lifelaw_qna": {"txtQuery": "병역법", "pageNo": "1", "numOfRows": "1"},
    "lifelaw_info": {"txtQuery": "캠핑", "pageNo": "1", "numOfRows": "1"},
    # 14~18(웹크롤러 출처 확인용). 국회 명세서 샘플 URL 이 제21대이므로 같은 값으로 1건만 요청합니다.
    "nl_isbn": {"title": "토지", "page_no": "1", "page_size": "1"},
    "assembly_guest": {"ERACO": "제21대", "pIndex": "1", "pSize": "1"},
    "mofa_speech": {"pageNo": "1", "numOfRows": "1"},
    "assembly_inaugural": {"ERACO": "제21대", "pIndex": "1", "pSize": "1"},
    "assembly_policy": {"ERACO": "제21대", "pIndex": "1", "pSize": "1"},
}
DEFAULT_PROBE: dict[str, str] = {"pageNo": "1", "numOfRows": "1"}

# 화면에 보여 줄 키 이름(순서 = 화면 순서)
KEY_NAMES: dict[str, str] = {
    "DATA_GO_KR_SERVICE_KEY": "공공데이터포털 인증키",
    "KOSIS_API_KEY": "KOSIS 국가통계포털 인증키",
    "CAREERNET_API_KEY": "커리어넷 인증키",
    "EASYLAW_API_KEY": "생활법령 공동활용 인증키",
    "NL_CERT_KEY": "국립중앙도서관 인증키",
    "ASSEMBLY_API_KEY": "열린국회정보 인증키",
}
# 키별 인증 오류 해결 방법(발급처가 모두 다릅니다)
KEY_AUTH_FIX: dict[str, str] = {
    "DATA_GO_KR_SERVICE_KEY": ("공공데이터포털 마이페이지 → 개발계정에서 '일반 인증키(Decoding)'를 복사해 넣고, "
                               "API마다 활용신청이 승인됐는지 확인하세요. 승인 직후엔 반영까지 시간이 걸릴 수 있어요."),
    "KOSIS_API_KEY": "KOSIS 공유서비스 → 활용신청 → 신청현황에 보이는 인증키를 끝의 '=' 까지 그대로 넣으세요.",
    "CAREERNET_API_KEY": "커리어넷 OPEN API 인증키 발급(담당자 승인)이 끝났는지, 키를 그대로 넣었는지 확인하세요.",
    "EASYLAW_API_KEY": ("생활법령 공동활용센터(open.easylaw.go.kr)에서 발급받은 서비스키인지 확인하세요. "
                        "공공데이터포털 키와는 다른 키예요."),
    "NL_CERT_KEY": ("국립중앙도서관 Open API(www.nl.go.kr → 도서관 서비스 → Open API) 인증키 발급·승인이 끝났는지, "
                    "ISBN 서지정보 API 를 함께 신청했는지 확인하세요."),
    "ASSEMBLY_API_KEY": ("열린국회정보(open.assembly.go.kr) → 마이페이지 → 인증키 발급 내역의 키를 그대로 넣으세요. "
                         "ERROR-290 은 키 오류, ERROR-337 은 일별 호출 한도 초과예요."),
}
OFF_CODES = {"OP_NOT_CONFIGURED", "API_KEY_MISSING"}
# 실패 원인별 고치는 방법(앞에 있을수록 먼저 안내)
FIX_BY_CODE: list[tuple[str, str]] = [
    ("UPSTREAM_HTTP", "HTTP 404면 호출 주소(상세기능 경로), 500번대면 기관 서버 장애예요."),
    ("UPSTREAM_FORMAT", "기관이 JSON·XML 대신 웹페이지를 보냈어요. 호출 주소나 인증키를 확인하세요."),
    ("UPSTREAM_TIMEOUT", "이 PC에서 기관 서버에 연결되는지 확인하세요. 회사·학교 망이면 방화벽이나 프록시가 막고 있을 수 있어요."),
    ("UPSTREAM_FAILED", "이 PC의 인터넷 연결과 방화벽·프록시 설정을 확인하세요."),
    ("UPSTREAM_ERROR", "기관 서버가 오류를 돌려줬어요. 메시지의 코드를 확인하고 잠시 뒤 다시 점검하세요."),
]
AUTH_PARTIAL_FIX = ("키는 맞아요. 실패한 API는 공공데이터포털 마이페이지에서 활용신청이 승인됐는지 확인하세요. "
                    "data.go.kr 키는 API마다 따로 신청해야 해요.")
OPERATIONS_FIX = "경로 설정 전인 API는 활용명세의 상세기능 경로를 .env 의 OPENAPI_OPERATIONS 에 넣으면 호출돼요."
CRAWL_FIXTURE_CMD = "python -m crawler.run_crawl --fixtures tests/fixtures/crawler --out data/candidates_fixture"
# 자동 수집 실행 상태(crawl_runs.status) → 화면 표시
AUTO_RUN_STATUS: dict[str, CheckStatus] = {"done": "ok", "partial": "warn", "timeout": "warn", "stopped": "warn",
                                           "skipped": "warn", "failed": "error"}
AUTO_TRIGGERS = {"schedule", "startup", "manual"}
AUTO_TASK_LABELS = {"crawl": "수집", "verify": "원문 대조", "discover": "작품 찾기", "curate": "후보 문장 선별"}
# GCP 운영(Cloud Run)에서 고치는 방법(2026-12-17) — 운영 서버는 .env 를 읽지 않음
GCP_KEYS_FIX = ("운영 서버(Cloud Run)는 backend/.env 를 읽지 않아요. .env 에 {env} 값을 넣었다면 Ubuntu 에서 "
                "./deploy/gcp/deploy.sh keys → ./deploy/gcp/deploy.sh deploy 를 한 줄씩 실행하세요(값은 Secret Manager 로만 가요).")
GCP_REDEPLOY_FIX = "Ubuntu 에서 새 deploy.sh 로 ./deploy/gcp/deploy.sh build → ./deploy/gcp/deploy.sh deploy 를 한 줄씩 실행하세요."
# 기관 서버 '응답 시간 초과'(2026-12-17 오후): Cloud Run 은 기본으로 Google 공유 IP 풀에서 나가고, 공공데이터포털·KOSIS·생활법령·
# 열린국회정보 같은 일부 기관 서버는 이런 IP(해외·클라우드 공유 풀)를 막아 연결이 시간 초과가 됨. 내 PC 는 국내 IP 라 정상
GCP_EGRESS_FIX = ("운영 서버(Cloud Run)는 Google 공유 IP 풀로 나가는데, 이 기관 서버는 그런 IP(해외·클라우드로 분류)를 막아 "
                  "연결이 '시간 초과'가 돼요(내 PC 는 국내 IP 라 정상). Ubuntu 에서 ./deploy/gcp/deploy.sh egress 를 한 번 실행해 "
                  "서울 고정 IP(Cloud NAT)로 나가게 하세요. egress 가 '되돌렸어요'로 끝났다면(예전 deploy.sh 는 Cloud Run 이 막아 둔 "
                  "/healthz 로 확인해 늘 실패) 새 deploy.sh 로 build → deploy → egress 를 한 줄씩 실행하세요.")
GCP_EGRESS_STATIC_FIX = ("서울 고정 IP {ip}(Cloud NAT)로 나가는데도 시간 초과예요. 기관이 서버 IP 등록을 요구할 수 있어요 — "
                         "이 IP 로 기관 활용지원센터에 등록을 요청하세요(docs/templates/OPENAPI_IP_ALLOWLIST_REQUEST.md). "
                         "잠깐의 기관 장애일 수도 있으니 10분 뒤 한 번 더 점검하세요.")
NETWORK_CODES = {"UPSTREAM_TIMEOUT", "UPSTREAM_FAILED"}
GCP_CRAWLER_FIX = ("Ubuntu 에서 ./deploy/gcp/deploy.sh crawler 를 한 번 실행하세요(수집 전용 Cloud Run Job·스케줄러를 만들고 "
                   "지금 한 번 수집한 뒤 이 화면에 연결해요, 15분 안팎).")
# 마지막 자동 확인(2026-12-18): crawler.auto_run 이 10분마다 남기는 '언제·무엇을·왜'(crawler_status.json 의 auto_run 구역)
TICK_STATUS: dict[str, CheckStatus] = {"done": "ok", "partial": "warn", "idle": "ok", "skipped": "ok",
                                       "claimed_elsewhere": "ok", "outside_window": "ok", "timeout": "warn",
                                       "stopped": "warn", "failed": "error", "error": "error", "config_error": "error"}
TICK_TASK_LABELS = {"crawl": "수집", "verify": "원문 대조", "discover": "작품 찾기", "curate": "후보 문장 선별",
                    "idle": "쉼"}
TICK_STATUS_LABELS = {"done": "완료", "partial": "일부 실패", "skipped": "건너뜀(다른 실행이 진행 중)",
                      "claimed_elsewhere": "다른 실행이 맡음", "outside_window": "시간대 밖", "timeout": "시간 초과",
                      "stopped": "멈춤", "failed": "실패", "error": "실패", "config_error": "설정 문제"}
# 실행은 시작됐는데 실패(2026-12-18 오후): 원인은 버킷의 run.log 에 있음 → 명령 한 줄로 끝부분을 봄(키는 가림)
GCP_RUN_FAILED_FIX = ("위 줄의 '—' 뒤가 고치는 방법이에요. 더 자세히 보려면 Ubuntu 에서 PROJECT_ID=프로젝트ID "
                      "./deploy/gcp/crawler_job.sh logs 로 실패한 실행의 run.log 끝부분(키·토큰은 가림)을 보세요.")
GCP_HEARTBEAT_FIX = ("Ubuntu 에서 PROJECT_ID=프로젝트ID ./deploy/gcp/crawler_job.sh status 로 Job 실행 기록·스케줄 상태"
                     "(ENABLED/PAUSED)를 보세요. 멈춰 있으면 crawler_job.sh resume, 실행이 실패하면 콘솔 → Cloud Run → 작업 → 로그.")

ComponentId = Literal["fastapi", "database", "redis", "celery", "mcp", "crawler"]


@dataclass
class Verdict:
    """구성 요소 점검 판정(라우터 응답 모델로 바꾸기 전 단계)."""

    status: CheckStatus
    summary: str
    hint: str | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    latency_ms: float | None = None
    checks: list[SubCheck] = field(default_factory=list)


def _ms(started: float) -> float:
    """perf_counter 기준 경과 시간(ms, 소수 첫째 자리)."""
    return round((time.perf_counter() - started) * 1000, 1)


def _display_tz():
    """표시 시간대: 내 PC 는 PC 시간대(None), Cloud Run(K_SERVICE)은 서버가 UTC 라 CRAWL_TIMEZONE(기본 Asia/Seoul)."""
    if not os.getenv("K_SERVICE"):
        return None
    # tzdata 가 없으면 고정 오프셋(UTC+9) — 크롤 스케줄러와 같은 함수(지연 import: 순환 import 방지)
    from app.services.crawl_scheduler import resolve_timezone

    return resolve_timezone(os.getenv("CRAWL_TIMEZONE") or "Asia/Seoul")


def _local_time(iso: str | None) -> str:
    """ISO 시각을 'MM-DD HH:MM' 로(내 PC 는 PC 시간대, GCP 운영은 한국 시각 — 2026-12-17)."""
    if not iso:
        return "시각 모름"
    try:
        stamp = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(_display_tz()).strftime("%m-%d %H:%M")
    except ValueError:
        return str(iso)[:16]


def _source_match(counts: dict[str, Any], items: list[dict[str, Any]] | None = None) -> tuple[CheckStatus, str]:
    """원문 대조 결과(quote_source_checks 상태별 건수) → (상태, 화면 문구).

    - 불일치·확인 못 함이 있으면 주의(사람이 원문을 확인할 대상 — docs/templates/SOURCE_CHECK_SHEET.md)
    - 판본 지정 전(속담·보호 중인 원서 등)은 주의가 아님: 사람이 판본을 정할 대상으로 건수만 보여 줌
    - items 를 주면 확인할 문구 번호를 함께 적음(무엇을 고칠지 바로 알 수 있게)
    - 기록이 없으면 판단하지 않음(off)
    """
    try:
        n = {k: int(v or 0) for k, v in (counts or {}).items()}
        total = sum(n.values())
        if not total:
            return "off", ""
        verified, checked = n.get("verified", 0), total - n.get("no_source", 0)
        rate = f"일치율 {verified}/{checked}({verified * 100 // checked}%)" if checked else "대조할 주소 없음"
        parts = [f"{SOURCE_CHECK_LABELS.get(k, k)} {v}" for k, v in n.items() if v]
        bad = n.get("mismatch", 0) + n.get("unreachable", 0)
        status: CheckStatus = "warn" if bad else "ok"
        named = ", ".join(f"{i.get('quote_id')}({SOURCE_CHECK_LABELS.get(str(i.get('status')), '')})" for i in items or [])
        tail = (f" — 확인할 문구: {named}" if named else " — 불일치·확인 못 함은 사람이 원문을 확인해 주세요") if bad else ""
        return status, f" · {rate} · " + ", ".join(parts) + tail
    except (TypeError, ValueError):
        logger.warning("원문 대조 건수 해석 실패 counts=%s", counts)
        return "warn", " · 원문 대조 건수를 읽지 못했어요"


def _worst(statuses: list[CheckStatus]) -> CheckStatus:
    """세부 결과 중 가장 나쁜 상태(off 는 무시, 모두 off 면 off)."""
    for level in ("error", "warn", "ok"):
        if level in statuses:
            return level  # type: ignore[return-value]
    return "off"


class IntegrationChecker:
    """컨테이너가 들고 있는 실제 연결을 점검합니다."""

    def __init__(self, container: Container) -> None:
        self.c = container
        self.settings = container.settings
        # Cloud Run 이 자동으로 넣는 서비스 이름(컨테이너 런타임 계약) — 있으면 GCP 운영 서버
        self.on_cloud_run = bool(os.getenv("K_SERVICE"))

    def _fix(self, local: str, cloud: str) -> str:
        """같은 문제라도 내 PC 와 GCP 운영 서버의 고치는 방법이 다름."""
        return cloud if self.on_cloud_run else local

    @staticmethod
    def _egress_fix() -> str:
        """GCP 운영에서 기관 서버 연결 시간 초과: 공유 IP 풀이면 egress 명령, 고정 IP 면 기관에 IP 등록 요청."""
        mode = os.getenv("EGRESS_MODE", "").strip().lower()
        ip = os.getenv("EGRESS_IP", "").strip()
        if mode == "static" and re.fullmatch(r"[0-9.]{7,15}", ip or ""):
            return GCP_EGRESS_STATIC_FIX.format(ip=ip)
        return GCP_EGRESS_FIX

    async def run(self, probe_openapi: bool = True) -> IntegrationReport:
        """전체 점검을 실행합니다.

        Args:
            probe_openapi: True 면 Open API 를 소스마다 1건씩 실제로 호출합니다.

        Returns:
            IntegrationReport.
        """
        started = time.perf_counter()
        overall: Literal["ok", "warn", "error"] = "error"
        try:
            # 빠른 점검을 먼저 끝내야 응답 시간(ms)이 다른 점검 준비에 섞여 부풀지 않습니다.
            quick = await asyncio.gather(
                self._component("fastapi", "FastAPI 웹서버", self.check_fastapi),
                self._component("database", "MySQL 데이터베이스", self.check_database),
                self._component("redis", "Redis 세션 저장소", self.check_redis),
            )
            # 오래 걸리는 점검(워커 PING 1.5초, MCP 서버 실행, Open API 호출)은 동시에 돌립니다.
            celery, mcp, crawler, keys = await asyncio.gather(
                self._component("celery", "Celery 작업 워커", self.check_celery),
                self._component("mcp", "MCP 서버", self.check_mcp),
                self._component("crawler", "웹크롤러(Selenium·BS4)", self.check_crawler),
                self.check_openapi(probe_openapi),
            )
            components = [*quick, celery, mcp, crawler]
            counts = Counter({"ok": 0, "warn": 0, "error": 0, "off": 0})
            counts.update([c.status for c in components] + [k.status for k in keys])
            overall = "error" if counts["error"] else "warn" if counts["warn"] else "ok"
            return IntegrationReport(overall=overall, checked_at=datetime.now(timezone.utc), duration_ms=_ms(started),
                                     openapi_probed=probe_openapi, counts=dict(counts), components=components,
                                     openapi=keys)
        finally:
            logger.info("연동 상태 점검 완료 overall=%s probe=%s duration_ms=%.0f", overall, probe_openapi, _ms(started))

    async def _component(self, cid: ComponentId, name: str, check: Callable[[], Awaitable[Verdict]]) -> ComponentCheck:
        """템플릿 메서드: 시간 제한·예외를 처리하고 판정을 응답 모델로 바꿉니다."""
        limit = self.settings.mcp_check_timeout_s + 10 if cid == "mcp" else COMPONENT_TIMEOUT_S.get(cid, 5.0)
        try:
            verdict = await asyncio.wait_for(check(), timeout=limit)
        except asyncio.TimeoutError:
            verdict = Verdict("error", f"{limit:.0f}초 안에 점검이 끝나지 않았어요.", "해당 서버가 멈춰 있지 않은지 확인하세요.")
        except Exception:
            logger.exception("연동 점검 실패 component=%s", cid)
            verdict = Verdict("error", "점검하다가 오류가 났어요.", "FastAPI 터미널 로그에서 '연동 점검 실패'를 찾아보세요.")
        return ComponentCheck(id=cid, name=name, status=verdict.status, summary=verdict.summary, hint=verdict.hint,
                              latency_ms=verdict.latency_ms, facts=verdict.facts, checks=verdict.checks)

    # ── FastAPI·MySQL ───────────────────────────────────────────
    async def check_fastapi(self) -> Verdict:
        """FastAPI 자체: 이 응답이 왔다는 것 자체가 연결 성공. 추천에 필요한 문장 인덱스를 함께 봅니다."""
        quotes = self.c.quotes
        servable = len(quotes.retriever.store.ids)
        facts = {"version": self.settings.app_version, "env": self.settings.env, "llm_engine": quotes.llm.name,
                 "quotes_servable": servable}
        if servable == 0:
            return Verdict("error", "응답은 하지만 추천할 수 있는 문장이 0개예요.",
                           "backend/data/quotes/quotes.json 과 backend/data/index 폴더가 있는지 확인하세요.", facts)
        return Verdict("ok", f"응답하고 있어요. 추천할 수 있는 문장 {servable}개, 추천 엔진 {quotes.llm.name}.", None, facts)

    async def check_database(self) -> Verdict:
        """MySQL: 시작할 때 고른 저장소 종류 + 지금 SELECT 1 이 되는지."""
        store, s = self.c.store, self.settings
        if store.backend == "mysql":
            facts = {"backend": "mysql", "database": s.mysql_database}
            pool = getattr(store, "pool", None)
            started = time.perf_counter()
            ok = pool is not None and await asyncio.to_thread(pool.ping)
            if ok:
                return Verdict("ok", f"MySQL '{s.mysql_database}' 데이터베이스가 응답해요.", None, facts, _ms(started))
            return Verdict("error", "FastAPI가 켜질 때는 연결됐지만 지금은 MySQL이 응답하지 않아요.",
                           "MySQL 서버(서비스)가 켜져 있는지 확인하세요.", facts, _ms(started))
        facts = {"backend": store.backend}
        if not s.use_mysql:
            return Verdict("off", "USE_MYSQL=false 라 메모리 저장소를 쓰고 있어요. FastAPI를 다시 켜면 기록이 사라져요.",
                           "MySQL을 쓰려면 .env 에서 USE_MYSQL=true 로 바꾸고 FastAPI를 다시 시작하세요.", facts)
        return Verdict("error", "FastAPI가 켜질 때 MySQL에 연결하지 못해 메모리 저장소로 실행 중이에요. "
                                "다시 켜면 기록이 사라지고 Celery도 쓸 수 없어요.",
                       "MySQL을 켜고 .env 의 MYSQL_HOST·MYSQL_PORT·MYSQL_USER·MYSQL_PASSWORD·MYSQL_DATABASE 를 "
                       "확인한 뒤 FastAPI를 다시 시작하세요.", facts)

    # ── Redis ────────────────────────────────────────────────────
    async def ping_redis(self, url: str | None) -> infra_probe.PingResult:
        """스레드에서 동기 PING(테스트에서 바꿔 끼울 수 있게 메서드로 둡니다)."""
        return await asyncio.to_thread(infra_probe.redis_ping, url)

    @staticmethod
    def _redis_fix(ping: infra_probe.PingResult, env_name: str) -> str:
        """PING 실패 종류별 고치는 방법."""
        if ping.kind == "refused":
            return ("Redis 를 켜세요: Ubuntu 터미널에서 docker start aidul-redis "
                    "(처음이면 docker run -d --name aidul-redis -p 6379:6379 redis:7).")
        if ping.kind == "dns":
            return f".env 의 {env_name} 호스트를 127.0.0.1 로 바꾸세요(redis 같은 Docker 내부 이름은 Windows에서 안 보여요)."
        if ping.kind == "auth":
            return f".env 의 {env_name} 에 비밀번호를 넣거나(redis://:비밀번호@127.0.0.1:6379/0) Redis 설정과 맞추세요."
        if ping.kind == "timeout":
            return "Docker Desktop 이 켜져 있는지, 방화벽이 6379 포트를 막지 않는지 확인하세요."
        return f".env 의 {env_name} 형식(redis://127.0.0.1:6379/0)을 확인하세요."

    async def check_redis(self) -> Verdict:
        """Redis: 그림 놀이 세션 저장소가 Redis 인지, 지금 PING 이 되는지."""
        sessions, s = self.c.sessions, self.settings
        facts: dict[str, Any] = {"backend": sessions.backend}
        if sessions.backend == "redis":
            started = time.perf_counter()
            if await sessions.ping():
                return Verdict("ok", "Redis가 응답해요. 그림 놀이 세션을 Redis에 잠시 보관해요.", None, facts, _ms(started))
            ping = await self.ping_redis(s.redis_url)
            return Verdict("error", f"FastAPI가 켜질 때는 연결됐지만 지금은 Redis가 응답하지 않아요({ping.reason})",
                           self._redis_fix(ping, "REDIS_URL"), {**facts, "target": ping.target})
        if not s.redis_url or s.env == "test":
            return Verdict("off", "REDIS_URL 이 비어 있어 그림 놀이 세션을 FastAPI 메모리에 보관해요.",
                           "Redis를 쓰려면 .env 에 REDIS_URL=redis://127.0.0.1:6379/0 을 넣고 FastAPI를 다시 시작하세요.", facts)
        ping = await self.ping_redis(s.redis_url)
        facts["target"] = ping.target
        if ping.ok:
            return Verdict("warn", "지금은 Redis가 켜져 있지만, FastAPI가 Redis보다 먼저 켜져서 세션을 메모리에 보관하고 있어요.",
                           "FastAPI만 다시 시작하면 Redis를 써요.", facts, ping.latency_ms)
        return Verdict("error", f"REDIS_URL({ping.target})에 연결할 수 없어 세션을 메모리에 보관하고 있어요. {ping.reason}",
                       self._redis_fix(ping, "REDIS_URL"), facts)

    # ── Celery ───────────────────────────────────────────────────
    async def celery_probe(self) -> infra_probe.CeleryProbe:
        """스레드에서 브로커 PING + 워커 PING(테스트에서 바꿔 끼울 수 있게 메서드로 둡니다)."""
        return await asyncio.to_thread(infra_probe.celery_probe)

    async def check_celery(self) -> Verdict:
        """Celery: 워커가 보는 것과 같은 브로커로 PING 하고, 워커 수에 따라 실행기를 바로 전환합니다."""
        s, jobs = self.settings, self.c.jobs
        cmd = infra_probe.worker_command()
        facts: dict[str, Any] = {"runner": jobs.name, "worker_command": cmd}
        if s.job_runner == "background":
            return Verdict("off", "JOB_RUNNER=background 라 카드 이미지 작업을 FastAPI 안에서 처리해요.",
                           self._fix("Celery를 쓰려면 .env 에서 JOB_RUNNER=auto 로 바꾸고 FastAPI를 다시 시작하세요.",
                                     "예전 deploy.sh 로 배포됐어요(운영 서버는 .env 를 읽지 않음). " + GCP_REDEPLOY_FIX
                                     + " 같은 컨테이너에 Celery 워커가 켜져요."), facts)
        if not (s.job_runner == "celery" or s.celery_broker_url):
            return Verdict("off", "CELERY_BROKER_URL 이 비어 있어 카드 이미지 작업을 FastAPI 안에서 처리해요.",
                           self._fix("Celery를 쓰려면 .env 에 CELERY_BROKER_URL=redis://127.0.0.1:6379/1 을 넣고 "
                                     "FastAPI를 다시 시작하세요.", GCP_REDEPLOY_FIX),
                           facts)
        probe = await self.celery_probe()
        broker = probe.broker
        checks: list[SubCheck] = []
        facts["broker"] = probe.broker_url_target
        if broker is not None and not broker.ok:
            checks.append(SubCheck(label=f"브로커 Redis {probe.broker_url_target}", status="error", summary=broker.reason))
            checks.append(SubCheck(label="워커", status="off", summary="브로커에 연결되지 않아 확인하지 못했어요."))
            if hasattr(jobs, "observe_workers"):
                jobs.observe_workers(0)
            return Verdict("error", f"Celery 브로커(Redis {probe.broker_url_target})에 연결할 수 없어요. {broker.reason}",
                           self._fix(self._redis_fix(broker, "CELERY_BROKER_URL"),
                                     "Memorystore(Redis) 인스턴스와 서버리스 VPC 커넥터가 켜져 있는지 콘솔에서 확인하세요."),
                           facts, checks=checks)
        if broker is not None:
            ipv4 = " localhost 대신 127.0.0.1 로만 연결돼요." if broker.via_ipv4 else ""
            checks.append(SubCheck(label=f"브로커 Redis {probe.broker_url_target}",
                                   status="warn" if broker.via_ipv4 else "ok",
                                   summary=f"응답 {broker.latency_ms:.0f}ms.{ipv4}" if broker.latency_ms is not None
                                   else f"응답해요.{ipv4}"))
        workers = probe.workers
        facts["workers"] = len(workers)
        switched = jobs.observe_workers(len(workers)) if hasattr(jobs, "observe_workers") else False
        facts["runner"] = jobs.name
        if workers:
            names = ", ".join(workers[:3]) + (" 외" if len(workers) > 3 else "")
            checks.append(SubCheck(label="워커", status="ok", summary=f"{len(workers)}개 응답 ({names})"))
        else:
            reason = probe.worker_error or "1.5초 동안 응답한 워커가 없어요."
            checks.append(SubCheck(label="워커", status="error", summary=reason))
        if self.c.store.backend != "mysql":
            checks.append(SubCheck(label="작업 실행기", status="warn", summary="MySQL 이 없어 FastAPI 안에서 처리해요."))
            return Verdict("warn", "Celery는 MySQL 저장소일 때만 써요. 지금은 MySQL이 연결되지 않아 FastAPI 안에서 처리해요.",
                           "MySQL을 먼저 연결한 뒤 FastAPI를 다시 시작하세요.", facts, checks=checks)
        if not hasattr(jobs, "observe_workers") and workers:
            checks.append(SubCheck(label="작업 실행기", status="warn", summary="FastAPI 안(BackgroundTasks)"))
            return Verdict("warn", f"워커 {len(workers)}개는 켜져 있지만 FastAPI 안에서 처리하고 있어요.",
                           "FastAPI를 다시 시작하세요.", facts, checks=checks)
        if workers:
            note = " 방금 Celery로 전환했어요." if switched else ""
            checks.append(SubCheck(label="작업 실행기", status="ok", summary="Celery 워커"))
            hint = ("Windows 는 localhost 를 IPv6(::1)로 먼저 찾아 느려질 수 있어요. .env 의 CELERY_BROKER_URL 을 "
                    "127.0.0.1 로 바꾸세요." if broker is not None and broker.via_ipv4 else None)
            return Verdict("warn" if hint else "ok",
                           f"워커 {len(workers)}개가 응답해요. 카드 이미지 작업을 워커가 처리해요.{note}", hint, facts,
                           checks=checks)
        checks.append(SubCheck(label="작업 실행기", status="warn", summary="워커가 없어 FastAPI 안에서 처리 중"))
        cloud_fix = ("같은 컨테이너의 워커가 아직 켜지는 중일 수 있어요(웹이 준비된 뒤 몇 초). 1분 뒤 다시 점검하고, 계속되면 "
                     "Ubuntu 에서 ./deploy/gcp/deploy.sh logs 로 'Celery 워커' 줄을 확인하세요."
                     if os.getenv("RUN_CELERY_WORKER", "").lower() in {"1", "true", "yes", "on"} else GCP_REDEPLOY_FIX)
        return Verdict("error", "브로커는 연결되지만 Celery 워커가 응답하지 않아요. 지금은 카드 이미지 작업을 FastAPI 안에서 처리해요.",
                       self._fix(f"backend 폴더에서 워커를 켜세요(켜지면 FastAPI 재시작 없이 자동 전환): {cmd}", cloud_fix),
                       facts, checks=checks)

    # ── MCP 서버 ─────────────────────────────────────────────────
    async def mcp_stdio_check(self, mcp_settings: Any) -> dict[str, Any]:
        """``python -m app.mcp_server.server`` 를 stdio 로 잠깐 띄워 initialize → tools/list → openapi_sources 호출.

        openapi_sources 도구는 MCP 서버가 FastAPI 를 서비스 키로 부르므로 'MCP → FastAPI' 왕복까지 확인됩니다.
        """
        from mcp import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        params = StdioServerParameters(
            command=sys.executable, args=["-m", "app.mcp_server.server", "--transport", "stdio"], cwd=str(BACKEND_DIR),
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        out: dict[str, Any] = {"ok": False, "tools": 0, "backend_ok": False, "error": "", "kind": ""}
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errlog:

            async def _session() -> None:
                async with stdio_client(params, errlog=errlog) as (read, write), ClientSession(read, write) as session:
                    await session.initialize()
                    out["tools"] = len((await session.list_tools()).tools)
                    out["ok"] = True
                    result = await session.call_tool("openapi_sources", {})
                    text = " ".join(getattr(part, "text", "") for part in result.content)
                    if getattr(result, "is_error", getattr(result, "isError", False)):
                        found = re.search(r"\[(\w+)\]", text)
                        code = found.group(1) if found else ""
                        out["kind"] = ("auth" if "API 키" in text or code in {"HTTP_401", "HTTP_403", "UNAUTHORIZED",
                                                                               "FORBIDDEN", "AUTH_REQUIRED"}
                                       else "unreachable" if code == "BACKEND_UNAVAILABLE" else "error")
                        out["error"] = re.sub(r"^.*?\[", "[", text)[:160]
                    else:
                        out["backend_ok"] = True

            try:
                await asyncio.wait_for(_session(), timeout=self.settings.mcp_check_timeout_s)
            except asyncio.TimeoutError:
                out.update(kind="timeout", error=f"{self.settings.mcp_check_timeout_s:.0f}초 안에 응답이 없어요.")
            except Exception as exc:  # noqa: BLE001 — 실행 실패 원인은 MCP 서버 stderr 마지막 줄로 알려 줍니다
                out.update(kind="spawn", error=type(exc).__name__)
            errlog.seek(0)
            lines = [ln.strip() for ln in errlog.read().splitlines() if ln.strip()]
            tail = next((ln for ln in reversed(lines) if "Error" in ln or "error" in ln), lines[-1] if lines else "")
            if not out["ok"] and tail:
                out["error"] = f"{out['error']} — {tail[-140:]}".strip(" —")
        return out

    async def mcp_http_check(self, mcp_settings: Any) -> dict[str, Any]:
        """streamable-http 모드 서버(기본 127.0.0.1:8765/mcp)가 켜져 있으면 initialize → tools/list."""
        out: dict[str, Any] = {"running": False, "ok": False, "tools": 0, "error": "", "url": mcp_settings.http_url}
        host = mcp_settings.host if mcp_settings.host not in {"0.0.0.0", "::", ""} else "127.0.0.1"  # nosec B104
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, mcp_settings.port), timeout=1.5)
            writer.close()
            out["running"] = True
        except (OSError, asyncio.TimeoutError):
            return out
        from mcp import ClientSession
        from mcp.client.streamable_http import (
            create_mcp_http_client,
            streamable_http_client,
        )

        tokens = mcp_settings.token_list()
        headers = {"Authorization": f"Bearer {tokens[0]}"} if tokens else None

        async def _session() -> None:
            async with create_mcp_http_client(headers=headers) as http_client, \
                    streamable_http_client(mcp_settings.http_url, http_client=http_client) as streams, \
                    ClientSession(streams[0], streams[1]) as session:
                await session.initialize()
                out["tools"] = len((await session.list_tools()).tools)
                out["ok"] = True

        try:
            await asyncio.wait_for(_session(), timeout=10)
        except asyncio.TimeoutError:
            out["error"] = "10초 안에 응답이 없어요."
        except Exception as exc:  # noqa: BLE001 — anyio ExceptionGroup 포함
            text = repr(exc)
            out["error"] = ("Bearer 토큰이 맞지 않아요(401)." if "401" in text else
                            "이 주소에 MCP 서버가 아닌 다른 프로그램이 떠 있어요." if "404" in text else
                            f"{type(exc).__name__}")
        return out

    async def check_mcp(self) -> Verdict:
        """MCP 서버: ①FastAPI 를 부를 서비스 키 ②stdio 실행 점검 ③HTTP 모드 서버 응답."""
        from app.mcp_server.config import MCPSettings, env_source

        ms = MCPSettings()
        key = ms.api_key.get_secret_value()
        key_name = env_source("api_key") or "AIDUL_MCP_API_KEY"
        facts: dict[str, Any] = {"api_base_url": ms.api_base_url, "key_env": key_name, "http_url": ms.http_url}
        checks: list[SubCheck] = []
        key_ok = bool(key) and key in self.settings.api_keys_set
        # 끝 줄바꿈·공백(2026-12-17 오후): FastAPI 는 API_KEYS 의 공백을 지우고 비교하지만 MCP 는 키를 그대로 HTTP 헤더에 넣어
        # 'Illegal header value' → [BACKEND_UNAVAILABLE]. 글자는 같은데 끝에 줄바꿈이 붙은 경우를 따로 알려 줌(값은 출력 안 함)
        key_padded = bool(key) and not key_ok and key != key.strip() and key.strip() in self.settings.api_keys_set
        facts["key_padded"] = key_padded
        checks.append(SubCheck(label=f"서비스 키 {key_name}", status="ok" if key_ok else "error",
                               summary="FastAPI 의 API_KEYS 에 있는 키예요." if key_ok else
                               "비어 있어요." if not key else
                               "API_KEYS 와 글자는 같지만 끝에 줄바꿈·공백이 붙어 있어요(HTTP 헤더에 넣을 수 없음)."
                               if key_padded else "FastAPI 의 API_KEYS 에 없는 값이에요."))
        stdio: dict[str, Any] | None = None
        if self.settings.mcp_check_enabled:
            stdio = await self.mcp_stdio_check(ms)
            if stdio["ok"] and stdio["backend_ok"]:
                checks.append(SubCheck(label="stdio 실행 점검", status="ok",
                                       summary=f"도구 {stdio['tools']}개, FastAPI 왕복 성공"))
            elif stdio["ok"]:
                checks.append(SubCheck(label="stdio 실행 점검", status="error",
                                       summary=f"도구 {stdio['tools']}개는 보이지만 FastAPI 호출 실패: {stdio['error']}"))
            else:
                checks.append(SubCheck(label="stdio 실행 점검", status="error", summary=f"실행 실패: {stdio['error']}"))
        else:
            checks.append(SubCheck(label="stdio 실행 점검", status="off",
                                   summary=self._fix("개발 환경에서만 해요(MCP_CHECK=true 로 켤 수 있어요).",
                                                     "꺼져 있어요 — 새 deploy.sh 로 배포하면 컨테이너 안에서 점검해요.")))
        http = await self.mcp_http_check(ms)
        if not http["running"]:
            checks.append(SubCheck(label=f"HTTP 모드 {ms.http_url}", status="off",
                                   summary=self._fix("켜져 있지 않아요(Claude Desktop 은 stdio 라 없어도 돼요).",
                                                     "운영 서버에서는 켜지 않아요(Claude Desktop 은 내 PC 에서 stdio 로 "
                                                     "이 서버 주소를 불러요).")))
        elif http["ok"]:
            checks.append(SubCheck(label=f"HTTP 모드 {ms.http_url}", status="ok", summary=f"도구 {http['tools']}개 응답"))
        else:
            checks.append(SubCheck(label=f"HTTP 모드 {ms.http_url}", status="error", summary=http["error"]))
        facts.update(stdio_tools=(stdio or {}).get("tools"), http_running=http["running"], http_tools=http["tools"])

        status = _worst([c.status for c in checks])
        if key_padded:
            return Verdict("error", f"MCP 서비스 키({key_name}) 끝에 줄바꿈·공백이 붙어 있어요. 헤더에 넣을 수 없어 "
                                    "MCP → FastAPI 호출이 [BACKEND_UNAVAILABLE] 로 실패해요.",
                           self._fix(f"backend/.env 의 {key_name}·API_KEYS 값 끝의 공백·줄바꿈을 지우고 FastAPI를 다시 시작하세요.",
                                     "운영 서버의 API_KEYS 시크릿 값 끝에 줄바꿈이 있어요(예전 setup 의 openssl 출력). Ubuntu 에서 "
                                     "새 deploy.sh 로 ./deploy/gcp/deploy.sh deploy 하면 줄바꿈을 지운 새 버전을 넣고(키 값은 그대로) "
                                     "다시 배포해요."),
                           facts, checks=checks)
        if not key_ok:
            return Verdict("error", f"MCP 서버가 FastAPI 를 부를 때 쓰는 키({key_name})가 "
                                    f"{'비어 있어요' if not key else 'API_KEYS 에 없어요'}. MCP 도구가 모두 실패해요.",
                           self._fix(f"backend/.env 에서 {key_name} 값을 API_KEYS 의 값 중 하나와 똑같이 맞추세요.",
                                     "운영 서버는 backend/.env 를 읽지 않아요. 새 deploy.sh 로 ./deploy/gcp/deploy.sh deploy 하면 "
                                     "API_KEYS 시크릿(키 1개)을 MCP 서비스 키로도 연결해요. API_KEYS 에 키가 여러 개면 "
                                     "콘솔 → Cloud Run → 변수 및 보안 비밀에서 이 키를 그중 하나로 연결하세요."),
                           facts, checks=checks)
        if stdio and not stdio["backend_ok"]:
            fix = (f"{key_name} 를 API_KEYS 값과 같게 맞추세요." if stdio["kind"] == "auth" else
                   f"MCP 서버가 FastAPI({ms.api_base_url})에 연결하지 못했어요. AIDUL_MCP_API_BASE_URL 을 확인하세요."
                   + (" 운영 서버는 http://127.0.0.1:8080, ALLOWED_HOSTS 에 127.0.0.1 이 있어야 해요(새 deploy.sh 가 넣음)."
                      if self.on_cloud_run else "")
                   if stdio["kind"] == "unreachable" else
                   self._fix("backend 폴더에서 python -m app.mcp_server.server 를 직접 실행해 오류 메시지를 확인하세요.",
                             "Ubuntu 에서 ./deploy/gcp/deploy.sh logs 로 MCP 서버 오류 줄을 확인하세요."))
            return Verdict("error", "MCP 서버 실행 점검에 실패했어요.", fix, facts, checks=checks)
        if status == "error":
            return Verdict("error", "HTTP 모드 MCP 서버가 응답하지 않아요.",
                           "AIDUL_MCP_ACCESS_TOKENS 의 첫 토큰으로 접속해요. 서버와 같은 .env 를 쓰는지 확인하세요.", facts,
                           checks=checks)
        if stdio and http["ok"]:
            summary = f"stdio·HTTP 모드 모두 정상이에요. 도구 {stdio['tools']}개, MCP → FastAPI 왕복 성공."
        elif stdio:
            summary = f"stdio 실행 점검 통과: 도구 {stdio['tools']}개, MCP → FastAPI 왕복 성공."
        elif http["ok"]:
            summary = f"HTTP 모드 서버가 응답해요. 도구 {http['tools']}개."
        else:
            return Verdict("off", "점검할 MCP 서버가 없어요(stdio 점검 꺼짐, HTTP 모드 꺼짐).",
                           self._fix("python -m app.mcp_server.server --transport streamable-http --port 8765 로 켜면 점검돼요.",
                                     GCP_REDEPLOY_FIX + " 컨테이너 안에서 MCP 서버를 잠깐 띄워 FastAPI 왕복까지 점검해요."),
                           facts, checks=checks)
        return Verdict(status, summary, None, facts, checks=checks)

    # ── 웹크롤러 ─────────────────────────────────────────────────
    async def crawler_schedule(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """자동 수집 스케줄러 상태(이 서버 프로세스)와 DB 의 최근 자동 실행 요약."""
        scheduler = getattr(self.c, "crawler", None)
        if scheduler is None:
            return None, None
        snap = scheduler.snapshot()
        try:
            # 이 서버의 스케줄러가 꺼져 있어도(MySQL 이면) DB 기록은 읽음 — Cloud Run Job 등 다른 곳의 자동 수집 결과
            return snap, await scheduler.overview()
        except Exception:  # noqa: BLE001 — 표 없음(스키마 적용 전) 등: 스케줄러 줄만 경고
            logger.warning("자동 수집 기록 조회 실패", exc_info=True)
            return snap, {"error": "자동 수집 기록(crawl_runs)을 읽지 못했어요."}

    @staticmethod
    def _schedule_checks(snap: dict[str, Any] | None, ov: dict[str, Any] | None) -> list[SubCheck]:
        """「자동 수집 스케줄러」·「최근 자동 수집」·「최근 자동 원문 대조」 세부 줄."""
        label = "자동 수집 스케줄러"
        if not snap:
            return [SubCheck(label=label, status="off", summary="스케줄러를 만들지 않았어요(서버 시작 로그 확인).")]
        ov = ov or {}
        if not snap["enabled"]:
            off = [SubCheck(label=f"{label}(이 서버)", status="off", summary=f"꺼짐 — {snap['reason']}")]
            if ov.get("last_crawl") or ov.get("last_verify") or ov.get("last_discover") or ov.get("running"):
                return off + IntegrationChecker._recent_runs(snap, ov)  # 다른 곳(Cloud Run Job 등)이 수집한 기록
            return off
        running = ov.get("running") or snap.get("running")
        parts = [f"켜짐 · {snap['window']}"]
        if running:
            what = AUTO_TASK_LABELS.get(str(running.get("task")), "원문 대조")
            started = running.get("started_at_utc") or running.get("started_at")
            parts.append(f"지금 자동 {what} 중({_local_time(started)} 시작)")
        elif snap.get("next_slot"):
            parts.append(f"다음 확인 {_local_time(snap['next_slot'])}")
        last = snap.get("last_tick") or {}
        if not running and last.get("status") == "idle" and last.get("reason"):
            # 2026-12-18: '쉼'의 이유(예: 최근 7일 새 글이 기준 이상이라 작품 찾기 쉼)를 화면에 — 멈춘 것처럼 보이지 않게
            parts.append(f"마지막 확인 {_local_time(last.get('at'))} 쉼 — {str(last['reason'])[:160]}")
        if snap.get("fixtures"):
            parts.append("오프라인 재현(고정 HTML)")
        if not snap["loop_alive"]:
            status: CheckStatus = "error"
            parts = ["스케줄러가 멈췄어요. FastAPI 터미널 로그에서 '자동 수집'을 찾아보고 서버를 다시 켜세요."]
        elif snap.get("error") or ov.get("error"):
            status = "warn"
            parts.append(str(snap.get("error") or ov.get("error")))
        else:
            status = "ok"
        return [SubCheck(label=label, status=status, summary=" · ".join(parts)),
                *IntegrationChecker._recent_runs(snap, ov)]

    @staticmethod
    def _recent_runs(snap: dict[str, Any], ov: dict[str, Any]) -> list[SubCheck]:
        """「최근 자동 수집」·「최근 자동 원문 대조」 줄(DB crawl_runs 기준 — 어느 서버·작업이 실행했든 같음)."""
        checks: list[SubCheck] = []
        running = ov.get("running")
        if running and not snap.get("enabled"):
            what = AUTO_TASK_LABELS.get(str(running.get("task")), "원문 대조")
            checks.append(SubCheck(label="지금 실행 중", status="ok",
                                   summary=f"자동 {what} 중({_local_time(running.get('started_at_utc'))} 시작"
                                           f" · {running.get('host') or '다른 서버'})"))
        sources = ov.get("sources") or {}
        total = snap.get("sources") or sources.get("tracked", 0)
        last = ov.get("last_crawl")
        if last:
            src_text = (f" · 소스 {sources.get('ok', 0)}/{total}곳 최근 성공"
                        + (f", 실패 중 {sources['failing']}곳" if sources.get("failing") else "")) if sources else ""
            when = _local_time(last.get("finished_at_utc") or last.get("started_at_utc"))
            checks.append(SubCheck(label="최근 자동 수집", status=AUTO_RUN_STATUS.get(str(last.get("status")), "warn"),
                                   summary=f"{when} · {last.get('message') or last.get('status')}{src_text}"))
        else:
            checks.append(SubCheck(label="최근 자동 수집", status="off",
                                   summary="아직 자동 수집 기록이 없어요. 다음 확인 시각에 수집할 소스부터 시작해요."))
        last_v = ov.get("last_verify")
        counts = ov.get("checks") or {}
        match_status, db_text = _source_match(counts, ov.get("check_items"))
        if last_v:
            when = _local_time(last_v.get("finished_at_utc") or last_v.get("started_at_utc"))
            # E2E 2차 F-02: 일치 0건인데 '정상' — 작업이 돌았는지(실행 상태)와 얼마나 일치했는지(대조 결과)를 함께 봄
            run_status = AUTO_RUN_STATUS.get(str(last_v.get("status")), "warn")
            checks.append(SubCheck(label="최근 자동 원문 대조", status=_worst([run_status, match_status]),
                                   summary=f"{when} · {last_v.get('message') or last_v.get('status')}{db_text}"))
        else:
            checks.append(SubCheck(label="최근 자동 원문 대조", status=match_status,
                                   summary="아직 기록이 없어요. 수집할 소스를 다 돈 뒤 하루 한 번 실행해요." + db_text))
        last_d = ov.get("last_discover")
        pages = ov.get("pages") or {}
        page_text = (f" · 게시판 수집 완료 {pages.get('collected', 0)}쪽, 대기열 {pages.get('queued', 0)}쪽"
                     + (f", 실패 {pages['failed']}쪽" if pages.get("failed") else "")) if pages else ""
        if last_d:
            when = _local_time(last_d.get("finished_at_utc") or last_d.get("started_at_utc"))
            checks.append(SubCheck(label="최근 자동 작품 찾기",
                                   status=AUTO_RUN_STATUS.get(str(last_d.get("status")), "warn"),
                                   summary=f"{when} · {last_d.get('message') or last_d.get('status')}{page_text}"))
        elif snap.get("discovery") or pages:
            checks.append(SubCheck(label="최근 자동 작품 찾기", status="off",
                                   summary="아직 기록이 없어요. 수집 대기열이 비면 하룻밤에 한 번 새 작품을 찾아요"
                                           "(최근 며칠 새 글이 많으면 검토 속도에 맞춰 쉼 — 이유는 '마지막 자동 확인' 줄)."
                                           + page_text))
        return checks

    def _job_status_path(self) -> Path:
        """수집 전용 Job 이 같은 버킷(/app/reports)에 남기는 실행 기록 파일."""
        return Path(os.environ.get("CRAWLER_STATUS_PATH") or Path(self.settings.reports_dir) / "crawler_status.json")

    def _read_job_status(self) -> dict[str, Any]:
        """Job 의 실행 기록(JSON) — 없거나 깨졌으면 빈 dict(수집기 패키지 없이 읽음)."""
        path = self._job_status_path()
        try:
            if not path.is_file():
                return {}
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            logger.warning("수집 작업 실행 기록을 읽지 못했어요: %s", path.name)
            return {}
        finally:
            logger.debug("수집 작업 실행 기록 확인: %s", path.name)

    @staticmethod
    def _job_record_checks(record: dict[str, Any]) -> list[SubCheck]:
        """Job 의 마지막 run_crawl·verify_sources 기록 → 「BeautifulSoup4·Selenium(수집 작업)」 줄."""
        checks: list[SubCheck] = []
        run = record.get("run_crawl") or {}
        if run:
            fetchers = run.get("fetchers") or {}
            sel = fetchers.get("selenium") or {}
            static = fetchers.get("static") or {}
            src = run.get("sources") or {}
            when = _local_time(run.get("finished_at"))
            if not run.get("ok"):
                checks.append(SubCheck(label="마지막 수집(수집 작업)", status="error", summary=f"{when} 실패: {run.get('error')}"))
            else:
                checks.append(SubCheck(label="마지막 수집(수집 작업)", status="ok" if src.get("ok", 0) else "warn",
                                       summary=f"{when} · 후보 {run.get('candidates', 0)}건 · 소스 "
                                               f"{src.get('ok', 0)}/{src.get('attempted', 0)} 성공"))
            if sel.get("failed"):
                checks.append(SubCheck(label="Selenium(수집 작업의 헤드리스 크롬)", status="error",
                                       summary=f"마지막 실행 실패: {sel.get('error')}"))
            elif sel.get("pages"):
                checks.append(SubCheck(label="Selenium(수집 작업의 헤드리스 크롬)", status="ok",
                                       summary=f"{sel['pages']}쪽 수집"))
            else:
                checks.append(SubCheck(label="Selenium(수집 작업의 헤드리스 크롬)", status="off",
                                       summary="이번 수집에는 크롬이 필요한 소스가 없었어요."))
            checks.append(SubCheck(label="BeautifulSoup4(수집 작업)", status="ok" if run.get("ok") else "warn",
                                   summary=f"정적 {static.get('pages', 0)}쪽 · 본문 추출 후보 {run.get('candidates', 0)}건"))
        verify = record.get("verify_sources") or {}
        if verify:
            summ = verify.get("summary") or {}
            text = ", ".join(f"{k} {v}" for k, v in summ.items()) or "0건"
            checks.append(SubCheck(label="원문 대조(수집 작업)", status="ok" if verify.get("ok") else "error",
                                   summary=f"{_local_time(verify.get('finished_at'))} · {text}" if verify.get("ok")
                                   else f"실패: {verify.get('error')}"))
        return checks

    def _crawl_window(self) -> Any:
        """자동 수집 시간대(설정 CRAWL_WINDOW_*·CRAWL_TIMEZONE — Job 과 같은 기본값). 설정이 틀리면 None."""
        from app.services.crawl_scheduler import (
            CrawlWindow,
            parse_hhmm,
            resolve_timezone,
        )

        s = self.settings
        try:
            return CrawlWindow(resolve_timezone(s.crawl_timezone), parse_hhmm(s.crawl_window_start),
                               parse_hhmm(s.crawl_window_end), timedelta(minutes=max(int(s.crawl_interval_minutes), 1)))
        except (ValueError, TypeError):
            logger.warning("자동 수집 시간대 설정을 읽지 못했어요 — 마지막 확인 시각 점검을 건너뜁니다")
            return None

    def _heartbeat_check(self, tick: dict[str, Any] | None, *, watch: bool,
                         now: datetime | None = None) -> SubCheck:
        """「마지막 자동 확인」 줄: crawler.auto_run 이 칸마다 남긴 '언제·무엇을·왜'(2026-12-18).

        Args:
            tick: crawler_status.json 의 auto_run 구역(없으면 None).
            watch: True 면 기록이 오래됐을 때 경고(운영 Cloud Scheduler → Job). 내 PC 는 절전·종료가 흔해 경고하지 않음.
            now: 지금(테스트용).
        """
        label = "마지막 자동 확인(Cloud Scheduler → Job)" if watch else "마지막 자동 확인(crawler.auto_run)"
        if not tick or not tick.get("at"):
            return SubCheck(label=label, status="off",
                            summary=("아직 기록이 없어요 — 새 수집 이미지로 ./deploy/gcp/deploy.sh crawler 를 하면 "
                                     "10분마다 '언제·무엇을·왜'가 여기에 남아요." if watch else "아직 기록이 없어요."))
        try:
            at = datetime.fromisoformat(str(tick["at"]).replace("Z", "+00:00"))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
        except ValueError:
            return SubCheck(label=label, status="warn", summary="기록 시각을 읽지 못했어요.")
        raw = str(tick.get("status") or "")
        status: CheckStatus = TICK_STATUS.get(raw, "warn")
        task = str(tick.get("task") or "")
        what = TICK_TASK_LABELS.get("idle" if raw == "idle" else task, task or "확인")
        if raw not in {"idle", "done"}:
            what = f"{what} {TICK_STATUS_LABELS.get(raw, raw)}".strip()
        why = str(tick.get("reason") or tick.get("message") or "")[:220]
        if raw != "idle" and tick.get("message"):
            # 완료·실패는 '결과'가 이유(2026-12-18 오후): 실패인데 계획 이유('대기열이 비어 새 작품을 찾아요')만 보여
            # 무엇이 잘못됐는지 몰랐음 → 수집기가 남긴 결과(예: ModuleNotFoundError … — 고치는 방법)를 보여 줌
            why = str(tick["message"])[:220]
        summary = f"{_local_time(at.isoformat())} · {what}" + (f" — {why}" if why else "")
        window = self._crawl_window() if watch else None
        if window is not None:
            now = now or datetime.now(timezone.utc)
            started = window.latest_start(now)
            grace = max(window.interval * 2 + timedelta(minutes=10), timedelta(minutes=20))
            age_min = int((now - at).total_seconds() // 60)
            if window.contains(now) and now - started >= grace and now - at > grace:
                status = "warn"
                summary = (f"{age_min}분 동안 확인 기록이 없어요(마지막 {_local_time(at.isoformat())}) — Cloud Scheduler 가 "
                           f"Job 을 깨우지 않거나 실행이 시작 전에 실패하고 있어요. 마지막: {what}")
            elif not window.contains(now) and at < started:
                status = "warn"
                summary = (f"지난 시간대({_local_time(started.isoformat())} 시작)에 확인 기록이 없어요(마지막 "
                           f"{_local_time(at.isoformat())}) — 스케줄러가 멈췄거나 Job 이 시작 전에 실패했어요.")
        return SubCheck(label=label, status=status, summary=summary)

    async def check_crawler_job(self, env: dict[str, Any]) -> Verdict:
        """GCP 운영: 웹 이미지에는 수집기·크롬이 없음(의도) → 수집 전용 Cloud Run Job 의 기록을 보여 줌(2026-12-17)."""
        job = os.getenv("CRAWLER_JOB", "").strip()
        schedule = os.getenv("CRAWLER_SCHEDULE", "").strip() or "*/10 0-5 * * *"
        record = await asyncio.to_thread(self._read_job_status)
        snap, overview = await self.crawler_schedule()
        db = await self.c.store.arun("candidate_stats") if self.c.store.backend == "mysql" else None
        facts = {**env, "runner": "cloud-run-job", "job": job or None, "schedule": schedule,
                 "status_file": self._job_status_path().name, "last_run": (record.get("run_crawl") or {}).get("finished_at")}
        checks: list[SubCheck] = []
        if job:
            checks.append(SubCheck(label=f"수집 작업(Cloud Run Job {job})", status="ok",
                                   summary=f"Cloud Scheduler 가 매일 00:00~05:50(한국 시각) 10분마다 깨워요 · 스케줄 {schedule}"))
        else:
            checks.append(SubCheck(label="수집 작업(Cloud Run Job)", status="warn",
                                   summary="아직 없어요(운영 웹 이미지에는 수집기·크롬을 넣지 않아요)."))
        heartbeat = self._heartbeat_check(record.get("auto_run"), watch=bool(job)) if job else None
        if heartbeat is not None:
            checks.append(heartbeat)  # 2026-12-18: '쉼'의 이유·스케줄러가 깨우는지까지 보이게
        checks.extend(self._job_record_checks(record))
        has_runs = bool(overview and (overview.get("last_crawl") or overview.get("last_verify")
                                      or overview.get("last_discover") or overview.get("running")))
        if has_runs:
            checks.extend(self._recent_runs({**(snap or {}), "enabled": False}, overview or {}))
        if db is not None:
            last = f", 마지막 {_local_time(db['last_at'])}" if db.get("last_at") else ""
            checks.append(SubCheck(label="MySQL quote_candidates", status="ok" if db["count"] else "off",
                                   summary=f"{db['count']}건{last}"))
        if not job:
            return Verdict("warn", "운영 웹 서버에는 수집기·크롬이 없어요(의도). 수집 전용 작업(Cloud Run Job)이 아직 없어 "
                                   "자동 수집이 돌지 않아요.", GCP_CRAWLER_FIX, facts, checks=checks)
        if not record and not has_runs:
            return Verdict("ok", f"수집은 수집 전용 작업({job})이 해요. 아직 실행 기록이 없어요 — 오늘 밤 00:00 부터 수집해요.",
                           "지금 한 번 확인하려면 Ubuntu 에서 PROJECT_ID=프로젝트ID ./deploy/gcp/crawler_job.sh run", facts,
                           checks=checks)
        status = _worst([c.status for c in checks])
        facts["last_tick"] = {k: (record.get("auto_run") or {}).get(k) for k in ("at", "task", "status")}
        tick = record.get("auto_run") or {}
        if heartbeat is not None and heartbeat.status == "error" and tick.get("status") in {"failed", "error"}:
            hint: str | None = GCP_RUN_FAILED_FIX   # 깨우기는 됐고 실행이 실패 — 원인은 run.log(버킷)
        elif heartbeat is not None and heartbeat.status in {"warn", "error"}:
            hint = GCP_HEARTBEAT_FIX
        elif status in {"error", "warn"}:
            hint = "실패 줄이 있으면 Ubuntu 에서 PROJECT_ID=프로젝트ID ./deploy/gcp/crawler_job.sh status 로 실행 기록을 보세요."
        else:
            hint = None
        return Verdict(status if status != "off" else "ok",
                       f"수집은 수집 전용 작업({job})이 해요. 마지막 실행 기록과 DB 결과를 보여 줘요.", hint, facts,
                       checks=checks)

    async def check_crawler(self) -> Verdict:
        """웹크롤러: 실행 기록(reports/crawler_status.json) + MySQL 저장 건수 + Selenium·BS4 준비 상태 + 자동 수집."""
        env = await asyncio.to_thread(infra_probe.crawler_environment)
        if not env["crawler_package"] and (self.on_cloud_run or os.getenv("CRAWLER_JOB", "").strip()):
            return await self.check_crawler_job(env)
        if not env["crawler_package"]:
            # 운영(Cloud Run) 웹 이미지: 수집기는 없지만 Cloud Run Job 등 다른 곳의 자동 수집 기록(MySQL)은 보여 줌
            snap, overview = await self.crawler_schedule()
            if overview and (overview.get("last_crawl") or overview.get("last_verify") or overview.get("last_discover")
                             or overview.get("running")):
                auto_checks = self._schedule_checks(snap, overview)
                db = await self.c.store.arun("candidate_stats") if self.c.store.backend == "mysql" else None
                if db:
                    last = f", 마지막 {_local_time(db['last_at'])}" if db.get("last_at") else ""
                    auto_checks.append(SubCheck(label="MySQL quote_candidates", status="ok" if db["count"] else "off",
                                           summary=f"{db['count']}건{last}"))
                return Verdict(_worst([c.status for c in auto_checks]) if any(c.status != "off" for c in auto_checks) else "ok",
                               "이 서버(웹 이미지)에는 수집기가 없어요. 자동 수집은 별도 작업(Cloud Run Job 등)이 실행하고, "
                               "그 결과(MySQL)를 여기에 보여 줘요.", None, env, checks=auto_checks)
            return Verdict("off", "이 서버에는 수집기(crawler 폴더)가 없어요. 수집은 개발 PC에서 실행해요.", None, env)
        from crawler.status import read_status, status_path

        record = await asyncio.to_thread(read_status)
        db = await self.c.store.arun("candidate_stats") if self.c.store.backend == "mysql" else None
        snap, overview = await self.crawler_schedule()
        auto_on = bool(snap and snap.get("enabled"))
        checks: list[SubCheck] = []
        libs_ok = bool(env["bs4"] and env["lxml"] and env["bs4_parse_ok"])
        checks.append(SubCheck(label="BeautifulSoup4", status="ok" if libs_ok else "error",
                               summary=f"bs4 {env['bs4']} · lxml {env['lxml']}" if libs_ok
                               else "bs4·lxml 설치 또는 파싱 확인 실패(pip install beautifulsoup4 lxml)"))
        run = record.get("run_crawl") or {}
        sel = (run.get("fetchers") or {}).get("selenium") or {}
        if not env["selenium"]:
            checks.append(SubCheck(label="Selenium", status="error", summary="selenium 이 설치돼 있지 않아요."))
        elif sel.get("failed"):
            checks.append(SubCheck(label="Selenium", status="error", summary=f"마지막 실행 실패: {sel.get('error')}"))
        elif sel.get("pages"):
            checks.append(SubCheck(label="Selenium", status="ok",
                                   summary=f"헤드리스 크롬으로 {sel['pages']}쪽 수집 · 드라이버 {env['driver']}"))
        else:
            chrome = f"크롬 {env['chrome']}" if env["chrome"] else "크롬을 찾지 못했어요"
            checks.append(SubCheck(label="Selenium", status="ok" if env["chrome"] else "warn",
                                   summary=f"selenium {env['selenium']} 준비됨 · {chrome} · 드라이버 {env['driver']}"))
        if run:
            by = run.get("by_status") or {}
            parts = ", ".join(f"{k} {v}" for k, v in by.items()) or "0건"
            src = run.get("sources") or {}
            mode = "오프라인 재현" if run.get("mode") == "fixtures" else "실제 수집"
            if run.get("trigger") in AUTO_TRIGGERS:
                mode = f"자동 · {mode}"
            checks.append(SubCheck(label=f"수집 실행 run_crawl ({mode})",
                                   status="ok" if run.get("ok") and src.get("ok", 0) else "error",
                                   summary=(f"{_local_time(run.get('finished_at'))} · 후보 {run.get('candidates', 0)}건({parts}) "
                                            f"· 소스 {src.get('ok', 0)}/{src.get('attempted', 0)} 성공")
                                   if run.get("ok") else f"{_local_time(run.get('finished_at'))} 실패: {run.get('error')}"))
        else:
            checks.append(SubCheck(label="수집 실행 run_crawl", status="off",
                                   summary="아직 실행 기록이 없어요." + (" 자동 수집이 켜져 있어요." if auto_on else "")))
        verify = record.get("verify_sources") or {}
        if verify:
            summ = verify.get("summary") or {}
            text = ", ".join(f"{k} {v}" for k, v in summ.items()) or "0건"
            unreachable_all = bool(summ) and set(summ) == {"unreachable"}
            auto_label = " (자동)" if verify.get("trigger") in AUTO_TRIGGERS else ""
            checks.append(SubCheck(label=f"원문 대조 verify_sources{auto_label}",
                                   status="error" if not verify.get("ok") else "warn" if unreachable_all else "ok",
                                   summary=f"{_local_time(verify.get('finished_at'))} · {text}" if verify.get("ok")
                                   else f"실패: {verify.get('error')}"))
        else:
            checks.append(SubCheck(label="원문 대조 verify_sources", status="off", summary="아직 실행 기록이 없어요."))
        mysql_req = (run.get("mysql") or {}).get("requested")
        if db is not None:
            last = f", 마지막 {_local_time(db['last_at'])}" if db.get("last_at") else ""
            err = (run.get("mysql") or {}).get("error")
            checks.append(SubCheck(label="MySQL quote_candidates",
                                   status="error" if err else "ok" if db["count"] else ("warn" if mysql_req else "off"),
                                   summary=f"저장 실패: {err}" if err else f"{db['count']}건{last}"
                                   + ("" if db["count"] or mysql_req
                                      else " (자동 수집이 저장해요)" if auto_on else " (--mysql 로 실행하면 저장돼요)")))
        else:
            checks.append(SubCheck(label="MySQL quote_candidates", status="off", summary="MySQL 저장소가 아니에요."))

        checks.extend(self._schedule_checks(snap, overview))
        if record.get("auto_run") and not auto_on:
            # 웹 서버 밖(Windows 작업 스케줄러 등)에서 crawler.auto_run 을 돌린 PC — 마지막 확인의 이유를 보여 줌(경고 없음)
            checks.append(self._heartbeat_check(record["auto_run"], watch=False))
        facts = {**env, "status_file": status_path().name, "last_run": run.get("finished_at"),
                 "auto_collect": {k: snap.get(k) for k in ("enabled", "reason", "window", "next_slot", "in_window",
                                                           "sources", "per_run", "fixtures")} if snap else None}
        status = _worst([c.status for c in checks])
        if not run:
            if db and db["count"]:
                return Verdict("ok", f"MySQL 에 수집 후보 {db['count']}건이 있어요. 이 PC의 실행 기록 파일은 아직 없어요.",
                               None, facts, checks=checks)
            if auto_on and snap:
                when = _local_time(snap.get("next_slot")) if snap.get("next_slot") else "다음 수집 시간대"
                return Verdict(status if status != "off" else "ok",
                               f"아직 수집 기록이 없어요. 자동 수집이 켜져 있어 {when}부터 수집해요.", None, facts,
                               checks=checks)
            return Verdict("off", "아직 수집기를 실행하지 않았어요. 실행하면 결과가 여기에 표시돼요.",
                           f"backend 폴더에서 먼저 오프라인 재현으로 확인하세요: {CRAWL_FIXTURE_CMD}", facts, checks=checks)
        if not run.get("ok"):
            return Verdict("error", f"마지막 수집이 실패했어요: {run.get('error')}",
                           "backend 폴더에서 같은 명령을 다시 실행해 터미널 오류를 확인하세요.", facts, checks=checks)
        if sel.get("failed"):
            return Verdict("error", "Selenium(헤드리스 크롬) 수집이 실패했어요.",
                           "크롬과 같은 메이저 버전의 chromedriver 가 필요해요. CHROMEDRIVER_PATH 를 지정하거나 "
                           "pip install chromedriver-py==<크롬 버전> 으로 맞추세요.", facts, checks=checks)
        summary = (f"마지막 수집 {_local_time(run.get('finished_at'))}: 후보 {run.get('candidates', 0)}건, "
                   f"Selenium {sel.get('pages', 0)}쪽·정적 {((run.get('fetchers') or {}).get('static') or {}).get('pages', 0)}쪽.")
        return Verdict(status if status != "off" else "ok", summary, None, facts, checks=checks)

    # ── 공공 Open API ────────────────────────────────────────────
    def _key_configured(self, env: str) -> bool:
        secret = getattr(self.settings, env.lower(), None)
        return bool(secret and secret.get_secret_value().strip())

    async def check_openapi(self, probe: bool) -> list[KeyCheck]:
        """키별로 묶어, 키가 있는 소스만 동시에 1건씩 호출합니다."""
        registry = self.c.openapi
        groups: dict[str, list[str]] = {env: [] for env in KEY_NAMES}
        for source, env in registry.key_env.items():
            groups.setdefault(env, []).append(source)
        results: dict[str, SourceCheck] = {}
        if probe:
            gate = asyncio.Semaphore(PROBE_CONCURRENCY)

            async def _limited(source: str) -> SourceCheck:
                async with gate:
                    return await self.probe_source(source)

            targets = [src for env, srcs in groups.items() if self._key_configured(env) for src in srcs]
            for check in await asyncio.gather(*(_limited(src) for src in targets)):
                results[check.source] = check
        return [self._key_verdict(env, sources, results, probe) for env, sources in groups.items() if sources]

    async def probe_source(self, source: str) -> SourceCheck:
        """소스 하나를 캐시 없이 1건 호출합니다. 오류 메시지는 클라이언트에서 이미 키가 가려져 있습니다."""
        registry = self.c.openapi
        title = registry.clients[source].title
        params = dict(PROBE_PARAMS.get(source, DEFAULT_PROBE))
        started = time.perf_counter()
        service = getattr(self.c, "public_data", None)
        gateway = service.gateway if service is not None else None
        try:
            # 공공 데이터 관문을 지나면 호출 1번이 openapi_calls 에 기록됨(시험 응답 항목은 저장하지 않음 — caller=integration)
            call = (gateway.fetch(source, params, caller="integration", use_cache=False) if gateway
                    else registry.fetch(source, params, use_cache=False))
            result = await asyncio.wait_for(call, timeout=self.settings.openapi_timeout_s + 2)
            n = len(result.items)
            summary = f"응답 {n}건을 받았어요." if n else "인증은 통과했고, 조건에 맞는 데이터는 0건이에요."
            return SourceCheck(source=source, title=title, status="ok", summary=summary, items=n, latency_ms=_ms(started))
        except ServiceError as exc:
            message = exc.message.removeprefix(title).lstrip(": ").removeprefix("호출 실패 — ").strip() or exc.message
            if exc.code == "UPSTREAM_PARAM":  # 게이트웨이가 기관까지 넘겼다 = 인증키·활용신청 통과
                return SourceCheck(source=source, title=title, status="ok", code=exc.code, latency_ms=_ms(started),
                                   summary=f"인증은 통과했어요. 데이터를 받으려면 요청변수가 더 필요해요: {message}")
            if exc.code in ("UPSTREAM_QUOTA", "QUOTA_GUARD"):  # QUOTA_GUARD = 우리 쪽 하루 상한(PUBLIC_DATA_DAILY_LIMITS)
                return SourceCheck(source=source, title=title, status="warn", code=exc.code, latency_ms=_ms(started),
                                   summary=f"키는 맞지만 호출 한도를 넘었어요: {message}")
            status: CheckStatus = "off" if exc.code in OFF_CODES else "error"
            return SourceCheck(source=source, title=title, status=status, summary=message, code=exc.code,
                               latency_ms=None if status == "off" else _ms(started))
        except asyncio.TimeoutError:
            return SourceCheck(source=source, title=title, status="error", summary="응답 시간이 초과됐어요.",
                               code="UPSTREAM_TIMEOUT", latency_ms=_ms(started))
        except Exception:
            logger.exception("연동 점검 Open API 호출 실패 source=%s", source)
            return SourceCheck(source=source, title=title, status="error", summary="호출하다가 알 수 없는 오류가 났어요.",
                               code="UPSTREAM_FAILED", latency_ms=_ms(started))

    def _key_verdict(self, env: str, sources: list[str], results: dict[str, SourceCheck], probed: bool) -> KeyCheck:
        """소스 결과를 키 하나의 판정으로 모읍니다."""
        registry = self.c.openapi
        name = KEY_NAMES.get(env, env)
        configured = self._key_configured(env)
        total = len(sources)
        if not configured:
            skipped = [SourceCheck(source=s, title=registry.clients[s].title, status="off", summary="키가 없어 호출하지 않았어요.")
                       for s in sources]
            return KeyCheck(env=env, name=name, configured=False, status="off",
                            summary=f"키가 비어 있어요. 이 키를 쓰는 Open API {total}개를 부를 수 없어요.",
                            hint=self._fix(f"backend/.env 에 {env} 값을 넣고 FastAPI를 다시 시작하세요.",
                                           GCP_KEYS_FIX.format(env=env)), sources=skipped)
        if not probed:
            return KeyCheck(env=env, name=name, configured=True, status="ok",
                            summary="키가 설정돼 있어요. 실제 호출은 하지 않았어요.")
        checks = [results[s] for s in sources if s in results]
        tally = Counter(c.status for c in checks)
        ok, warn, err, off = tally["ok"], tally["warn"], tally["error"], tally["off"]
        failed_codes = {c.code for c in checks if c.status == "error"}
        if "UPSTREAM_AUTH" in failed_codes:
            fix: str | None = AUTH_PARTIAL_FIX if (ok and env == "DATA_GO_KR_SERVICE_KEY") else KEY_AUTH_FIX.get(env)
        elif self.on_cloud_run and failed_codes & NETWORK_CODES:
            fix = self._egress_fix()
        else:
            fix = next((text for code, text in FIX_BY_CODE if code in failed_codes), None)
        status: CheckStatus
        if err == 0 and (ok or warn):
            status = "warn" if warn else "ok"
            summary = f"{ok + warn}개 모두 인증을 통과했어요." if not off else f"호출한 {ok + warn}개가 인증을 통과했어요. {off}개는 경로 설정 전이에요."
            if warn:
                summary += f" {warn}개는 호출 한도 초과예요."
            hint = OPERATIONS_FIX if off else None
        elif err and (ok or warn):
            status, summary, hint = "warn", f"{ok + warn}개는 응답하고 {err}개는 실패했어요.", fix
        elif err:
            status, summary, hint = "error", f"호출한 {err}개가 모두 실패했어요.", fix
        else:
            status, summary, hint = "off", f"{off}개 모두 경로 설정 전이라 호출하지 않았어요.", OPERATIONS_FIX
        return KeyCheck(env=env, name=name, configured=True, status=status, summary=summary, hint=hint, sources=checks)
