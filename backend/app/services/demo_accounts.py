"""데모(시연) 계정 — 설정을 원본으로 두고 서버가 켜질 때 ``users`` 표에 맞춰 넣습니다(2026-12-15).

왜 이렇게 하나요?
    - 팀원이 여러 명이면 계정 하나(demo)를 같이 쓰다가 한 명이 비밀번호를 5번 틀리면 모두 10분 동안 잠깁니다.
      그래서 사람마다 계정(demo1·demo2·demo3)을 나눠 줍니다.
    - 계정 목록·비밀번호의 원본은 **설정**(로컬 ``.env``, 운영 GCP Secret Manager ``aidul-demo-accounts``)입니다.
      코드·이미지·저장소에는 비밀번호가 없습니다(시큐어코딩 가이드 '하드코드된 중요정보').
    - Cloud Run 은 인스턴스가 1~10개로 늘었다 줄고, 배포 중에는 옛 리비전과 새 리비전이 잠깐 같이 뜹니다.
      모든 인스턴스가 켜질 때마다 계정을 맞추면 **옛 설정이 새 설정을 덮어쓰는** 경쟁이 생기므로,
      ``account_sync_state`` 에 마지막으로 반영한 세대(Secret Manager 버전 번호)를 두고 MySQL 잠금 안에서
      '더 새 세대'만 반영합니다.

순서(템플릿 메서드 형태로 고정 — :meth:`DemoAccountProvisioner.sync`)
    1. 설정 읽기(``DEMO_USERNAME/DEMO_PASSWORD`` + ``DEMO_ACCOUNTS``) → 형식이 틀린 항목은 건너뜀
    2. 비밀번호 규칙 검사 → 약한 비밀번호는 ``DEMO_ALLOW_WEAK_PASSWORD`` 가 허용할 때만
    3. 잠금 → 세대 확인(DB 가 더 새 세대면 아무것도 바꾸지 않음)
    4. 만들기·비밀번호 바꾸기·다시 켜기(비밀번호가 그대로면 해시를 다시 만들지 않음)
    5. 설정에서 빠진 데모 계정 끄기(역할 ``demo`` 만 — 다른 역할 계정은 건드리지 않음)
    6. 반영 기록(세대·아이디 목록 지문·사용 기한) → 잠금 해제 → 요약 로그(비밀번호·해시는 남기지 않음)
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import socket
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pydantic import SecretStr

from app.core.config import Settings
from app.core.security import hash_password, verify_password
from app.db.store import DataStore

logger = logging.getLogger(__name__)

DEMO_ROLE = "demo"
SYNC_SOURCE = "demo_accounts"
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,39}$")
EMPTY_MARKERS = {"", "none", "unset", "-"}  # Secret Manager 는 빈 값을 못 넣어 'none' 으로 '계정 없음'을 표시
SPECIALS = re.compile(r"[^A-Za-z0-9]")


@dataclass(frozen=True)
class DemoAccount:
    """설정에 적힌 데모 계정 하나(비밀번호는 repr·로그에 나오지 않음)."""

    username: str
    password: SecretStr = field(repr=False)


@dataclass
class SyncReport:
    """동기화 결과 요약(아이디만 담음 — 비밀번호·해시 없음)."""

    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    reactivated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)
    rejected_weak: list[str] = field(default_factory=list)
    skipped_invalid: int = 0
    skipped_reason: str = ""
    generation: int = 0

    @property
    def active(self) -> list[str]:
        """이번 설정으로 로그인할 수 있는 계정."""
        return sorted(self.created + self.updated + self.reactivated + self.unchanged)


def parse_accounts(settings: Settings) -> tuple[list[DemoAccount], int]:
    """설정에서 데모 계정 목록을 읽습니다.

    ``DEMO_USERNAME``/``DEMO_PASSWORD``(예전 방식, 비밀번호가 있을 때만)를 먼저 넣고 ``DEMO_ACCOUNTS`` 를 덧붙입니다.
    같은 아이디가 또 나오면 뒤의 값이 이깁니다. 비밀번호에는 ``:`` 가 들어가도 되지만 콤마·줄바꿈은 안 됩니다.

    Args:
        settings: 앱 설정.

    Returns:
        (계정 목록, 형식이 틀려 건너뛴 항목 수). 틀린 항목의 내용은 로그에 남기지 않습니다(비밀번호일 수 있음).
    """
    accounts: dict[str, DemoAccount] = {}
    invalid = 0
    try:
        legacy = settings.demo_password.get_secret_value()
        if legacy and settings.demo_username.strip():
            if USERNAME_RE.match(settings.demo_username.strip()):
                accounts[settings.demo_username.strip()] = DemoAccount(settings.demo_username.strip(), SecretStr(legacy))
            else:
                invalid += 1
        raw = settings.demo_accounts.get_secret_value().strip()
        if raw.lower() not in EMPTY_MARKERS:
            for item in re.split(r"[,\n\r]+", raw):
                item = item.strip()
                if not item:
                    continue
                username, sep, password = item.partition(":")
                username = username.strip()
                if not sep or not password or not USERNAME_RE.match(username):
                    invalid += 1
                    continue
                accounts[username] = DemoAccount(username, SecretStr(password))
        return list(accounts.values()), invalid
    except Exception:
        logger.exception("데모 계정 설정 읽기 실패 — 데모 계정 없이 진행")
        return [], invalid
    finally:
        logger.debug("데모 계정 설정 읽기 끝(%d개, 형식 오류 %d개)", len(accounts), invalid)


def password_weaknesses(password: str) -> list[str]:
    """비밀번호 조합 규칙 위반 사유(없으면 빈 목록).

    기준(시큐어코딩 가이드 '취약한 패스워드 허용' — 숫자·영문·특수문자 혼합, 숫자만은 취약):
    문자 종류(영문 대·소문자를 하나로 보고 영문·숫자·특수) 3가지 이상이면 8자 이상, 2가지면 10자 이상.

    Args:
        password: 검사할 비밀번호(로그에 남기지 않음).

    Returns:
        사유 코드 목록: ``TOO_SHORT``, ``TOO_FEW_KINDS``, ``REPEATED``.
    """
    reasons: list[str] = []
    kinds = sum(bool(p.search(password)) for p in (re.compile(r"[A-Za-z]"), re.compile(r"[0-9]"), SPECIALS))
    if kinds < 2:
        reasons.append("TOO_FEW_KINDS")
    min_len = 8 if kinds >= 3 else 10
    if len(password) < min_len:
        reasons.append("TOO_SHORT")
    if password and len(set(password)) == 1:
        reasons.append("REPEATED")
    return reasons


def fingerprint(usernames: list[str]) -> str:
    """아이디 목록 지문(비밀번호 제외) — 어떤 설정이 반영됐는지 비교용."""
    return hashlib.sha256("\n".join(sorted(usernames)).encode()).hexdigest()[:16]


def display_name(username: str, settings: Settings) -> str:
    """로그에 쓸 아이디: 설정에 있는 데모 아이디는 그대로(운영자가 정한 이름), 그 밖은 가림(개인정보일 수 있음)."""
    accounts, _ = parse_accounts(settings)
    if username in {a.username for a in accounts}:
        return username
    return (username[:2] + "***") if username else "-"


def demo_login_expired(settings: Settings, now: datetime | None = None) -> bool:
    """데모 계정 사용 기한이 지났는지. 기한 형식이 틀리면 True(fail-closed — 약한 비밀번호 계정을 열어 두지 않음)."""
    try:
        expires = settings.demo_accounts_expire_at_utc
    except ValueError:
        logger.error("DEMO_ACCOUNTS_EXPIRE_AT 형식 오류 — 데모 계정 로그인을 막습니다(예: 2027-01-31)")
        return True
    if expires is None:
        return False
    return (now or datetime.now(timezone.utc)) > expires


class DemoAccountProvisioner:
    """설정의 데모 계정을 ``users`` 표에 맞춥니다(멱등 — 몇 번을 돌려도 결과가 같음).

    Args:
        settings: 앱 설정.
        lock_timeout_s: 다른 인스턴스가 동기화 중일 때 기다릴 최대 초.
    """

    def __init__(self, settings: Settings, lock_timeout_s: float = 10.0) -> None:
        """설정과 잠금 대기 시간."""
        self.settings = settings
        self.lock_timeout_s = lock_timeout_s

    # ── 템플릿: 순서 고정 ─────────────────────────────────────────
    def sync(self, store: DataStore) -> SyncReport:
        """1 읽기 → 2 비밀번호 규칙 → 3 잠금·세대 확인 → 4 반영 → 5 빠진 계정 끄기 → 6 기록·요약.

        Args:
            store: 저장소(MySQL 또는 메모리).

        Returns:
            SyncReport: 동기화 결과(비밀번호 없음).
        """
        report = SyncReport(generation=self.settings.demo_accounts_version)
        try:
            accounts, report.skipped_invalid = parse_accounts(self.settings)
            accounts = self._screen(accounts, report)
            with store.account_sync_lock(self.lock_timeout_s) as locked:
                if not locked:
                    report.skipped_reason = "LOCK_TIMEOUT"
                    return report
                if not self._is_current(store, report):
                    return report
                self._apply(store, accounts, report)
                self._retire(store, {a.username for a in accounts}, report)
                self._record(store, report)
            return report
        except Exception:
            logger.exception("데모 계정 동기화 실패 — 기존 계정 상태 그대로 서버를 띄웁니다")
            report.skipped_reason = report.skipped_reason or "ERROR"
            return report
        finally:
            self._log(report)

    # ── 단계 ─────────────────────────────────────────────────────
    def _screen(self, accounts: list[DemoAccount], report: SyncReport) -> list[DemoAccount]:
        """2단계: 약한 비밀번호는 허용 설정일 때만 통과(거절된 계정은 5단계에서 꺼짐)."""
        allowed = self.settings.weak_demo_password_allowed
        kept: list[DemoAccount] = []
        for account in accounts:
            if password_weaknesses(account.password.get_secret_value()) and not allowed:
                report.rejected_weak.append(account.username)
                continue
            kept.append(account)
        return kept

    def _is_current(self, store: DataStore, report: SyncReport) -> bool:
        """3단계: DB 에 더 새 세대가 반영돼 있으면(배포 중 옛 리비전) 바꾸지 않습니다."""
        last = store.get_account_sync(SYNC_SOURCE)
        if last and int(last.get("generation") or 0) > self.settings.demo_accounts_version:
            report.skipped_reason = f"NEWER_IN_DB:{int(last['generation'])}"
            return False
        return True

    def _apply(self, store: DataStore, accounts: list[DemoAccount], report: SyncReport) -> None:
        """4단계: 없으면 만들고, 비밀번호가 바뀌었으면 새 해시, 꺼져 있으면 다시 켬(그대로면 아무것도 안 씀)."""
        for account in accounts:
            plain = account.password.get_secret_value()
            user = store.get_user(account.username)
            if user is None:
                store.upsert_user(account.username, hash_password(plain), DEMO_ROLE)
                store.set_user_active(account.username, True)
                report.created.append(account.username)
            elif not verify_password(plain, user.get("password_hash") or ""):
                store.upsert_user(account.username, hash_password(plain), DEMO_ROLE)
                store.set_user_active(account.username, True)  # 비밀번호를 바꿨으면 잠금도 풂
                report.updated.append(account.username)
            elif not int(user.get("is_active", 1) or 0):
                store.set_user_active(account.username, True)
                report.reactivated.append(account.username)
            else:
                report.unchanged.append(account.username)

    def _retire(self, store: DataStore, keep: set[str], report: SyncReport) -> None:
        """5단계: 설정에서 빠졌거나 거절된 데모 계정을 끕니다(지우지 않음 — 기록 보존, 다시 넣으면 켜짐)."""
        for row in store.list_users(DEMO_ROLE):
            if row["username"] not in keep and int(row.get("is_active", 1) or 0):
                store.set_user_active(row["username"], False)
                report.deactivated.append(row["username"])

    def _record(self, store: DataStore, report: SyncReport) -> None:
        """6단계: 반영한 세대·지문·기한 기록(운영에서 '어떤 설정이 언제 반영됐나' 확인용)."""
        try:
            expires = self.settings.demo_accounts_expire_at_utc
        except ValueError:
            expires = None
        synced_by = os.environ.get("K_REVISION") or socket.gethostname()
        store.save_account_sync(SYNC_SOURCE, self.settings.demo_accounts_version, fingerprint(report.active),
                                len(report.active), expires, synced_by)

    def _log(self, report: SyncReport) -> None:
        """요약 로그(아이디만). 약한 비밀번호 거절·기한·형식 오류는 경고로 눈에 띄게."""
        if report.skipped_reason:
            if report.skipped_reason != "ERROR":
                logger.warning("데모 계정 동기화 건너뜀(%s, 이 서버 세대=%d) — 다른 인스턴스가 맡았거나 DB 에 더 새 설정이 "
                               "이미 반영돼 있어요. 로그인은 DB 의 계정 상태를 따릅니다", report.skipped_reason,
                               report.generation)
            return
        logger.info("데모 계정 동기화 세대=%d 로그인 가능=%s 새로=%s 비밀번호 변경=%s 다시 켬=%s 끔=%s",
                    report.generation, report.active, report.created, report.updated, report.reactivated,
                    report.deactivated)
        if report.rejected_weak:
            logger.error("약한 비밀번호라 데모 계정을 만들지 않았어요: %s — 운영에서 쓰려면 DEMO_ALLOW_WEAK_PASSWORD=true "
                         "와 DEMO_ACCOUNTS_EXPIRE_AT(사용 기한)를 함께 설정하세요", report.rejected_weak)
        if report.skipped_invalid:
            logger.error("DEMO_ACCOUNTS 형식이 틀린 항목 %d개를 건너뜀('아이디:비밀번호', 콤마 구분, 아이디는 영문·숫자 2~40자)",
                         report.skipped_invalid)
        if not (self.settings.is_production and report.active):
            return
        accounts, _ = parse_accounts(self.settings)
        weak_open = {a.username for a in accounts
                     if a.username in report.active and password_weaknesses(a.password.get_secret_value())}
        if weak_open:
            logger.warning("운영 환경에서 약한 비밀번호 데모 계정 %d개가 열려 있어요(기한: %s) — 주소를 널리 공유하지 마세요",
                           len(weak_open), self.settings.demo_accounts_expire_at or "없음")
        # 운영 정보 탭 권한(2026-12-15 오후): 위험한 것은 '데모 계정'이 아니라 '약한 비밀번호'로 운영 탭이 열리는 것.
        # 강한 비밀번호 계정(예: ops)은 운영 탭 전용으로 허용하고 정보 로그만 남김.
        overlap = set(report.active) & self.settings.ops_usernames_set
        weak_ops = sorted(overlap & weak_open)
        if weak_ops:
            logger.error("약한 비밀번호 데모 계정 %s 이(가) OPS_USERNAMES 에도 있어요 — 운영 정보 탭(연동 상태·웹크롤러·공공 데이터)이 "
                         "짐작하기 쉬운 비밀번호로 열립니다. 운영 탭은 강한 비밀번호 계정으로 따로 주세요", weak_ops)
        if overlap - weak_open:
            logger.info("운영 정보 탭 계정(강한 비밀번호, 데모 사용 기한 함께 적용): %s", sorted(overlap - weak_open))
