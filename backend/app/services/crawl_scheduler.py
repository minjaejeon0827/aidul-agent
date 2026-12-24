"""웹크롤러(Selenium·BS4) 자동 수집 스케줄러.

웹 서버(FastAPI)가 켜져 있으면 개발자가 ``python -m crawler.run_crawl`` 을 직접 치지 않아도,
이용이 적은 시간대(기본 00:00~06:00, Asia/Seoul)에 10분마다 '할 일'을 확인해 수집·원문 대조를 실행하고
결과를 MySQL(quote_candidates·quote_source_checks·crawl_runs·crawl_source_state)에 저장합니다.
06:00 이 되면 새 실행을 시작하지 않고, 돌던 수집도 정리 신호를 보내 멈춥니다.

여러 사용자가 쓰는 동안 느려지거나 오류가 나지 않게 하는 장치:
    1. **별도 프로세스**: 수집기는 FastAPI 프로세스 안이 아니라 ``python -m crawler.run_crawl`` 자식 프로세스로 돕니다.
       Selenium·Kiwi·BeautifulSoup 파싱이 CPU 를 써도 파이썬 GIL·이벤트 루프를 함께 쓰지 않습니다(Part 4 GIL·비동기 장).
    2. **낮은 우선순위**: 자식 프로세스의 CPU 우선순위를 낮춥니다(리눅스 nice 10, Windows BELOW_NORMAL).
    3. **이벤트 루프를 막지 않음**: DB 조회는 스레드로, 자식 프로세스 대기는 전용 스레드 1개로 합니다.
       공용 스레드 풀(요청 처리용 DB 호출이 쓰는 곳)을 수 분 동안 붙잡지 않습니다.
    4. **한 번에 하나**: MySQL ``GET_LOCK`` 으로 서버(워커)가 여러 개여도 수집은 하나만 돕니다.
       시간 칸마다 ``crawl_runs.slot_key`` UNIQUE 로 '한 칸에 한 번'을 보장합니다.
    5. **짧게 나눠서**: 한 번에 소스 1~2곳만 수집하고(기본 2), 실행마다 시간 제한(기본 9분)을 둡니다.
    6. **예의 있는 수집**: 성공한 소스는 하루에 한 번만 다시 받고(기본 20시간), 실패하면 30분·1시간·2시간… 간격으로
       재시도합니다. robots.txt·요청 간격 3초는 수집기(crawler/fetchers.py)가 그대로 지킵니다.

자동 발견(새 작품 찾기, docs/CRAWLER_AUTOMATION.md §9):
    한 칸에서 하는 일은 아래 순서로 정합니다(위가 먼저).
        ① 기본 수집처(crawler/sources.yaml) 중 아직 못 모은 곳 수집
        ② 자동 발견 대기열(data/crawler/sources.yaml) 수집 → 끝나면 DB 저장·완료 목록·대기열 갱신(5단계)
        ③ 지금 수집할 대기열이 없으면 새 작품 찾기(python -m crawler.discover, 1~3단계) — 하룻밤 예산 안에서
        ④ 원문 대조  ⑤ 후보 문장 AI 1차 선별(python -m crawler.curate, 2026-12-20)  ⑥ 쉼
    이미 모은 페이지(completed_sources.yaml)는 다시 수집하지 않습니다(CRAWL_RECRAWL_COMPLETED=false 기본).

2026-12-18 개선(운영 12-18 00:20 이후 밤새 '쉼'만 — 작품 찾기가 한 번도 돌지 않음):
    - ③의 '사람 검토 속도' 기준을 **검토 대기 문장 수(500)** 에서 **최근 7일 동안 새로 모은 글(페이지) 수(40)** 로 바꿈.
      책 한 권이 문장 수천 개라(구텐베르크 3권 = 12,661건) 첫 수집 뒤 기준을 영원히 넘었고, 문장 상태를 바꾸는 검토 기능이
      없어 저절로 풀리지도 않았음(운영체제의 기아 상태). 기간 기준이라 며칠이 지나면 저절로 풀림(에이징).
      스케줄러가 기준을 정했으므로 작품 찾기 프로세스에는 ``--ignore-backlog`` 를 넘겨 문장 기준을 두 번 적용하지 않음.
    - 대기열 수집 직전에 MySQL(원본)에서 대기열 YAML 사본을 다시 만듦 — Cloud Run Job 은 실행마다 새 컨테이너라
      지난 실행이 남긴 data/crawler/sources.yaml 이 없음(파일은 컨테이너와 함께 사라짐).

2026-12-18 오후 개선(운영 12:12 '작품 찾기 — 수집기 종료 코드 1: run.log 를 확인하세요'):
    - 자식 프로세스가 결과 파일 없이 끝나면(가져오기 단계에서 죽는 등) run.log 끝의 마지막 예외 줄을 짧게 뽑아
      (키·경로·개인정보 가림) 실행 기록 메시지에 넣고, 알려진 원인이면 고치는 방법을 붙임(``crash_reason``·``with_hint``).
      운영 Job 의 run.log 는 버킷 안이라 운영자가 바로 볼 수 없어 「연동 상태」에 '진짜 이유'가 보여야 했음.

2026-12-20 개선(운영 12-19·12-20: 01:20~01:30 이후 05:50 까지 '쉼' — 36칸 중 26칸이 빈 칸):
    - 원인: 작품 찾기가 '성공하면 20시간 쉼'(CRAWL_DISCOVERY_EVERY_HOURS=20) → 하룻밤 1번. 한 번 찾으면 약 15쪽 = 2쪽씩 8칸
      → 01:20 에 대기열이 비고 01:30 원문 대조 뒤로는 할 일이 없었음. 재시도를 기다리는 대기열 쪽(30분·1시간·2시간 뒤)도
      '대기열 n쪽 재시도 대기'로 작품 찾기를 막았음.
    - 고침: 작품 찾기 결정을 전략 객체(``DiscoveryPolicy``)로 분리하고 기본값을 **하룻밤 예산(BudgetedRefill)** 으로 바꿈.
        · 지금 수집할 차례인 대기열이 없으면(재시도 대기 쪽은 세지 않음) 다시 찾음 — 하룻밤 최대 CRAWL_DISCOVERY_PER_NIGHT(6)번
        · 지난 찾기가 0쪽이거나 실패면 CRAWL_DISCOVERY_EMPTY_BACKOFF_MINUTES(30)분 쉼(같은 질문을 10분마다 반복하지 않음)
        · 사람 검토 속도(최근 7일 새 글 CRAWL_DISCOVERY_REVIEW_PAGES 편)는 그대로 지킴
        · 예전 방식(하룻밤 1번)은 CRAWL_DISCOVERY_POLICY=nightly 로 되돌릴 수 있음
    - 남는 칸은 **후보 문장 AI 1차 선별(curate)** 에 씀 — 모으기만 하고 쓰지 않던 문장을 '오늘의 문장' 추천 후보로 옮기는 일.
      사용자 제안('문장 500건 미만이면 계속 찾기')은 이미 19,778건이라 조건이 영원히 거짓이고, 0쪽이 나와도 브레이크가 없어
      10분마다 OpenAI·위키 API 를 헛부르며, 원문 대조·선별이 굶게 되어 예산·백오프 방식으로 바꿨습니다(docs/DESIGN.md D31).

디자인 패턴:
    - 전략(Strategy): ``CrawlProcessRunner`` 를 테스트용 가짜 실행기로 바꿀 수 있습니다.
      ``DiscoveryPolicy``(BudgetedRefill·NightlyOnce)로 '작품 찾기를 지금 할지'를 바꿔 끼웁니다.
    - 커맨드(Command): 계획(``CrawlPlan``)을 '수집 명령줄'로 바꿔 자식 프로세스에 넘깁니다.
    - 템플릿 메서드: ``run_once`` 가 계획 → 칸 차지 → 잠금 → 실행 → 기록 → 정리 순서를 고정합니다.
    - 저장소(Repository): ``CrawlRepository`` 가 스케줄러 테이블 SQL 을 한곳에 모읍니다(파라미터 바인딩만 사용).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import math
import os
import re
import shutil
import signal
import socket
import subprocess  # nosec B404 - 고정된 파이썬 모듈만 실행(셸 미사용)
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from datetime import time as dtime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml

from app.core.config import BACKEND_DIR, Settings
from app.services.crawler_labels import SOURCE_CHECK_LABELS

if TYPE_CHECKING:
    from app.db.mysql import MySQLPool
    from app.db.store import DataStore

logger = logging.getLogger(__name__)

LOCK_NAME = "aidul_crawler_schedule"
STOP_EXIT_CODE = 143  # crawler/signals.py 와 같은 값(멈춤 신호로 정리하고 끝남)
RUN_DIR_PATTERN = re.compile(r"^\d{8}T\d{6}_\d+_(crawl|verify|discover|curate)$")
# 자식 프로세스가 결과 없이 죽었을 때 run.log 에서 찾는 '마지막 예외 줄'(Traceback 의 끝줄) — 2026-12-18 오후
CRASH_LINE = re.compile(r"^(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception|Exit|Interrupt|Stopped|Timeout|Exceeded)\b"
                        r"(?::\s?.*)?$")
CRASH_TAIL_BYTES = 16384
# 예외 글에 섞일 수 있는 키·토큰(쿼리 문자열·헤더 모양)과 로컬 경로 — 화면·DB 에 남기기 전에 가림(시큐어코딩 '오류 메시지 정보노출')
_SECRET_PAIR = re.compile(r"(?i)\b(servicekey|service_key|key|apikey|api_key|cert_key|token|password|secret|authorization)"
                          r"(\s*[=:]\s*)([^&\s'\",;]+)")
_LOCAL_PATH = re.compile(r"[A-Za-z]:\\(?:[^\s'\"\\]+\\)+|(?<![\w:/.])(?:/[\w.-]+)+/")  # URL(https://…)의 주소는 남김
# 알려진 실패 → 고치는 방법(앞에서부터 먼저 맞는 것 하나)
CRASH_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"ModuleNotFoundError|ImportError"),
     "수집 이미지에 라이브러리·파일이 빠졌어요 → 새 이미지로 ./deploy/gcp/deploy.sh crawler(빌드 때 python -m crawler.image_check 가 확인)"),
    (re.compile(r"PermissionError|Read-only file system"),
     "쓰기 권한 문제 → ./deploy/gcp/crawler_job.sh deploy 다시(버킷 마운트 uid 10001)"),
    (re.compile(r"OperationalError|Can't connect to MySQL|Access denied"),
     "DB 접속 문제 → Cloud SQL 상태·aidul-mysql-password 시크릿 확인"),
    (re.compile(r"ConnectTimeout|ReadTimeout|TimeoutException"),
     "기관 서버 응답 시간 초과 → 나가는 IP 확인(./deploy/gcp/deploy.sh egress)"),
)
# tzdata 가 없는 Windows 에서도 한국 시각을 쓰도록 고정 오프셋 대체값(한국은 일광절약시간이 없음)
FIXED_OFFSETS: dict[str, int] = {"Asia/Seoul": 9, "Asia/Tokyo": 9, "UTC": 0, "Etc/UTC": 0}

Task = Literal["crawl", "verify", "discover", "curate", "idle"]
Trigger = Literal["schedule", "startup", "manual"]  # manual: python -m crawler.auto_run --force


# ── 시각 도우미 ─────────────────────────────────────────────────
def utc_now() -> datetime:
    """UTC 현재 시각(시간대 포함)."""
    return datetime.now(timezone.utc)


def to_db(moment: datetime) -> datetime:
    """DATETIME 컬럼에 넣을 UTC naive 시각(세션 시간대 영향 없음)."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None)


def from_db(value: Any) -> datetime | None:
    """DATETIME(UTC naive) 값을 시간대 있는 UTC 시각으로."""
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def resolve_timezone(name: str) -> tzinfo:
    """IANA 시간대 이름을 tzinfo 로. tzdata 가 없으면 고정 오프셋으로 대체합니다."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 — ZoneInfoNotFoundError(Windows 에 tzdata 없음) 등
        hours = FIXED_OFFSETS.get(name)
        if hours is not None:
            logger.info("시간대 DB(tzdata)가 없어 %s 를 UTC%+d 고정으로 씁니다.", name, hours)
            return timezone(timedelta(hours=hours), name)
        local = datetime.now().astimezone().tzinfo or timezone.utc
        logger.warning("알 수 없는 시간대 %s — 이 PC의 시간대(%s)를 씁니다.", name, local)
        return local


def parse_hhmm(text: str) -> dtime:
    """'HH:MM' → time. 24:00 은 00:00 으로 봅니다."""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not match:
        raise ValueError(f"시각 형식은 HH:MM 이어야 해요: {text!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour == 24 and minute == 0:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"시각 범위를 벗어났어요: {text!r}")
    return dtime(hour, minute)


# ── 시간대(언제 돌지) ───────────────────────────────────────────
@dataclass(frozen=True)
class CrawlWindow:
    """매일 반복되는 수집 시간대와 확인 간격.

    start == end 이면 하루 종일, end < start(예: 22:00~06:00)면 자정을 넘는 시간대입니다.
    확인 시각(칸)은 시작 시각부터 간격의 배수입니다: 00:00, 00:10, …, 05:50.
    """

    tz: tzinfo
    start: dtime
    end: dtime
    interval: timedelta

    @property
    def tz_name(self) -> str:
        """화면 표시용 시간대 이름."""
        return str(getattr(self.tz, "key", None) or self.tz)

    def describe(self) -> str:
        """'00:00~06:00 (Asia/Seoul) · 10분마다'."""
        minutes = int(self.interval.total_seconds() // 60)
        return f"{self.start:%H:%M}~{self.end:%H:%M} ({self.tz_name}) · {minutes}분마다"

    def _occurrence(self, day: date) -> tuple[datetime, datetime]:
        """day 에 시작하는 시간대 [시작, 끝)."""
        begin = datetime.combine(day, self.start, tzinfo=self.tz)
        end_day = day if self.end > self.start else day + timedelta(days=1)
        return begin, datetime.combine(end_day, self.end, tzinfo=self.tz)

    def bounds(self, moment: datetime) -> tuple[datetime, datetime] | None:
        """moment 가 들어 있는 시간대 [시작, 끝). 시간대 밖이면 None."""
        local = moment.astimezone(self.tz)
        for day in (local.date() - timedelta(days=1), local.date()):
            begin, end = self._occurrence(day)
            if begin <= local < end:
                return begin, end
        return None

    def contains(self, moment: datetime) -> bool:
        """시간대 안인지."""
        return self.bounds(moment) is not None

    def latest_start(self, moment: datetime) -> datetime:
        """moment 와 같거나 이전에 가장 최근 시작한 시간대의 시작 시각(「연동 상태」가 '지난밤 확인 기록'을 볼 때)."""
        local = moment.astimezone(self.tz)
        for offset in (0, -1, -2):
            begin, _ = self._occurrence(local.date() + timedelta(days=offset))
            if begin <= local:
                return begin
        return self._occurrence(local.date() - timedelta(days=3))[0]  # 이론상 도달하지 않음

    def current_slot(self, moment: datetime) -> datetime | None:
        """moment 가 속한 확인 칸(같거나 이전의 가장 가까운 확인 시각). 시간대 밖이면 None.

        외부 스케줄러(Cloud Scheduler·Windows 작업 스케줄러)가 00:10:03 처럼 몇 초 늦게 깨워도 00:10 칸으로 묶어
        같은 칸이 두 번 실행되지 않게 합니다(crawl_runs.slot_key UNIQUE).
        """
        bounds = self.bounds(moment)
        if bounds is None:
            return None
        begin = bounds[0]
        steps = math.floor((moment.astimezone(self.tz) - begin) / self.interval)
        return begin + steps * self.interval

    def next_slot(self, after: datetime) -> datetime:
        """after 이후(같은 시각 포함) 가장 가까운 확인 시각."""
        local = after.astimezone(self.tz)
        for offset in (-1, 0, 1, 2):
            begin, end = self._occurrence(local.date() + timedelta(days=offset))
            if local <= begin:
                return begin
            if begin < local < end:
                steps = math.ceil((local - begin) / self.interval)
                slot = begin + steps * self.interval
                if slot < end:
                    return slot
        raise RuntimeError("다음 확인 시각을 계산하지 못했어요.")  # 이론상 도달하지 않음


# ── 계획(무엇을 할지) ───────────────────────────────────────────
@dataclass
class SourceState:
    """소스 하나의 마지막 수집 상태(crawl_source_state 1행)."""

    source_id: str
    last_status: str | None = None
    consecutive_failures: int = 0
    last_attempt_at: datetime | None = None
    last_success_at: datetime | None = None
    next_due_at: datetime | None = None
    last_candidates: int | None = None  # 마지막 수집에서 뽑은 문장 수(0 = 받았지만 본문이 없었음)


@dataclass(frozen=True)
class CrawlPlan:
    """한 칸에서 할 일."""

    task: Task
    sources: tuple[str, ...] = ()
    reason: str = ""
    next_due: datetime | None = None  # 쉴 때: 가장 먼저 수집 차례가 돌아오는 시각
    config: Literal["curated", "queue"] = "curated"  # 수집 설정: 기본 수집처 | 자동 발견 대기열


# 받았지만 문장이 0개였던 기본 수집처를 다시 받아 볼 간격(E2E 3차 F-05, 2026-12-24)
EMPTY_SOURCE_RETRY = timedelta(days=3)


class CrawlPlanner:
    """'지금 무엇을 할지'를 정합니다: 수집할 소스가 있으면 수집 → 없으면 원문 대조 → 둘 다 없으면 쉼."""

    def __init__(self, source_ids: list[str], per_run: int, verify_every: timedelta | None,
                 refresh: timedelta = timedelta(hours=20), recrawl_completed: bool = True) -> None:
        """소스 순서(sources.yaml), 한 번에 수집할 수, 원문 대조 주기, 성공 소스 재수집 간격을 받습니다.

        Args:
            recrawl_completed: False 면 한 번 성공한 소스(완료 목록)는 다시 수집하지 않습니다(자동 발견 흐름의 기본).
        """
        self.source_ids = list(source_ids)
        self.per_run = max(1, per_run)
        self.verify_every = verify_every if verify_every and verify_every.total_seconds() > 0 else None
        self.refresh = refresh
        self.recrawl_completed = recrawl_completed

    def is_due(self, now: datetime, state: SourceState | None) -> bool:
        """소스를 지금 수집할 차례인지.

        성공·robots 금지(ok·blocked)는 '마지막 시도 + 지금 설정의 재수집 간격'으로 판단합니다.
        그래서 CRAWL_SOURCE_REFRESH_HOURS 를 바꾸면 서버를 다시 켠 뒤 바로 반영됩니다(DB 에 남은 예전 예정 시각에 묶이지 않음).
        실패(failed·timeout 등)는 DB 에 저장한 재시도 시각(30분·1시간·2시간… 늘어나는 간격)을 따릅니다.
        """
        if state is None or state.last_attempt_at is None:
            return True
        if state.last_status == "ok" and not self.recrawl_completed:
            # 기본 수집처인데 문장이 0개였으면 '완료'가 아님(목차만 받은 시집 등) → 며칠에 한 번 다시. 예전에는 '성공 = 완료'라
            # sources.yaml 을 고쳐도 다시 받지 않아 시집 3편·도덕경이 12-17·18 그대로 비어 있었음(E2E 3차 F-05)
            if state.last_candidates == 0 and state.source_id in self.source_ids:
                return state.last_attempt_at + EMPTY_SOURCE_RETRY <= now
            return False  # 이미 모은 페이지(completed_sources.yaml)는 다시 받지 않음
        if state.last_status in {"ok", "blocked"}:
            return state.last_attempt_at + self.refresh <= now
        return state.next_due_at is None or state.next_due_at <= now

    def due_sources(self, now: datetime, states: dict[str, SourceState],
                    source_ids: list[str] | None = None) -> list[str]:
        """지금 수집할 차례인 소스(한 번도 안 한 것 → 오래전에 한 것 순)."""
        ids = self.source_ids if source_ids is None else list(source_ids)
        order = {sid: i for i, sid in enumerate(ids)}
        due = [sid for sid in ids if self.is_due(now, states.get(sid))]

        def key(sid: str) -> tuple[int, float, int]:
            """정렬 기준: (한 번도 안 함 0 / 해 봄 1, 마지막 시도 시각, sources.yaml 순서)."""
            st = states.get(sid)
            if st is None or st.last_attempt_at is None:
                return (0, 0.0, order[sid])
            return (1, st.last_attempt_at.timestamp(), order[sid])

        return sorted(due, key=key)

    def plan(self, now: datetime, states: dict[str, SourceState], last_verify_at: datetime | None,
             queued: list[str] | tuple[str, ...] = (), discover: str | None = None, note: str = "",
             curate: str | None = None) -> CrawlPlan:
        """할 일을 정합니다: 기본 수집처 → 자동 발견 대기열 → 새 작품 찾기 → 원문 대조 → 후보 선별 → 쉼.

        Args:
            queued: 자동 발견 대기열 페이지 id(data/crawler/sources.yaml, 등록 순).
            discover: 새 작품 찾기를 할 차례면 그 이유(아니면 None).
            note: 쉴 때 덧붙일 안내(예: 검토 대기 후보가 많아 작품 찾기를 쉼).
            curate: 후보 문장 AI 1차 선별을 할 차례면 그 이유(아니면 None) — 다른 일이 없는 칸만 씀(2026-12-20).
        """
        due = self.due_sources(now, states)
        if due:
            picked = tuple(due[: self.per_run])
            return CrawlPlan("crawl", picked, f"수집할 차례인 소스 {len(due)}곳 중 {len(picked)}곳")
        queue_due = self.due_sources(now, states, list(queued)) if queued else []
        if queue_due:
            picked = tuple(queue_due[: self.per_run])
            return CrawlPlan("crawl", picked, f"자동 발견 대기열 {len(queue_due)}쪽 중 {len(picked)}쪽", config="queue")
        if discover:
            return CrawlPlan("discover", (), discover)
        if self.verify_every and (last_verify_at is None or now - last_verify_at >= self.verify_every):
            return CrawlPlan("verify", (), "원문 대조 주기가 됐어요")
        if curate:
            return CrawlPlan("curate", (), curate + (f" · {note}" if note else ""))
        reason = "할 일 없음(모든 소스가 최신)" + (f" · {note}" if note else "")
        return CrawlPlan("idle", (), reason, self.next_due(states, list(queued)))

    def next_due(self, states: dict[str, SourceState], extra: list[str] | None = None) -> datetime | None:
        """가장 먼저 수집 차례가 돌아오는 시각(쉴 때 로그·화면 안내용)."""
        moments = []
        for sid in [*self.source_ids, *(extra or [])]:
            st = states.get(sid)
            if st is None or st.last_attempt_at is None:
                return None
            if st.last_status == "ok" and not self.recrawl_completed:
                if st.last_candidates == 0 and sid in self.source_ids:
                    moments.append(st.last_attempt_at + EMPTY_SOURCE_RETRY)  # 문장이 0개였던 기본 수집처
                continue  # 다시 수집하지 않는 완료 소스
            moments.append(st.last_attempt_at + self.refresh if st.last_status in {"ok", "blocked"}
                           else st.next_due_at or st.last_attempt_at)
        return min(moments) if moments else None


def next_due_at(outcome: str, now: datetime, failures: int, refresh: timedelta, retry: timedelta) -> datetime:
    """소스를 다음에 수집할 시각.

    - ok·blocked(robots 금지 등 다시 해도 같은 결과): refresh 뒤(기본 20시간 = 하루 한 번)
    - failed·timeout: retry × 2^(실패 횟수-1), 최대 max(refresh, retry) — 사이트가 아플 때 계속 두드리지 않음
    """
    if outcome in {"ok", "blocked"}:
        return now + refresh
    cap = max(refresh, retry)
    delay = retry * (2 ** max(failures - 1, 0)) if failures < 20 else cap
    return now + min(delay, cap)


# ── MySQL 저장소 ────────────────────────────────────────────────
def _connect_kwargs(settings: Settings) -> dict[str, Any]:
    """잠금 전용 연결 설정(풀과 같은 계정·DB)."""
    from pymysql.cursors import DictCursor

    kwargs: dict[str, Any] = {"user": settings.mysql_user, "password": settings.mysql_password.get_secret_value(),
                              "database": settings.mysql_database, "charset": "utf8mb4", "cursorclass": DictCursor,
                              "autocommit": True, "connect_timeout": 5, "read_timeout": 10, "write_timeout": 10}
    if settings.mysql_unix_socket:
        kwargs["unix_socket"] = settings.mysql_unix_socket
    else:
        kwargs.update(host=settings.mysql_host, port=settings.mysql_port)
    return kwargs


class MySQLLock:
    """MySQL GET_LOCK 잠금. 전용 연결이 끊기면(서버·프로세스가 죽으면) MySQL 이 자동으로 풀어 줍니다."""

    def __init__(self, conn: Any, name: str) -> None:
        """잠금을 잡은 연결과 이름."""
        self._conn = conn
        self.name = name

    def release(self) -> None:
        """잠금을 풀고 연결을 닫습니다."""
        try:
            with self._conn.cursor() as cur:
                cur.execute("SELECT RELEASE_LOCK(%s) AS released", (self.name,))
        except Exception:  # noqa: BLE001 — 연결이 이미 끊겼으면 MySQL 이 이미 풀었음
            logger.warning("수집 잠금 해제 중 오류(연결 종료로 자동 해제됨)", exc_info=True)
        finally:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                logger.debug("잠금 연결 닫기 실패", exc_info=True)


class CrawlRepository:
    """스케줄러 테이블(crawl_runs·crawl_source_state·quote_source_checks) 접근. 모든 SQL 은 %s 바인딩."""

    def __init__(self, pool: MySQLPool, settings: Settings) -> None:
        """앱의 MySQL 풀과 설정(잠금 전용 연결용)."""
        self.pool = pool
        self.settings = settings

    def source_states(self) -> dict[str, SourceState]:
        """소스별 마지막 수집 상태."""
        rows = self.pool.fetch_all("SELECT source_id, last_status, consecutive_failures, last_attempt_at_utc, "
                                   "last_success_at_utc, next_due_at_utc, last_candidates FROM crawl_source_state")
        return {r["source_id"]: SourceState(r["source_id"], r["last_status"], int(r["consecutive_failures"] or 0),
                                            from_db(r["last_attempt_at_utc"]), from_db(r["last_success_at_utc"]),
                                            from_db(r["next_due_at_utc"]),
                                            None if r.get("last_candidates") is None else int(r["last_candidates"]))
                for r in rows}

    def last_finished_at(self, task: str) -> datetime | None:
        """task 가 마지막으로 결과를 낸(done·partial) 시각."""
        row = self.pool.fetch_one("SELECT MAX(finished_at_utc) AS at FROM crawl_runs "
                                  "WHERE task=%s AND status IN ('done','partial')", (task,))
        return from_db(row["at"]) if row else None

    def is_empty(self) -> bool:
        """수집한 적이 한 번도 없는지(후보·자동 수집 기록 모두 없음)."""
        row = self.pool.fetch_one("SELECT (SELECT COUNT(*) FROM quote_candidates) AS cands, "
                                  "(SELECT COUNT(*) FROM crawl_runs WHERE task='crawl') AS runs")
        if not row:
            return False
        return int(row["cands"] or 0) == 0 and int(row["runs"] or 0) == 0

    def claim_run(self, slot_key: str, trigger: str, task: str, sources: list[str], host: str,
                  started_at: datetime) -> int | None:
        """이 칸을 차지합니다. 다른 서버가 먼저 차지했으면 None(INSERT IGNORE → 0행)."""
        with self.pool.connection() as conn, conn.cursor() as cur:
            inserted = cur.execute(
                "INSERT IGNORE INTO crawl_runs (slot_key, trigger_type, task, status, sources, host, started_at_utc) "
                "VALUES (%s,%s,%s,'running',%s,%s,%s)",
                (slot_key[:64], trigger, task, json.dumps(sources, ensure_ascii=False), host[:80], to_db(started_at)))
            return int(cur.lastrowid) if inserted else None

    def finish_run(self, run_id: int, status: str, finished_at: datetime, duration_ms: int, candidates: int,
                   saved: int, stats: dict[str, Any], message: str) -> None:
        """실행 결과를 남깁니다."""
        self.pool.execute(
            "UPDATE crawl_runs SET status=%s, finished_at_utc=%s, duration_ms=%s, candidates=%s, saved=%s, "
            "stats=%s, message=%s WHERE run_id=%s",
            (status, to_db(finished_at), duration_ms, candidates, saved, json.dumps(stats, ensure_ascii=False),
             message[:300], run_id))

    def record_sources(self, run_id: int, outcomes: dict[str, dict[str, Any]], now: datetime,
                       states: dict[str, SourceState], refresh: timedelta, retry: timedelta,
                       server_stopped: bool) -> None:
        """소스별 결과로 crawl_source_state 를 갱신합니다(다음 수집 시각 포함)."""
        rows = []
        for sid, info in outcomes.items():
            status = str(info.get("status") or "failed")
            before = states.get(sid) or SourceState(sid)
            if status in {"ok", "blocked"}:
                failures = 0
            elif status == "stopped" and server_stopped:
                failures = before.consecutive_failures  # 서버를 끈 것은 소스 잘못이 아님 → 다음 칸에 바로 재시도
            else:
                failures = before.consecutive_failures + 1
            due = now if (status == "stopped" and server_stopped) else next_due_at(status, now, failures, refresh, retry)
            success = to_db(now) if status == "ok" else (to_db(before.last_success_at) if before.last_success_at else None)
            rows.append((sid, status, int(info.get("candidates") or 0), failures, to_db(now), success, to_db(due),
                         run_id, (info.get("error") or None) and str(info["error"])[:200]))
        self.pool.execute_many(
            "INSERT INTO crawl_source_state (source_id, last_status, last_candidates, consecutive_failures, "
            "last_attempt_at_utc, last_success_at_utc, next_due_at_utc, last_run_id, last_error) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE last_status=VALUES(last_status), "
            "last_candidates=VALUES(last_candidates), consecutive_failures=VALUES(consecutive_failures), "
            "last_attempt_at_utc=VALUES(last_attempt_at_utc), last_success_at_utc=VALUES(last_success_at_utc), "
            "next_due_at_utc=VALUES(next_due_at_utc), last_run_id=VALUES(last_run_id), last_error=VALUES(last_error)",
            rows)

    # ── 자동 발견(대기열·작품 찾기) ──
    def queued_pages(self) -> list[str]:
        """자동 발견 대기열 페이지 id(crawl_work_pages status=queued, 등록 순) — data/crawler/sources.yaml 의 원본."""
        return [r["source_id"] for r in self.pool.fetch_all(
            "SELECT source_id FROM crawl_work_pages WHERE status='queued' AND origin='discovered' ORDER BY page_id")]

    def last_attempt(self, task: str) -> tuple[str, datetime | None] | None:
        """task 의 마지막 실행 결과(실행 중·건너뜀 제외): (상태, 끝난 시각)."""
        row = self.pool.fetch_one("SELECT status, finished_at_utc FROM crawl_runs WHERE task=%s "
                                  "AND status NOT IN ('running','skipped') ORDER BY run_id DESC LIMIT 1", (task,))
        return (str(row["status"]), from_db(row["finished_at_utc"])) if row else None

    def discover_runs_since(self, since: datetime) -> list[DiscoveryRun]:
        """since 이후 시작한 작품 찾기 실행(건너뜀 제외, 오래된 순) — 하룻밤 예산·빈 결과 백오프 판단용(2026-12-20)."""
        rows = self.pool.fetch_all(
            "SELECT status, finished_at_utc, saved FROM crawl_runs WHERE task='discover' AND status <> 'skipped' "
            "AND started_at_utc >= %s ORDER BY run_id", (to_db(since),))
        return [DiscoveryRun(str(r["status"]), from_db(r["finished_at_utc"]), int(r["saved"] or 0)) for r in rows]

    def last_discover_run(self) -> DiscoveryRun | None:
        """마지막으로 끝난 작품 찾기(실행 중·건너뜀 제외) — 상태·끝난 시각·대기열에 올린 쪽 수."""
        row = self.pool.fetch_one("SELECT status, finished_at_utc, saved FROM crawl_runs WHERE task='discover' "
                                  "AND status NOT IN ('running','skipped') ORDER BY run_id DESC LIMIT 1")
        return DiscoveryRun(str(row["status"]), from_db(row["finished_at_utc"]), int(row["saved"] or 0)) if row else None

    def curation_backlog(self) -> int:
        """AI 1차 선별을 아직 하지 않은 후보 문장 수(candidate_reviews 에 행이 없는 collected 후보, 2026-12-20).

        candidate_reviews 표가 아직 없으면(서버를 새 schema.sql 로 한 번도 켜지 않음) 0 — 스케줄러는 쉬기만 합니다.
        """
        try:
            row = self.pool.fetch_one(
                "SELECT COUNT(*) AS n FROM quote_candidates c LEFT JOIN candidate_reviews r "
                "ON r.candidate_id = c.candidate_id WHERE c.status='collected' AND r.candidate_id IS NULL")
            return int((row or {}).get("n") or 0)
        except Exception:  # 표가 없거나 DB 가 잠깐 안 되면 선별만 쉼(수집은 계속)
            logger.warning("후보 선별 대기 수를 세지 못했어요 — 이번 칸은 선별을 쉬어요.", exc_info=True)
            return 0

    def review_backlog(self) -> int:
        """사람 검토를 기다리는 후보 문장 수(quote_candidates.status = collected) — 안내 문구용."""
        row = self.pool.fetch_one("SELECT COUNT(*) AS n FROM quote_candidates WHERE status='collected'")
        return int((row or {}).get("n") or 0)

    def recent_collected_pages(self, since: datetime) -> int:
        """since 이후 새로 모은 글(게시판 crawl_work_pages status=collected) 수 — 작품 찾기 '검토 속도' 기준."""
        row = self.pool.fetch_one("SELECT COUNT(*) AS n FROM crawl_work_pages "
                                  "WHERE status='collected' AND collected_at_utc >= %s", (to_db(since),))
        return int((row or {}).get("n") or 0)

    def collected_at_rank(self, since: datetime, offset: int) -> datetime | None:
        """since 이후 모은 글을 오래된 순으로 세웠을 때 offset 번째(0부터)의 수집 시각 — '다시 찾는 시각' 계산용."""
        row = self.pool.fetch_one("SELECT collected_at_utc AS at FROM crawl_work_pages "
                                  "WHERE status='collected' AND collected_at_utc >= %s "
                                  "ORDER BY collected_at_utc, page_id LIMIT 1 OFFSET %s",
                                  (to_db(since), max(int(offset), 0)))
        return from_db(row["at"]) if row else None

    def export_queue(self, discovery: DiscoveryConfig) -> dict[str, int]:
        """대기열(sources.yaml)·완료 목록 사본을 MySQL 에서 다시 만듭니다(수집기 이미지에만 있는 모듈 사용)."""
        from crawler.discovery.registry import (  # 수집기 이미지에만 있음
            DiscoveryRepository,
            load_curated,
        )

        return DiscoveryRepository(self.pool).export(discovery.out_dir, load_curated(discovery.curated_path))

    def complete_crawl(self, run_id: int, plan: CrawlPlan, outcomes: dict[str, dict[str, Any]], texts_dir: Path,
                       now: datetime, discovery: DiscoveryConfig, process_status: str) -> dict[str, Any]:
        """5단계: 수집 결과를 게시판(crawl_work_pages)·작품 상태·호출 기록에 반영하고 YAML 사본을 다시 만듭니다."""
        from crawler.discovery.registry import (  # 수집기 이미지에만 있음
            DiscoveryRepository,
            load_curated,
        )

        repo = DiscoveryRepository(self.pool)
        curated = load_curated(discovery.curated_path)
        counts: dict[str, Any] = repo.complete(list(plan.sources), outcomes, texts_dir, curated, run_id, now,
                                               discovery.max_attempts, discovery.text_max_chars, process_status)
        counts["export"] = repo.export(discovery.out_dir, curated)
        still_queued = set(repo.queued_ids())
        for sid in plan.sources:  # 5단계: 수집을 끝낸(또는 포기한) Open API 본문 파일은 지움(대기열에 남은 것만 둠)
            if sid not in still_queued:
                (discovery.out_dir / "api_texts" / f"{sid}.txt").unlink(missing_ok=True)
        return counts

    def mark_stale_running(self, older_than: datetime, now: datetime) -> int:
        """서버가 갑자기 꺼져 'running' 으로 남은 오래된 기록을 정리합니다."""
        return self.pool.execute(
            "UPDATE crawl_runs SET status='failed', finished_at_utc=%s, "
            "message='서버가 꺼져 결과를 받지 못했어요.' WHERE status='running' AND started_at_utc < %s",
            (to_db(now), to_db(older_than)))

    def try_lock(self) -> MySQLLock | None:
        """수집 잠금(기다리지 않음). 이미 누가 수집 중이면 None."""
        import pymysql

        conn = pymysql.connect(**_connect_kwargs(self.settings))
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT GET_LOCK(%s, 0) AS got", (LOCK_NAME,))
                row = cur.fetchone() or {}
            if int(row.get("got") or 0) == 1:
                return MySQLLock(conn, LOCK_NAME)
            conn.close()
            return None
        except Exception:
            conn.close()
            raise

    def overview(self, running_grace: timedelta) -> dict[str, Any]:
        """「연동 상태」용 요약: 마지막 수집·원문 대조, 실행 중 기록, 소스 상태, 원문 대조 판정 건수."""
        out: dict[str, Any] = {}
        for task in ("crawl", "verify", "discover"):
            row = self.pool.fetch_one(
                "SELECT run_id, trigger_type, status, sources, started_at_utc, finished_at_utc, duration_ms, "
                "candidates, saved, stats, message FROM crawl_runs WHERE task=%s AND status<>'running' "
                "ORDER BY run_id DESC LIMIT 1", (task,))
            out[f"last_{task}"] = _decode_run(row)
        running = self.pool.fetch_one(
            "SELECT run_id, task, trigger_type, sources, host, started_at_utc FROM crawl_runs "
            "WHERE status='running' AND started_at_utc >= %s ORDER BY run_id DESC LIMIT 1",
            (to_db(utc_now() - running_grace),))
        out["running"] = _decode_run(running)
        # 기본 수집처만 셈(자동 발견 페이지 auto_* 는 아래 pages 로 따로 보여 줌)
        src = self.pool.fetch_one("SELECT COUNT(*) AS n, SUM(last_status='ok') AS ok, "
                                  "SUM(consecutive_failures>0) AS failing FROM crawl_source_state "
                                  "WHERE source_id NOT LIKE %s", ("auto\\_%",))
        out["sources"] = {"tracked": int(src["n"] or 0), "ok": int(src["ok"] or 0),
                          "failing": int(src["failing"] or 0)} if src else {}
        checks = self.pool.fetch_all("SELECT status, COUNT(*) AS n FROM quote_source_checks GROUP BY status")
        out["checks"] = {r["status"]: int(r["n"]) for r in checks}
        # 사람이 볼 문구만 이름을 붙여 보여 줌(건수만으로는 무엇을 고칠지 알 수 없음 — 2026-12-24)
        out["check_items"] = self.pool.fetch_all(
            "SELECT quote_id, status FROM quote_source_checks WHERE status IN ('mismatch','unreachable') "
            "ORDER BY quote_id LIMIT 8") if any(out["checks"].get(k) for k in ("mismatch", "unreachable")) else []
        try:
            pages = self.pool.fetch_all("SELECT status, COUNT(*) AS n FROM crawl_work_pages GROUP BY status")
            out["pages"] = {r["status"]: int(r["n"]) for r in pages}
        except Exception:  # 자동 발견 표가 아직 없음(스키마 적용 전)
            logger.debug("crawl_work_pages 조회 실패", exc_info=True)
        return out


def _decode_run(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """crawl_runs 행을 화면용 dict 로(JSON 풀기, 시각은 UTC ISO)."""
    if not row:
        return None
    out = dict(row)
    for key in ("sources", "stats"):
        if isinstance(out.get(key), str):
            try:
                out[key] = json.loads(out[key])
            except ValueError:
                out[key] = None
    for key in ("started_at_utc", "finished_at_utc"):
        moment = from_db(out.get(key))
        out[key] = moment.isoformat(timespec="seconds") if moment else None
    return out


# ── 자식 프로세스 실행기 ────────────────────────────────────────
@dataclass
class ProcessOutcome:
    """자식 프로세스 실행 결과."""

    status: Literal["exited", "timeout", "stopped", "error"]
    exit_code: int | None
    duration_ms: int
    result: dict[str, Any] | None = None
    message: str = ""


class CrawlProcessRunner:
    """수집기를 별도 프로세스로 실행하고, 시간 제한·멈춤 요청이 오면 정리 신호 → 강제 종료 순으로 멈춥니다.

    asyncio 의 자식 프로세스 기능 대신 ``subprocess.Popen`` + 전용 스레드를 씁니다.
    Windows 에서 ``uvicorn --reload`` 로 켜면 이벤트 루프가 SelectorEventLoop 라 asyncio 자식 프로세스가
    동작하지 않기 때문입니다(NotImplementedError). Popen 은 어떤 이벤트 루프에서도 동작합니다.
    """

    def __init__(self, cwd: Path = BACKEND_DIR, python: str = sys.executable, grace_s: float = 15.0,
                 poll_s: float = 0.5) -> None:
        """작업 폴더(backend), 파이썬 실행 파일, 정리 유예 시간."""
        self.cwd = cwd
        self.python = python
        self.grace_s = grace_s
        self.poll_s = poll_s

    def _popen_kwargs(self) -> dict[str, Any]:
        """운영체제별 프로세스 그룹·우선순위 설정."""
        if sys.platform == "win32":
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
            return {"creationflags": flags}
        return {"start_new_session": True}  # 크롬·chromedriver 까지 한 그룹으로 묶어 남김없이 정리

    @staticmethod
    def _lower_priority(pid: int) -> None:
        """리눅스·macOS: 수집기 '프로세스 그룹' 전체를 nice 10 으로(웹 요청 처리 프로세스보다 CPU 를 양보).

        크롬은 실행 중에 자기 프로세스의 우선순위를 다시 정하기도 해서(관리자 권한이면 더 높게), 시작할 때 한 번이 아니라
        수집기가 도는 동안 0.5초마다 그룹 전체에 다시 적용합니다(시스템 호출 1번이라 비용은 거의 없음).
        수집기를 새 세션으로 띄웠으므로 그룹 번호 = 수집기 PID 이고, 크롬·chromedriver 도 같은 그룹에 들어 있습니다.
        Windows 는 시작할 때 BELOW_NORMAL 우선순위 클래스로 띄우고, 자식(크롬 등)이 그 클래스를 물려받습니다.
        """
        if sys.platform == "win32":
            return
        try:
            os.setpriority(os.PRIO_PGRP, pid, 10)
        except (OSError, AttributeError):
            logger.debug("수집기 우선순위 조정 실패", exc_info=True)

    def _signal_stop(self, proc: subprocess.Popen) -> None:
        """정리하고 멈추라는 신호(수집기는 브라우저를 닫고 모은 후보를 저장한 뒤 끝남)."""
        try:
            if sys.platform == "win32":
                proc.send_signal(getattr(signal, "CTRL_BREAK_EVENT"))  # noqa: B009 — Windows 에만 있는 상수(리눅스 타입 검사용)
            else:
                proc.send_signal(signal.SIGTERM)
        except (OSError, ValueError):
            logger.debug("멈춤 신호 전달 실패", exc_info=True)

    def _kill_tree(self, proc: subprocess.Popen) -> None:
        """남은 프로세스(크롬 포함)를 강제로 정리합니다."""
        try:
            if sys.platform == "win32":
                taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
                subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],  # nosec B603 - 고정 경로·인자
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            logger.debug("프로세스 정리 실패(이미 끝남)", exc_info=True)

    def run(self, module_args: list[str], deadline: float, log_path: Path, result_path: Path,
            stop: threading.Event) -> ProcessOutcome:
        """``python -m <module_args…>`` 를 실행하고 끝날 때까지 기다립니다(전용 스레드에서 호출).

        Args:
            module_args: ``["crawler.run_crawl", "--mysql", …]``
            deadline: time.monotonic() 기준 마감 시각. 넘으면 정리 신호 → 유예 뒤 강제 종료.
            log_path: 자식 프로세스 출력(로그) 파일.
            result_path: 자식이 쓰는 결과 JSON(--result-file).
            stop: 서버 종료 등으로 멈춰야 할 때 set 되는 이벤트.
        """
        started = time.monotonic()
        proc: subprocess.Popen | None = None
        status: Literal["exited", "timeout", "stopped", "error"] = "exited"
        message = ""
        log_path.parent.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            with log_path.open("ab") as log:
                proc = subprocess.Popen([self.python, "-m", *module_args], cwd=str(self.cwd), env=env,  # nosec B603
                                        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                        **self._popen_kwargs())
                self._lower_priority(proc.pid)
                logger.info("수집기 프로세스 시작 pid=%s %s", proc.pid, " ".join(module_args[:2]))
                while proc.poll() is None:
                    self._lower_priority(proc.pid)  # 크롬이 새로 뜨거나 우선순위를 바꿔도 다시 낮춤
                    if stop.is_set():
                        status, message = "stopped", "서버가 꺼져 수집을 정리하고 멈췄어요."
                        break
                    if time.monotonic() >= deadline:
                        status, message = "timeout", "시간 제한(또는 수집 시간대 끝)이 되어 정리하고 멈췄어요."
                        break
                    stop.wait(self.poll_s)
                if proc.poll() is None:
                    self._signal_stop(proc)
                    try:
                        proc.wait(timeout=self.grace_s)
                    except subprocess.TimeoutExpired:
                        logger.warning("수집기가 %.0f초 안에 정리되지 않아 강제 종료합니다 pid=%s", self.grace_s, proc.pid)
                        self._kill_tree(proc)
                        proc.wait(timeout=10)
            result = _read_json(result_path)
            if status == "exited" and proc is not None and proc.returncode not in (0, None) and not (result or {}).get("error"):
                message = crash_reason(log_path)  # 2026-12-18 오후: '종료 코드 1' 만으로는 원인을 알 수 없었음
            return ProcessOutcome(status, proc.returncode if proc else None, int((time.monotonic() - started) * 1000),
                                  result, message)
        except Exception as exc:  # noqa: BLE001 — 파이썬을 못 찾음 등: 스케줄러는 계속 돌아야 함
            logger.exception("수집기 프로세스 실행 실패")
            return ProcessOutcome("error", None, int((time.monotonic() - started) * 1000), _read_json(result_path),
                                  f"수집기를 실행하지 못했어요: {type(exc).__name__}")
        finally:
            if proc is not None and sys.platform != "win32":
                self._kill_tree(proc)  # 같은 그룹에 남은 크롬·chromedriver 정리(없으면 아무 일 없음)
            logger.info("수집기 프로세스 종료 status=%s code=%s", status, proc.returncode if proc else None)


def mask_detail(text: str) -> str:
    """예외 글에서 키·토큰·로컬 경로·개인정보를 가립니다(화면·DB·로그에 남기기 전).

    Args:
        text: 예외 한 줄.

    Returns:
        가린 문자열.
    """
    try:
        from app.core.logging_config import mask_pii_text

        text = _SECRET_PAIR.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
        text = _LOCAL_PATH.sub("…/", text)
        return mask_pii_text(text)
    except Exception:  # 넓게 잡음 — 가리기에 실패하면 원문 대신 종류만(정보노출 방지)
        logger.warning("오류 글 가리기 실패 — 종류만 남깁니다", exc_info=True)
        return text.split(":", 1)[0]
    finally:
        logger.debug("오류 글 가림 처리")


def crash_reason(log_path: Path, limit: int = 160) -> str:
    """자식 프로세스가 결과 파일 없이 끝났을 때 run.log 끝에서 마지막 예외 줄을 짧게 뽑습니다(2026-12-18 오후).

    예: ``ModuleNotFoundError: No module named 'fastapi'`` — 운영 Job 이 가져오기 단계에서 0.5초 만에 끝났던 원인.

    Args:
        log_path: 자식 프로세스 출력 파일(run.log).
        limit: 최대 글자 수.

    Returns:
        가린 예외 줄(못 찾으면 빈 문자열 → 화면에는 'run.log 를 확인하세요').
    """
    try:
        size = log_path.stat().st_size
        with log_path.open("rb") as fh:
            fh.seek(max(size - CRASH_TAIL_BYTES, 0))
            tail = fh.read().decode("utf-8", "replace")
        for line in reversed(tail.splitlines()):
            text = line.strip()
            if CRASH_LINE.match(text):
                return mask_detail(text)[:limit]
        return ""
    except OSError:
        logger.debug("run.log 를 읽지 못했어요: %s", log_path.name)
        return ""
    finally:
        logger.debug("실패 이유 찾기 끝: %s", log_path.name)


def with_hint(reason: str) -> str:
    """알려진 실패면 '— 고치는 방법' 을 붙입니다."""
    try:
        for pattern, hint in CRASH_HINTS:
            if pattern.search(reason or ""):
                return f"{reason} — {hint}"
        return reason
    finally:
        logger.debug("실패 안내 붙이기")


def _read_json(path: Path) -> dict[str, Any] | None:
    """결과 파일을 읽습니다(없거나 깨졌으면 None)."""
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        logger.warning("수집 결과 파일을 읽지 못했어요: %s", path.name)
    return None


async def _in_own_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """긴 대기를 전용 스레드에서 실행합니다(asyncio 공용 스레드 풀을 수 분 동안 차지하지 않음)."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[Any] = loop.create_future()

    def _deliver(setter: Callable[[Any], None], value: Any) -> None:
        """이벤트 루프 스레드에서 결과(또는 예외)를 future 에 넣습니다(이미 취소됐으면 무시)."""
        if not future.done():
            setter(value)

    def _target() -> None:
        """전용 스레드 본문: fn 을 실행하고 결과를 이벤트 루프로 넘깁니다."""
        try:
            value = fn(*args)
        except BaseException as exc:  # noqa: BLE001 — 예외도 그대로 await 쪽에 전달
            loop.call_soon_threadsafe(_deliver, future.set_exception, exc)
        else:
            loop.call_soon_threadsafe(_deliver, future.set_result, value)

    threading.Thread(target=_target, name="crawl-process-wait", daemon=True).start()
    return await future


# ── 스케줄러 ────────────────────────────────────────────────────
class SchedulerNotReady(RuntimeError):
    """꺼진 스케줄러에서 실행 메서드를 불렀을 때."""


@dataclass(frozen=True)
class DiscoveryConfig:
    """자동 발견·대기열·게시판 설정(CRAWL_DISCOVERY_*)."""

    find_new: bool  # 새 작품 찾기(1~3단계)를 할지 — 꺼도 남은 대기열 수집·게시판 기록은 계속
    every: timedelta  # 작품 찾기 주기(성공 기준)
    retry: timedelta  # 작품 찾기가 실패했을 때 다시 해 보기까지
    per_region: int
    out_dir: Path  # data/crawler (sources.yaml·completed_sources.yaml) — Cloud Run Job 은 버킷 마운트(/app/reports/crawler)
    curated_path: Path  # crawler/sources.yaml(읽기만)
    max_attempts: int
    text_max_chars: int
    review_pages: int = 40  # 최근 review_window 동안 새로 모은 글이 이 수 이상이면 작품 찾기 쉼(사람 검토 속도)
    review_window: timedelta = timedelta(days=7)  # 위 기준을 세는 기간(지나면 저절로 풀림)
    policy: str = "budget"  # budget(하룻밤 예산, 2026-12-20 기본) | nightly(예전: 성공하면 every 동안 쉼)
    per_night: int = 3  # budget: 한 수집 시간대(00:00~06:00)에 작품 찾기 최대 횟수
    empty_backoff: timedelta = timedelta(minutes=30)  # budget: 지난 찾기가 0쪽·실패면 이만큼 쉼

    @property
    def queue_path(self) -> Path:
        """자동 발견 대기열(4단계 수집 설정 파일)."""
        return self.out_dir / "sources.yaml"


@dataclass(frozen=True)
class DiscoveryRun:
    """작품 찾기 실행 1건 요약(crawl_runs task=discover)."""

    status: str
    finished_at: datetime | None
    pages: int  # 대기열에 올린 쪽 수(crawl_runs.saved = queued_pages)


@dataclass(frozen=True)
class DiscoveryFacts:
    """작품 찾기를 지금 할지 정하는 데 필요한 사실(정책 객체는 DB 를 직접 보지 않음 → 순수 함수처럼 테스트)."""

    now: datetime
    queued_total: int  # 대기열 전체(재시도 대기 포함)
    queued_due: int  # 그중 지금 수집할 차례인 쪽
    last: DiscoveryRun | None  # 마지막으로 끝난 작품 찾기
    tonight: tuple[DiscoveryRun, ...]  # 이번 수집 시간대에 시작한 작품 찾기
    tz: tzinfo


class DiscoveryPolicy(ABC):
    """'새 작품 찾기를 지금 해도 되는지' 정하는 전략(2026-12-20). None 이면 찾아도 됨, 문자열이면 쉬는 이유."""

    name = "base"

    @abstractmethod
    def gate(self, facts: DiscoveryFacts, d: DiscoveryConfig) -> str | None:
        """쉬는 이유(쉴 필요 없으면 None)."""

    @staticmethod
    def _wait_note(facts: DiscoveryFacts, wait: timedelta, why: str) -> str | None:
        """마지막 찾기 뒤 wait 가 지나지 않았으면 '다음 작품 찾기 hh:mm 이후(이유)'."""
        last = facts.last
        if last is None or last.finished_at is None or wait.total_seconds() <= 0:
            return None
        if facts.now - last.finished_at >= wait:
            return None
        at = (last.finished_at + wait).astimezone(facts.tz)
        return f"다음 작품 찾기 {at:%m-%d %H:%M} 이후" + (f"({why})" if why else "")


class NightlyOncePolicy(DiscoveryPolicy):
    """예전 방식(2026-12-18): 대기열이 하나라도 있으면 쉼 · 성공하면 every(20시간) 동안 쉼 → 하룻밤 1번."""

    name = "nightly"

    def gate(self, facts: DiscoveryFacts, d: DiscoveryConfig) -> str | None:
        """대기열(재시도 대기 포함)이 있거나 주기가 안 됐으면 쉼."""
        if facts.queued_total:
            return f"대기열 {facts.queued_total}쪽 재시도 대기"
        last = facts.last
        if last is None:
            return None
        # done 만 20시간 쉼. partial(확인 API 일시 장애로 아무것도 못 올림)·failed 는 30분 뒤 다시(미룬 후보부터 재확인)
        return self._wait_note(facts, d.every if last.status == "done" else d.retry, "")


class BudgetedRefillPolicy(DiscoveryPolicy):
    """하룻밤 예산(2026-12-20 기본): 수집할 대기열이 떨어지면 다시 찾되, 밤마다 per_night 번까지 · 빈 결과는 백오프.

    00:00 찾기 → 00:10~01:20 수집 → 01:30 찾기 → … → 남는 칸은 원문 대조·후보 선별. 재시도를 기다리는 대기열 쪽은
    찾기를 막지 않습니다(그 쪽은 차례가 되면 planner 가 먼저 수집).
    """

    name = "budget"

    def gate(self, facts: DiscoveryFacts, d: DiscoveryConfig) -> str | None:
        """수집할 대기열·하룻밤 횟수·빈 결과 백오프 순으로 확인."""
        if facts.queued_due:
            return f"대기열 {facts.queued_due}쪽 수집 차례"  # planner 가 먼저 수집하므로 실제로는 안내용
        used = len(facts.tonight)
        if used >= d.per_night:
            return (f"오늘 밤 작품 찾기 {used}/{d.per_night}회를 다 했어요 — 남는 칸은 원문 대조·후보 문장 선별에 써요"
                    "(CRAWL_DISCOVERY_PER_NIGHT)")
        last = facts.last
        if last is None:
            return None
        if last.status in {"failed", "partial", "timeout", "stopped"}:
            return self._wait_note(facts, d.retry, "지난번 찾기 실패·일시 장애")
        if last.pages <= 0:
            return self._wait_note(facts, d.empty_backoff, "지난번 찾기에서 새 쪽 0개")
        return None


DISCOVERY_POLICIES: dict[str, type[DiscoveryPolicy]] = {"budget": BudgetedRefillPolicy, "nightly": NightlyOncePolicy}


def discovery_policy(name: str) -> DiscoveryPolicy:
    """이름 → 정책 객체(모르는 이름은 budget)."""
    cls = DISCOVERY_POLICIES.get(str(name or "").strip().lower())
    if cls is None:
        logger.warning("CRAWL_DISCOVERY_POLICY=%r 를 몰라 budget(하룻밤 예산)으로 해요.", name)
        cls = BudgetedRefillPolicy
    return cls()


@dataclass(frozen=True)
class CurationSchedule:
    """빈 칸의 후보 문장 AI 1차 선별(CURATION_*, 2026-12-20)."""

    enabled: bool = True
    per_run: int = 120  # 한 칸(9분)에 AI 판정할 문장 수 상한


@dataclass
class SchedulerConfig:
    """스케줄러 동작 값(설정에서 만듦)."""

    window: CrawlWindow
    sources: list[str]
    per_run: int
    refresh: timedelta
    retry: timedelta
    verify_every: timedelta | None
    run_timeout: timedelta
    on_startup: str
    startup_delay_s: float
    keep_runs: int
    runs_dir: Path
    reports_dir: Path
    quotes_path: Path
    fixtures_dir: Path | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    discovery: DiscoveryConfig | None = None  # None 이면 예전처럼 기본 수집처만(테스트·자동 발견 표 없는 환경)
    recrawl_completed: bool = True  # False 면 성공한 소스는 다시 수집하지 않음(build_config 는 설정값 사용)
    curation: CurationSchedule | None = None  # None 이면 빈 칸에 후보 선별을 하지 않음(예전 동작)


class CrawlScheduler:
    """lifespan 에서 켜고 끄는 자동 수집 스케줄러(asyncio 태스크 1개)."""

    def __init__(self, config: SchedulerConfig | None, repo: CrawlRepository | None,
                 runner: CrawlProcessRunner | None = None, *, disabled_reason: str | None = None,
                 clock: Callable[[], datetime] = utc_now, host: str | None = None) -> None:
        """설정·저장소·실행기를 받습니다. disabled_reason 이 있으면 켜지 않습니다."""
        self.config = config
        self.repo = repo
        self.runner = runner or CrawlProcessRunner()
        self.disabled_reason = disabled_reason if (config and repo) or disabled_reason else "설정이 없어요."
        if self.disabled_reason is None and (config is None or repo is None):
            self.disabled_reason = "설정이 없어요."
        self.clock = clock
        self.host = (host or f"{socket.gethostname()}:{os.getpid()}")[:80]
        self.planner = (CrawlPlanner(config.sources, config.per_run, config.verify_every, config.refresh,
                                     config.recrawl_completed) if config else None)
        self._stop = threading.Event()
        self._wake: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._running: dict[str, Any] | None = None
        self._last_tick: dict[str, Any] | None = None
        self._next_slot: datetime | None = None
        self._error: str | None = None

    def _parts(self) -> tuple[SchedulerConfig, CrawlRepository, CrawlPlanner]:
        """켜진 스케줄러의 구성 요소(꺼져 있으면 SchedulerNotReady)."""
        if self.config is None or self.repo is None or self.planner is None:
            raise SchedulerNotReady(self.disabled_reason or "스케줄러가 꺼져 있어요.")
        return self.config, self.repo, self.planner

    # ── 켜기·끄기 ──
    @property
    def enabled(self) -> bool:
        """자동 수집이 켜져 있는지."""
        return self.disabled_reason is None

    async def start(self) -> None:
        """백그라운드 태스크를 시작합니다(요청 처리와 같은 이벤트 루프에서 대부분 잠들어 있음)."""
        if not self.enabled:
            logger.info("웹크롤러 자동 수집 꺼짐: %s", self.disabled_reason)
            return
        cfg, _, _ = self._parts()
        self._stop.clear()
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._main(), name="crawl-scheduler")
        logger.info("웹크롤러 자동 수집 켜짐: %s · 소스 %d곳 · 한 번에 %d곳", cfg.window.describe(),
                    len(cfg.sources), cfg.per_run)

    def request_stop(self) -> None:
        """신호 처리기(SIGTERM 등)에서 부르는 '멈춰 달라' 요청. 돌던 수집기에는 0.5초 안에 정리 신호가 갑니다."""
        self._stop.set()
        if self._wake is not None:
            try:
                asyncio.get_running_loop().call_soon(self._wake.set)
            except RuntimeError:  # 이벤트 루프 밖(다른 스레드)에서 불렸으면 다음 확인(최대 30초) 때 멈춤
                logger.debug("이벤트 루프 밖에서 멈춤 요청")

    async def wait(self) -> None:
        """반복 태스크가 끝날 때까지 기다립니다(crawler.auto_run --loop 용)."""
        if self._task is not None:
            await asyncio.shield(self._task)

    async def stop(self) -> None:
        """멈춥니다. 돌던 수집기는 정리 신호를 받고 모은 결과를 저장한 뒤 끝납니다."""
        self._stop.set()
        if self._wake:
            self._wake.set()
        task, self._task = self._task, None
        if task is None:
            return
        grace = (self.runner.grace_s if self.runner else 15.0) + 15.0
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=grace)
        except asyncio.TimeoutError:
            logger.warning("자동 수집 정리가 %.0f초 안에 끝나지 않아 취소합니다.", grace)
            task.cancel()
        except Exception:  # noqa: BLE001 — 종료 중 오류는 기록만
            logger.exception("자동 수집 종료 중 오류")
        finally:
            logger.info("웹크롤러 자동 수집 멈춤")

    # ── 반복 ──
    async def _main(self) -> None:
        """시작 시 정리·첫 수집 → 시간대 안에서 확인 시각마다 run_once."""
        cfg, repo, _ = self._parts()
        try:
            stale = await asyncio.to_thread(repo.mark_stale_running,
                                            self.clock() - cfg.run_timeout - timedelta(minutes=5), self.clock())
            if stale:
                logger.warning("끝나지 않은 자동 수집 기록 %d건을 '실패'로 정리했어요.", stale)
            await self._startup_run()
        except Exception:  # noqa: BLE001 — DB 가 잠깐 안 돼도 반복은 계속
            logger.exception("자동 수집 시작 준비 실패")
            self._error = "시작 준비 실패(로그 확인)"
        while not self._stop.is_set():
            try:
                slot = cfg.window.next_slot(self.clock())
                self._next_slot = slot
                if not await self._sleep_until(slot):
                    break
                if self.clock() - slot > cfg.window.interval:
                    logger.info("확인 시각 %s 를 놓쳐(절전 등) 건너뜁니다.", slot.isoformat())
                    continue
                await self.run_once("schedule", slot)
                self._error = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — 한 번 실패해도 다음 칸은 돌아야 함
                logger.exception("자동 수집 반복 중 오류")
                self._error = f"{type(exc).__name__}: 다음 확인 시각에 다시 시도해요."
                if not await self._sleep_for(60):
                    break

    async def _sleep_until(self, target: datetime) -> bool:
        """target 까지 잠듭니다(30초마다 시계를 다시 봐서 PC 절전·시계 변경에도 맞춤). 멈추면 False."""
        while not self._stop.is_set():
            remaining = (target - self.clock()).total_seconds()
            if remaining <= 0:
                return True
            if not await self._sleep_for(min(remaining, 30.0)):
                return False
        return False

    async def _sleep_for(self, seconds: float) -> bool:
        """seconds 동안 잠듭니다. stop() 이 깨우면 False."""
        if self._wake is None:
            await asyncio.sleep(seconds)
            return not self._stop.is_set()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=max(seconds, 0.0))
        except asyncio.TimeoutError:
            pass
        return not self._stop.is_set()

    async def _startup_run(self) -> None:
        """서버를 켰을 때 첫 수집(기본: 한 번도 수집한 적 없을 때만)."""
        cfg, repo, _ = self._parts()
        mode = cfg.on_startup
        if mode == "never":
            return
        if mode == "if_empty" and not await asyncio.to_thread(repo.is_empty):
            return
        logger.info("서버 시작 후 %.0f초 뒤 첫 수집을 실행합니다(CRAWL_ON_STARTUP=%s).", cfg.startup_delay_s, mode)
        if not await self._sleep_for(cfg.startup_delay_s):
            return
        if mode == "if_empty" and not await asyncio.to_thread(repo.is_empty):
            logger.info("기다리는 동안 다른 워커가 이미 수집했어요 — 첫 수집을 건너뜁니다.")
            return
        await self.run_once("startup", self.clock())

    # ── 한 칸 실행(템플릿 메서드) ──
    async def run_once(self, trigger: Trigger, slot: datetime) -> dict[str, Any]:
        """계획 → 칸 차지 → 잠금 → 자식 프로세스 실행 → 기록 → 정리.

        Returns:
            이번 칸의 요약(화면·로그용).
        """
        cfg, repo, planner = self._parts()
        now = self.clock()
        # uvicorn --reload 재시작 등으로 결과를 못 받은 'running' 기록 정리(정상 실행은 마감+유예 안에 반드시 끝남)
        await asyncio.to_thread(repo.mark_stale_running, now - cfg.run_timeout - timedelta(minutes=5), now)
        states = await asyncio.to_thread(repo.source_states)
        last_verify = await asyncio.to_thread(repo.last_finished_at, "verify")
        queued, discover, note = await asyncio.to_thread(self._discovery_inputs, now, states)
        curate = await asyncio.to_thread(self._curation_input) if not discover else None
        plan = planner.plan(now, states, last_verify, queued, discover, note, curate)
        tick: dict[str, Any] = {"at": now.isoformat(timespec="seconds"), "trigger": trigger, "task": plan.task,
                                "sources": list(plan.sources), "reason": plan.reason}
        if plan.config == "queue":
            tick["config"] = "queue"
        if plan.task == "idle":
            due = plan.next_due.astimezone(cfg.window.tz) if plan.next_due else None
            self._last_tick = {**tick, "status": "idle",
                               "next_due": due.isoformat(timespec="minutes") if due else None}
            logger.info("자동 수집 확인 %s: %s%s", slot.astimezone(cfg.window.tz).strftime("%H:%M"), plan.reason,
                        f" · 다음 수집 차례 {due:%m-%d %H:%M}" if due else "")
            return self._last_tick
        # 정해진 칸(schedule)·기동(startup)은 분 단위로 묶어 서버·워커가 여러 개여도 한 번만(uvicorn --workers 2 가 동시에 떠도 같은 칸).
        # 직접 실행(manual)만 초 단위라 같은 분에 다시 실행해도 됩니다(동시에 두 개가 도는 것은 아래 GET_LOCK 이 막음).
        spec = "seconds" if trigger == "manual" else "minutes"
        slot_key = f"{trigger}:{slot.astimezone(cfg.window.tz).isoformat(timespec=spec)}"
        run_id = await asyncio.to_thread(repo.claim_run, slot_key, trigger, plan.task, list(plan.sources),
                                         self.host, now)
        if run_id is None:
            self._last_tick = {**tick, "status": "claimed_elsewhere"}
            logger.info("자동 수집: %s 칸은 다른 서버(워커)가 맡았어요.", slot_key)
            return self._last_tick
        lock = await asyncio.to_thread(repo.try_lock)
        if lock is None:
            message = "다른 서버(프로세스)의 자동 수집이 아직 실행 중이라 이번 칸은 건너뛰었어요."
            await asyncio.to_thread(repo.finish_run, run_id, "skipped", self.clock(), 0, 0, 0, {}, message)
            self._last_tick = {**tick, "status": "skipped", "run_id": run_id, "message": message}
            return self._last_tick
        try:
            summary = await self._execute(run_id, trigger, slot, plan, states)
            self._last_tick = {**tick, **summary}
            return self._last_tick
        except Exception as exc:
            # 기록 도중 DB 오류 등 — 'running' 으로 남지 않게 실패로 닫아 둡니다(닫기마저 실패하면 다음 기동 때 정리).
            message = f"자동 수집 처리 중 오류: {type(exc).__name__}"
            try:
                await asyncio.to_thread(repo.finish_run, run_id, "failed", self.clock(), 0, 0, 0, {}, message)
            except Exception:  # noqa: BLE001
                logger.exception("자동 수집 실패 기록도 남기지 못했어요 run=%s", run_id)
            raise
        finally:
            self._running = None
            await asyncio.to_thread(lock.release)
            await asyncio.to_thread(self._prune_runs)

    def _discovery_inputs(self, now: datetime,
                          states: dict[str, SourceState] | None = None) -> tuple[list[str], str | None, str]:
        """(대기열 페이지, 작품 찾기를 할 이유 | None, 쉴 때 안내) — 스레드에서 호출.

        순서: 꺼짐 → 정책(``DiscoveryPolicy``: 대기열·하룻밤 횟수·빈 결과 백오프) → 사람 검토 속도(최근 N일 새 글 수).
        """
        cfg, repo, planner = self._parts()
        d = cfg.discovery
        if d is None:
            return [], None, ""
        queued = repo.queued_pages()
        if not d.find_new:
            return queued, None, "새 작품 찾기 꺼짐(CRAWL_DISCOVERY=false)"
        if states is None:
            states = repo.source_states()
        due = planner.due_sources(now, states, queued) if queued else []
        bounds = cfg.window.bounds(now)
        night_start = bounds[0] if bounds else cfg.window.latest_start(now)
        facts = DiscoveryFacts(now=now, queued_total=len(queued), queued_due=len(due), last=repo.last_discover_run(),
                               tonight=tuple(repo.discover_runs_since(night_start)), tz=cfg.window.tz)
        rest = discovery_policy(d.policy).gate(facts, d)
        if rest:
            return queued, None, rest
        # 사람 검토 속도(2026-12-18): 최근 N일 동안 새로 모은 '글' 수로 판단 — 문장 수는 안내로만(책 한 권 = 수천 문장)
        since = now - d.review_window
        days = f"{d.review_window.total_seconds() / 86400:g}"
        recent = repo.recent_collected_pages(since)
        sentences = repo.review_backlog()
        if recent >= d.review_pages:
            # 가장 오래된 글부터 기간 밖으로 빠지면 기준 아래로 내려감 → 그 시각을 알려 줌(저절로 풀림)
            oldest = repo.collected_at_rank(since, recent - d.review_pages)
            resume = (f" · {(oldest + d.review_window).astimezone(cfg.window.tz):%m-%d %H:%M} 이후 다시 찾음"
                      if oldest else "")
            return queued, None, (f"최근 {days}일 동안 새로 모은 글 {recent}편 — 사람 검토 속도에 맞춰 작품 찾기 쉼"
                                  f"(기준 {d.review_pages}편{resume})")
        waiting = len(queued) - len(due)
        head = ("수집 대기열이 비어" if not queued else f"대기열 {waiting}쪽은 재시도 시각을 기다리는 중이라 그동안")
        budget = (f" · 오늘 밤 {len(facts.tonight) + 1}/{d.per_night}회" if d.policy != "nightly" else "")
        return queued, (f"{head} 새 작품을 찾아요(최근 {days}일 새 글 {recent}편/기준 {d.review_pages}편 · "
                        f"검토 대기 문장 {sentences}건{budget})"), ""

    def _curation_input(self) -> str | None:
        """후보 문장 AI 1차 선별을 할 이유 | None — 스레드에서 호출(2026-12-20).

        꺼져 있거나 선별할 문장이 없으면 None. 선별은 다른 일(수집·찾기·원문 대조)이 없는 칸에서만 합니다.
        """
        cfg, repo, _ = self._parts()
        c = cfg.curation
        if c is None or not c.enabled:
            return None
        backlog = repo.curation_backlog()
        if backlog <= 0:
            return None
        return f"선별 전 후보 문장 {backlog}건 — 이번 칸에 최대 {c.per_run}건을 AI 로 1차 선별해요"

    async def _execute(self, run_id: int, trigger: Trigger, slot: datetime, plan: CrawlPlan,
                       states: dict[str, SourceState]) -> dict[str, Any]:
        """자식 프로세스를 실행하고 결과를 DB 에 남깁니다."""
        cfg, repo, _ = self._parts()
        started = self.clock()
        deadline_at = started + cfg.run_timeout
        if trigger == "schedule":
            bounds = cfg.window.bounds(slot)
            if bounds:
                deadline_at = min(deadline_at, bounds[1])  # 06:00 이 되면 멈춤
        run_dir = cfg.runs_dir / f"{started.astimezone(timezone.utc):%Y%m%dT%H%M%S}_{run_id}_{plan.task}"
        if plan.task == "crawl" and plan.config == "queue" and cfg.discovery is not None:
            await asyncio.to_thread(self._export_queue)  # 새 컨테이너(Cloud Run Job)에도 대기열 YAML 이 있게
        args = self.command(plan, trigger, run_dir, run_id)
        self._running = {"run_id": run_id, "task": plan.task, "sources": list(plan.sources), "trigger": trigger,
                         "started_at": started.isoformat(timespec="seconds"),
                         "deadline_at": deadline_at.isoformat(timespec="seconds")}
        logger.info("자동 수집 시작 run=%s task=%s sources=%s 마감=%s", run_id, plan.task, ",".join(plan.sources),
                    deadline_at.astimezone(cfg.window.tz).strftime("%H:%M"))
        remaining = max((deadline_at - self.clock()).total_seconds(), 1.0)
        outcome: ProcessOutcome = await _in_own_thread(self.runner.run, args, time.monotonic() + remaining,
                                                       run_dir / "run.log", run_dir / "result.json", self._stop)
        status, candidates, saved, stats, message = summarize(plan, outcome)
        finished = self.clock()
        await asyncio.to_thread(repo.finish_run, run_id, status, finished, outcome.duration_ms, candidates, saved,
                                stats, message)
        if plan.task == "crawl":
            outcomes = source_outcomes(plan, outcome)
            await asyncio.to_thread(repo.record_sources, run_id, outcomes, finished, states, cfg.refresh, cfg.retry,
                                    outcome.status == "stopped")
            if cfg.discovery is not None:
                await asyncio.to_thread(self._complete, run_id, plan, outcomes, run_dir, finished, outcome.status)
        logger.info("자동 수집 끝 run=%s status=%s %s", run_id, status, message)
        return {"status": status, "run_id": run_id, "candidates": candidates, "saved": saved, "message": message,
                "duration_ms": outcome.duration_ms}

    def _export_queue(self) -> int:
        """대기열 수집 직전에 MySQL(원본)에서 대기열 YAML 사본을 다시 만듭니다(스레드에서 호출, 2026-12-18).

        Cloud Run Job 은 실행(10분 칸)마다 새 컨테이너라 지난 칸의 작품 찾기가 만든 ``data/crawler/sources.yaml`` 이
        없거나 오래됐을 수 있습니다. 실패해도 수집기는 그대로 실행되고(대기열 파일이 없으면 그 쪽이 실패로 기록됨)
        다음 칸에 다시 만듭니다.

        Returns:
            대기열 쪽 수(만들지 못했으면 -1).
        """
        cfg, repo, _ = self._parts()
        started = time.monotonic()
        queued = -1
        try:
            if cfg.discovery is None:
                return queued
            counts = repo.export_queue(cfg.discovery)
            queued = int(counts.get("queued", 0))
            return queued
        except Exception:  # 넓게 잡음 — 사본 만들기 실패가 수집 기록을 망치지 않게
            logger.exception("대기열 YAML 사본 만들기 실패 — 수집기는 그대로 실행해요")
            return queued
        finally:
            logger.info("대기열 YAML 사본(DB 원본) 갱신: %s쪽 · %.0fms", queued, (time.monotonic() - started) * 1000)

    def _complete(self, run_id: int, plan: CrawlPlan, outcomes: dict[str, dict[str, Any]], run_dir: Path,
                  now: datetime, process_status: str) -> None:
        """5단계(DB 저장 → completed_sources.yaml → sources.yaml 비우기). 실패해도 다음 칸에 다시 맞춰집니다."""
        cfg, repo, _ = self._parts()
        texts = run_dir / "texts"
        try:
            if cfg.discovery is not None:
                counts = repo.complete_crawl(run_id, plan, outcomes, texts, now, cfg.discovery, process_status)
                logger.info("수집 완료 반영 run=%s %s", run_id, counts)
        except Exception:  # 게시판 반영 실패가 수집 기록(crawl_runs)을 망치지 않게
            logger.exception("수집 완료 반영 실패 run=%s", run_id)
            self._error = "수집 완료 반영 실패(로그 확인) — 다음 수집 때 다시 맞춰요."
        finally:
            shutil.rmtree(texts, ignore_errors=True)  # 본문 파일은 DB 에 옮긴 뒤 바로 지움(책 전문을 디스크에 남기지 않음)

    def command(self, plan: CrawlPlan, trigger: str, run_dir: Path, run_id: int | None = None) -> list[str]:
        """계획을 수집기 명령줄로 바꿉니다(커맨드 패턴). 값은 모두 설정·sources.yaml 에서 옵니다."""
        cfg, _, _ = self._parts()
        result = str(run_dir / "result.json")
        fixtures = ["--fixtures", str(cfg.fixtures_dir)] if cfg.fixtures_dir else []
        d = cfg.discovery
        if plan.task == "crawl":
            config = ["--config", str(d.queue_path)] if (d and plan.config == "queue") else []
            texts = ["--texts-dir", str(run_dir / "texts")] if d else []
            if d and plan.config == "queue":  # Open API 본문(외교부 연설문)은 2단계가 남긴 파일에서 읽음
                texts += ["--api-texts-dir", str(d.out_dir / "api_texts")]
            return ["crawler.run_crawl", "--mysql", "--trigger", trigger, *config, "--out", str(run_dir / "candidates"),
                    "--result-file", result, *texts, *fixtures, "--only", *plan.sources]
        if plan.task == "discover":
            per = ["--per-region", str(d.per_region)] if d else []
            run = ["--run-id", str(run_id)] if run_id is not None else []
            # 사람 검토 속도는 스케줄러가 '최근 새 글 수'로 이미 판단함(_discovery_inputs) → 문장 수 기준을 두 번 적용하지 않음
            return ["crawler.discover", "--mysql", "--trigger", trigger, *run, *per, "--ignore-backlog",
                    "--result-file", result, *fixtures]
        if plan.task == "curate":
            limit = str(cfg.curation.per_run if cfg.curation else 120)
            run = ["--run-id", str(run_id)] if run_id is not None else []
            offline = ["--offline"] if cfg.fixtures_dir else []  # 오프라인 재현: LLM 대신 규칙 판정(서비스 승격 없음)
            return ["crawler.curate", "--mysql", "--trigger", trigger, *run, "--limit", limit, *offline,
                    "--result-file", result]
        return ["crawler.verify_sources", "--mysql", "--trigger", trigger, "--quotes", str(cfg.quotes_path),
                "--out", str(cfg.reports_dir / "source_verification.json"), "--result-file", result, *fixtures]

    def _prune_runs(self) -> None:
        """reports/crawler_runs 에서 오래된 실행 폴더(로그·결과)를 지웁니다(최근 N개 유지)."""
        cfg, _, _ = self._parts()
        try:
            root = cfg.runs_dir
            if not root.is_dir():
                return
            dirs = sorted(p for p in root.iterdir() if p.is_dir() and RUN_DIR_PATTERN.match(p.name))
            for old in dirs[: max(len(dirs) - cfg.keep_runs, 0)]:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            logger.warning("오래된 수집 실행 폴더 정리 실패", exc_info=True)

    # ── 화면용 ──
    def snapshot(self) -> dict[str, Any]:
        """이 서버 프로세스의 스케줄러 상태(DB 조회 없음)."""
        cfg = self.config
        return {
            "enabled": self.enabled, "reason": self.disabled_reason,
            "window": cfg.window.describe() if cfg else None,
            "in_window": cfg.window.contains(self.clock()) if cfg else False,
            "next_slot": self._next_slot.isoformat(timespec="seconds") if self._next_slot else None,
            "sources": len(cfg.sources) if cfg else 0, "per_run": cfg.per_run if cfg else 0,
            "refresh_hours": cfg.refresh.total_seconds() / 3600 if cfg else None,
            "fixtures": bool(cfg and cfg.fixtures_dir), "loop_alive": bool(self._task and not self._task.done()),
            "recrawl_completed": cfg.recrawl_completed if cfg else None,
            "discovery": ({"find_new": cfg.discovery.find_new, "every_hours": cfg.discovery.every.total_seconds() / 3600,
                           "per_region": cfg.discovery.per_region, "review_pages": cfg.discovery.review_pages,
                           "review_days": cfg.discovery.review_window.total_seconds() / 86400,
                           "policy": cfg.discovery.policy, "per_night": cfg.discovery.per_night,
                           "empty_backoff_minutes": cfg.discovery.empty_backoff.total_seconds() / 60}
                          if cfg and cfg.discovery else None),
            "curation": ({"enabled": cfg.curation.enabled, "per_run": cfg.curation.per_run}
                         if cfg and cfg.curation else None),
            "running": self._running, "last_tick": self._last_tick, "error": self._error, "host": self.host,
        }

    async def overview(self) -> dict[str, Any] | None:
        """DB 의 최근 자동 실행 요약(여러 서버가 돌아도 같은 결과).

        이 서버의 스케줄러가 꺼져 있어도(예: 수집기가 없는 Cloud Run 웹 이미지) MySQL 이면 읽습니다.
        그래서 Cloud Run Job·Windows 작업 스케줄러가 실행한 수집 결과도 「연동 상태」에 보입니다.
        """
        if not self.repo:
            return None
        timeout = self.config.run_timeout if self.config else timedelta(minutes=9)
        return await asyncio.to_thread(self.repo.overview, timeout + timedelta(minutes=5))


def summarize(plan: CrawlPlan, outcome: ProcessOutcome) -> tuple[str, int, int, dict[str, Any], str]:
    """자식 프로세스 결과 → (상태, 후보 수, 새로 저장 수, 통계, 메시지)."""
    result: dict[str, Any] = outcome.result or {}
    mysql = result.get("mysql") or {}
    saved = int(mysql.get("saved") or 0)
    stats: dict[str, Any]
    status: str
    if plan.task == "discover":
        from app.services.crawler_labels import REASON_LABELS

        candidates = int(result.get("suggested") or 0)
        saved = int(result.get("queued_pages") or 0)
        stats = {k: result.get(k) for k in ("by_region", "by_type", "usage", "queued_works", "queued_pages", "held",
                                            "transient", "retried", "lanes", "rejected", "duplicates", "suggesters",
                                            "api_calls", "review_backlog", "skipped", "export", "mode", "works",
                                            "degraded") if k in result}
        failed = []
        rejected = result.get("rejected") or {}
        why = ", ".join(f"{REASON_LABELS.get(k, k)} {v}" for k, v in rejected.items())
        detail = str(result.get("skipped") or (
            f"후보 {candidates}건({'+'.join(result.get('suggesters') or []) or '없음'}) · "
            f"대기열 등록 {result.get('queued_works', 0)}건({saved}쪽) · 승인 대기 {result.get('held', 0)}건 · "
            f"제외 {sum(rejected.values())}건" + (f"({why})" if why else "") + f" · 중복 {result.get('duplicates', 0)}건"))
        if result.get("degraded"):
            failed = ["검색 API 일시 장애 — 30분 뒤 미룬 후보부터 다시 확인"]
    elif plan.task == "curate":
        candidates = int(result.get("screened") or 0)
        saved = int(result.get("promoted") or 0)
        stats = {k: result.get(k) for k in ("screened", "rule_rejected", "judged", "passed", "rejected",
                                            "needs_human", "promoted", "engine", "api_calls", "skipped", "pool",
                                            "mode") if k in result}
        failed = ["AI 판정 일부 실패"] if int(result.get("judge_failed") or 0) else []
        detail = str(result.get("skipped") or (
            f"후보 문장 {candidates}건 선별 · 규칙 제외 {result.get('rule_rejected', 0)}건 · "
            f"AI 판정 {result.get('judged', 0)}건(통과 {result.get('passed', 0)} · 제외 {result.get('rejected', 0)} · "
            f"사람 확인 {result.get('needs_human', 0)}) · 추천 후보 등록 {saved}건"))
    elif plan.task == "crawl":
        candidates = int(result.get("candidates") or 0)
        by_source = result.get("by_source") or {}
        stats = {k: result.get(k) for k in ("by_status", "sources", "fetchers", "by_source", "mode") if k in result}
        failed = [sid for sid in plan.sources if (by_source.get(sid) or {}).get("status") not in {"ok", "blocked"}]
        detail = f"소스 {len(plan.sources) - len(failed)}/{len(plan.sources)}곳 · 후보 {candidates}건 · 새로 저장 {saved}건"
    else:
        candidates = int(result.get("total") or 0)
        stats = {k: result.get(k) for k in ("summary", "mysql", "mode") if k in result}
        failed = []
        summary = result.get("summary") or {}
        detail = ("원문 대조 " + (", ".join(f"{SOURCE_CHECK_LABELS.get(k, k)} {v}" for k, v in summary.items()) or "0건")
                  + f" · DB 저장 {saved}건")
    if outcome.status in {"timeout", "stopped"}:
        status = outcome.status
        message = f"{outcome.message} {detail}"
    elif outcome.status == "error":
        status, message = "failed", outcome.message
    elif outcome.exit_code == 0 and not failed:
        status, message = "done", detail
    elif outcome.exit_code == 0:
        status, message = "partial", f"{detail} (실패: {', '.join(failed)})"
    else:
        status = "failed"
        reason = str(result.get("error") or outcome.message or "")
        message = f"수집기 종료 코드 {outcome.exit_code}: {with_hint(mask_detail(reason)) if reason else 'run.log 를 확인하세요'}"
    stats["exit_code"] = outcome.exit_code
    return status, candidates, saved, stats, message.strip()[:300]


def source_outcomes(plan: CrawlPlan, outcome: ProcessOutcome) -> dict[str, dict[str, Any]]:
    """계획한 소스마다 결과(수집기가 남기지 못한 소스는 timeout·stopped·failed 로)."""
    by_source = (outcome.result or {}).get("by_source") or {}
    fallback = outcome.status if outcome.status in {"timeout", "stopped"} else "failed"
    out: dict[str, dict[str, Any]] = {}
    for sid in plan.sources:
        info = by_source.get(sid)
        if not info:
            info = {"status": fallback, "candidates": 0, "error": outcome.message or "결과 없음"}
        elif info.get("status") == "stopped" and outcome.status == "timeout":
            info = {**info, "status": "timeout"}
        out[sid] = info
    return out


# ── 만들기 ──────────────────────────────────────────────────────
def load_source_ids(config_path: Path, fixtures_dir: Path | None = None) -> list[str]:
    """sources.yaml 의 소스 ID(오프라인 재현이면 고정 HTML 이 있는 소스만)."""
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    ids = [str(src["id"]) for src in data.get("sources", []) if src.get("id")]
    if fixtures_dir:
        available = {p.stem for p in fixtures_dir.glob("*.html")}
        ids = [sid for sid in ids if sid in available]
    return ids


def build_config(settings: Settings, source_ids: list[str]) -> SchedulerConfig:
    """설정값 → 스케줄러 설정."""
    window = CrawlWindow(resolve_timezone(settings.crawl_timezone), parse_hhmm(settings.crawl_window_start),
                         parse_hhmm(settings.crawl_window_end), timedelta(minutes=settings.crawl_interval_minutes))
    timeout = min(settings.crawl_run_timeout_minutes, max(settings.crawl_interval_minutes - 1, 1))
    verify = timedelta(hours=settings.crawl_verify_every_hours) if settings.crawl_verify_every_hours > 0 else None
    return SchedulerConfig(
        window=window, sources=source_ids, per_run=max(1, settings.crawl_sources_per_run),
        refresh=timedelta(hours=max(settings.crawl_source_refresh_hours, 0.0)),
        retry=timedelta(minutes=max(settings.crawl_retry_minutes, 1)), verify_every=verify,
        run_timeout=timedelta(minutes=max(timeout, 1)), on_startup=settings.crawl_on_startup,
        startup_delay_s=max(float(settings.crawl_startup_delay_s), 0.0), keep_runs=max(settings.crawl_keep_runs, 1),
        runs_dir=settings.reports_dir / "crawler_runs", reports_dir=settings.reports_dir,
        quotes_path=settings.quotes_path, fixtures_dir=settings.crawl_fixtures_dir,
        discovery=build_discovery_config(settings), recrawl_completed=settings.crawl_recrawl_completed,
        curation=CurationSchedule(enabled=bool(settings.curation_enabled),
                                  per_run=min(max(int(settings.curation_per_run), 1), 1000)))


def build_discovery_config(settings: Settings) -> DiscoveryConfig:
    """CRAWL_DISCOVERY_* → 자동 발견 설정."""
    out_dir = settings.crawl_discovery_dir
    if not out_dir.is_absolute():
        out_dir = BACKEND_DIR / out_dir
    return DiscoveryConfig(
        find_new=settings.crawl_discovery, every=timedelta(hours=max(settings.crawl_discovery_every_hours, 1.0)),
        retry=timedelta(minutes=max(settings.crawl_retry_minutes, 1)),
        per_region=min(max(settings.crawl_discovery_works_per_region, 1), 25), out_dir=out_dir,
        curated_path=BACKEND_DIR / "crawler" / "sources.yaml", max_attempts=max(settings.crawl_discovery_max_attempts, 1),
        text_max_chars=max(settings.crawl_discovery_text_max_chars, 1000),
        review_pages=max(int(settings.crawl_discovery_review_pages), 1),
        review_window=timedelta(days=min(max(float(settings.crawl_discovery_review_days), 1.0), 60.0)),
        policy=str(settings.crawl_discovery_policy), per_night=min(max(int(settings.crawl_discovery_per_night), 1), 12),
        empty_backoff=timedelta(minutes=min(max(int(settings.crawl_discovery_empty_backoff_minutes), 10), 360)))


def create_crawl_scheduler(settings: Settings, store: DataStore | None = None, *,
                           pool: MySQLPool | None = None) -> CrawlScheduler:
    """설정·저장소·설치 상태를 보고 스케줄러를 만듭니다. 켤 수 없으면 이유를 담은 꺼진 스케줄러.

    Args:
        settings: 앱 설정(CRAWL_* 값).
        store: 웹 서버(lifespan)에서 부를 때의 데이터 저장소.
        pool: 웹 서버 없이(crawler.auto_run) 부를 때의 MySQL 풀. 주면 MySQL 저장소로 봅니다.


    꺼진 스케줄러라도 MySQL 이면 기록 조회용 저장소(repo)는 만들어 「연동 상태」에 다른 곳(Cloud Run Job 등)의
    자동 수집 결과를 보여 줄 수 있게 합니다.
    """
    reason: str | None = None
    config: SchedulerConfig | None = None
    repo: CrawlRepository | None = None
    standalone = pool is not None and store is None  # crawler.auto_run: CRAWL_SCHEDULE(웹 서버 안 반복)와 무관하게 실행
    try:
        if pool is None and store is not None and store.backend == "mysql":
            pool = store.pool  # type: ignore[attr-defined]
        if pool is not None:
            repo = CrawlRepository(pool, settings)
        if not settings.crawl_schedule_enabled and not standalone:
            reason = ("테스트 환경이라 꺼 두었어요." if settings.crawl_schedule is None
                      else "CRAWL_SCHEDULE=false 로 꺼 두었어요.")
        elif repo is None:
            reason = "MySQL 저장소가 아니라 수집 결과를 저장할 곳이 없어요(USE_MYSQL=true 필요)."
        elif importlib.util.find_spec("crawler") is None:
            reason = ("이 서버(이미지)에는 수집기(crawler 폴더)가 없어요. 운영(GCP)에서는 Cloud Scheduler 가 "
                      "Cloud Run Job(python -m crawler.auto_run)을 깨워 수집해요 — docs/CRAWLER_AUTOMATION.md")
        elif importlib.util.find_spec("bs4") is None or importlib.util.find_spec("lxml") is None:
            reason = "수집기 라이브러리(beautifulsoup4·lxml)가 없어요: pip install -r requirements-dev.txt"
        else:
            fixtures = settings.crawl_fixtures_dir
            if fixtures is not None and not fixtures.is_absolute():
                fixtures = BACKEND_DIR / fixtures
            sources = load_source_ids(BACKEND_DIR / "crawler" / "sources.yaml", fixtures)
            if not sources:
                reason = "수집할 소스가 없어요(crawler/sources.yaml)."
            else:
                config = build_config(settings.model_copy(update={"crawl_fixtures_dir": fixtures}), sources)
    except Exception as exc:  # noqa: BLE001 — 설정 오류가 있어도 웹 서버는 떠야 함
        logger.exception("자동 수집 설정 오류")
        reason = f"설정 오류: {exc}"[:200]
        config = None
    return CrawlScheduler(config, repo, disabled_reason=reason)
