#!/usr/bin/env python3
"""배포 전 `.env` 사전 점검 — Docker Compose(운영 모드)·로컬 실행이 **켜지기 전에** 실패 원인을 찾습니다(2026-12-15).

왜 필요한가요?
    2026-12-15 Docker Compose 기동이 ``RuntimeError: 운영 환경에서 MySQL 연결은 필수입니다`` 로 멈췄습니다.
    원인은 코드가 아니라 설정이었습니다.
      ① ``MYSQL_UNIX_SOCKET=   # Cloud SQL…`` → 주석 글자가 값이 되어 없는 소켓 파일로 접속
      ② MySQL 컨테이너는 셸의 MYSQL_PASSWORD, API 는 .env 의 change-me → 1045 접근 거부
      ③ 운영 모드인데 JWT_SECRET·API_KEYS 가 공개된 예시 값(change-me…) → 토큰 위조 가능
    빌드(약 2~3분)를 기다린 뒤 로그를 뒤져 찾는 대신, 몇 초 안에 줄 번호와 고치는 방법을 알려 줍니다.

무엇을 보나(비밀값은 화면·로그에 출력하지 않음 — 키 이름과 길이만)
    - 파일: ``KEY=   # 설명`` 줄(주석이 값이 됨), 중복 키, BOM, ``$``(Compose 가 셸 변수로 바꿈), 파일 권한
    - 운영 모드: JWT_SECRET(예시 값·32자 미만), API_KEYS(예시 값), MYSQL_PASSWORD, CORS ``*``
    - 데모 계정: 몇 개가 로그인 가능한지, 운영에서 약한 비밀번호(0000) 허용 여부, 사용 기한 형식·지남
    - Compose: ``docker compose config --format json`` 결과로 API 컨테이너가 **실제로 받는 값** —
      소켓이 비었는지, MySQL 계정·비밀번호가 mysql 서비스와 같은지, 포트가 모든 네트워크에 열렸는지
    - MCP(--mcp): 외부 접속 토큰, MCP 가 쓰는 API 키가 API_KEYS 에 있는지

사용
    python3 deploy/local/env_check.py --env-file backend/.env                     # 파일만(도커 없이)
    docker compose config --format json | python3 deploy/local/env_check.py --compose-json -   # 컨테이너가 받는 값까지
    python3 deploy/local/env_check.py --fix                                       # 고칠 수 있는 것 고치기(백업 남김)

종료 코드: 0 문제 없음(경고만 있을 수 있음) · 1 오류 있음 · 2 사용법·파일 문제
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import secrets
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gcp"))
from envfile import (
    EnvFile,
    compose_interpolates,
    fix_comment_lines,
    parse_env_text,
    set_value,
)
from verify_login import parse_accounts

logger = logging.getLogger("aidul.deploy.env_check")

MCP_PREFIX = "AIDUL_MCP_"
JWT_MIN = 32
KST = dt.timezone(dt.timedelta(hours=9))
SPECIALS = re.compile(r"[^A-Za-z0-9]")  # backend/app/services/demo_accounts.py 와 같은 규칙
TRUE_WORDS = {"1", "true", "yes", "on"}
FALSE_WORDS = {"0", "false", "no", "off"}
# 모든 네트워크에 열린 포트로 보는 주소(바인딩하는 코드가 아니라 검사용 문자열)
ALL_INTERFACES = frozenset({"", "0.0.0.0", "::"})  # nosec B104


@dataclass(frozen=True)
class Finding:
    """점검 결과 한 줄.

    Attributes:
        level: ``error``(켜지지 않거나 로그인 안 됨) · ``warn``(동작은 하지만 위험·혼란) · ``ok``.
        code: 짧은 코드(문서 표와 맞춤).
        message: 무엇이 문제인지(비밀값 없음).
        hint: 고치는 방법.
    """

    level: str
    code: str
    message: str
    hint: str = ""


def password_weaknesses(password: str) -> list[str]:
    """앱(``app/services/demo_accounts.py``)과 같은 비밀번호 조합 규칙(사유 코드 목록, 없으면 빈 목록)."""
    reasons: list[str] = []
    kinds = sum(bool(p.search(password)) for p in (re.compile(r"[A-Za-z]"), re.compile(r"[0-9]"), SPECIALS))
    if kinds < 2:
        reasons.append("TOO_FEW_KINDS")
    if len(password) < (8 if kinds >= 3 else 10):
        reasons.append("TOO_SHORT")
    if password and len(set(password)) == 1:
        reasons.append("REPEATED")
    return reasons


def _bool_or_none(raw: str | None) -> bool | None:
    """'true'·'false'·빈 값 → True·False·None(앱의 DEMO_ALLOW_WEAK_PASSWORD 해석과 같음)."""
    value = (raw or "").strip().lower()
    if value in TRUE_WORDS:
        return True
    if value in FALSE_WORDS:
        return False
    return None


def _expiry_utc(raw: str) -> tuple[dt.datetime | None, bool]:
    """DEMO_ACCOUNTS_EXPIRE_AT → (UTC 시각 또는 None, 형식이 맞는지). 앱 규칙: 날짜면 그날 한국 시각 23:59:59."""
    text = (raw or "").strip()
    if text.lower() in {"", "none", "-"}:
        return None, True
    try:
        if len(text) == 10:
            day = dt.date.fromisoformat(text)
            return dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=KST).astimezone(dt.timezone.utc), True
        moment = dt.datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=KST)
        return moment.astimezone(dt.timezone.utc), True
    except ValueError:
        return None, False


def compose_service_env(compose: dict[str, Any], service: str) -> dict[str, str]:
    """``docker compose config --format json`` 에서 서비스 환경 변수(컨테이너가 받는 최종 값, Dockerfile ENV 제외)."""
    env = ((compose.get("services") or {}).get(service) or {}).get("environment") or {}
    if isinstance(env, list):  # 목록 형식(KEY=VALUE)도 처리
        env = dict(item.split("=", 1) if "=" in item else (item, "") for item in env)
    return {str(k): "" if v is None else str(v) for k, v in env.items()}


def published_ips(compose: dict[str, Any], service: str) -> list[str]:
    """서비스가 호스트에 여는 포트의 주소 목록(빈 문자열 = 모든 네트워크)."""
    ports = ((compose.get("services") or {}).get(service) or {}).get("ports") or []
    out: list[str] = []
    for port in ports:
        if isinstance(port, dict):
            out.append(str(port.get("host_ip") or ""))
        else:  # "127.0.0.1:8080:8080" 같은 짧은 형식
            parts = str(port).split(":")
            out.append(parts[0] if len(parts) == 3 else "")
    return out


class EnvChecker:
    """점검 규칙을 순서대로 적용합니다(규칙마다 메서드 하나, 결과는 ``Finding`` 목록).

    Args:
        env_path: backend/.env 경로.
        env_text: 파일 내용.
        compose: ``docker compose config --format json`` 결과(없으면 파일만 점검).
        mcp: MCP 프로필까지 점검할지.
        target: ``compose``(운영 모드 컨테이너) 또는 ``local``(uvicorn 이 .env 를 직접 읽음).
    """

    def __init__(self, env_path: Path, env_text: str, compose: dict[str, Any] | None = None,
                 mcp: bool = False, target: str = "compose") -> None:
        self.env_path = env_path
        self.parsed: EnvFile = parse_env_text(env_text)
        self.file_values = self.parsed.as_dict()
        self.compose = compose
        self.mcp = mcp
        self.target = target
        self.findings: list[Finding] = []
        self.effective = self._effective_env()

    # ── 준비 ─────────────────────────────────────────────────
    def _effective_env(self) -> dict[str, str]:
        """앱이 실제로 받는 값. Compose 결과가 있으면 그것, 없으면 파일 + docker-compose.yml 의 덮어쓰기 규칙."""
        if self.compose is not None:
            env = compose_service_env(self.compose, "api")
            if env:
                return env
        values = dict(self.file_values)
        if self.target == "compose":
            values.update({
                "ENV": os.environ.get("ENV") or "production",
                "MYSQL_UNIX_SOCKET": "",
                "MYSQL_PASSWORD": os.environ.get("MYSQL_PASSWORD", ""),
                "MYSQL_USER": os.environ.get("MYSQL_USER") or "aidul",
                "MYSQL_DATABASE": os.environ.get("MYSQL_DATABASE") or "aidul",
            })
        return values

    def add(self, level: str, code: str, message: str, hint: str = "") -> None:
        """결과 한 줄 추가(로그에는 코드만)."""
        self.findings.append(Finding(level, code, message, hint))
        logger.debug("점검 %s %s", level, code)

    @property
    def production(self) -> bool:
        """운영 모드인지(ENV=production)."""
        return self.effective.get("ENV", "development").strip().lower() == "production"

    # ── 규칙 ─────────────────────────────────────────────────
    def check_file(self) -> None:
        """파일 형식: 주석이 값이 된 줄·중복 키·BOM·$·권한."""
        bad = [line for line in self.parsed.lines if line.comment_as_value]
        if bad:
            where = ", ".join(f"{line.key}({line.lineno}줄)" for line in bad)
            self.add("error", "E01", f"줄 끝 주석이 값으로 들어간 줄 {len(bad)}개 — 앱·Compose 가 '# 설명' 글자를 값으로 읽어요: {where}",
                     "설명을 윗줄로 옮기고 'KEY=' 만 남기세요(./deploy/local/compose.sh fix 가 자동으로 고침)")
        else:
            self.add("ok", "E01", "줄 끝 주석이 값으로 들어간 줄 없음")
        for key in self.parsed.duplicates():
            self.add("warn", "W01", f"{key} 가 두 번 이상 있어요(마지막 줄 값이 쓰임)", "하나만 남기세요")
        if self.parsed.bom:
            self.add("warn", "W02", "파일 앞에 BOM 이 있어요(메모장 저장)", "VS Code 에서 'UTF-8'(BOM 없음)으로 다시 저장")
        if self.target == "compose":
            for line in self.parsed.lines:
                if compose_interpolates(line):
                    self.add("warn", "W03", f"{line.key}({line.lineno}번째 줄) 값에 '$' 가 있어요 — Compose 가 셸 변수로 바꿔 "
                             "로컬 실행과 값이 달라져요", "작은따옴표로 감싸거나 '$' 를 '$$' 로")
        topic = next((line for line in self.parsed.lines if line.key == "TOPIC_CLASSIFIER_PATH"), None)
        if topic is not None and not topic.value:
            self.add("warn", "W05", f"TOPIC_CLASSIFIER_PATH({topic.lineno}줄)가 빈 값 — '현재 폴더'로 읽혀 켜질 때 "
                     "'주제 분류기 로드 실패' 오류 로그가 남아요(추천은 규칙 기반으로 정상)",
                     "쓰지 않으면 줄 앞에 # 를 붙이세요(compose.sh fix 가 함께 함)")
        self._check_permissions()

    def _check_permissions(self) -> None:
        """비밀값 파일 권한(시큐어코딩 '중요한 자원에 대한 잘못된 권한 설정')."""
        try:
            mode = self.env_path.stat().st_mode
            if os.name != "posix" or self.env_path.name.endswith(".example"):  # 예시 파일은 비밀값이 아님
                return
            if str(self.env_path.resolve()).startswith("/mnt/"):
                self.add("warn", "W04", f"{self.env_path} 가 윈도 드라이브(/mnt/…)에 있어 권한(600)이 적용되지 않아요",
                         "이 파일을 메신저·메일·저장소로 공유하지 마세요(.gitignore·.dockerignore 에는 이미 빠져 있음)")
            elif mode & (stat.S_IRWXG | stat.S_IRWXO):
                self.add("warn", "W04", f"{self.env_path} 를 다른 사용자도 읽을 수 있어요", f"chmod 600 {self.env_path} (fix 가 함께 함)")
        except OSError:
            logger.warning("권한 확인 실패: %s", self.env_path)

    def check_secrets(self) -> None:
        """운영 모드 필수 비밀값(앱 config.py 와 같은 기준 + 예시 값 거부)."""
        if not self.production:
            self.add("ok", "S00", f"실행 환경 {self.effective.get('ENV', 'development')} — 운영 비밀값 검사는 건너뜀")
            return
        jwt = self.effective.get("JWT_SECRET", "")
        if not jwt:
            self.add("error", "S01", "JWT_SECRET 이 비어 있어요 — 운영 모드는 켜지지 않아요", "compose.sh fix")
        elif len(jwt) < JWT_MIN or jwt.lower().startswith("change-me"):
            self.add("error", "S01", f"JWT_SECRET 이 예시 값이거나 짧아요({len(jwt)}자) — 누구나 로그인 토큰을 위조할 수 있어 서버가 거부해요",
                     "compose.sh fix (무작위 64자 생성)")
        else:
            self.add("ok", "S01", f"JWT_SECRET {len(jwt)}자")
        keys = [k.strip() for k in self.effective.get("API_KEYS", "").split(",") if k.strip()]
        if not keys:
            self.add("error", "S02", "API_KEYS 가 비어 있어요 — 운영 모드는 켜지지 않아요", "compose.sh fix")
        elif any(k.lower().startswith("change-me") for k in keys):
            self.add("error", "S02", "API_KEYS 에 예시 값(change-me…)이 있어요 — 저장소를 본 누구나 서비스 키로 호출 가능",
                     "compose.sh fix (무작위 키 생성, MCP 키도 같이 맞춤)")
        else:
            self.add("ok", "S02", f"API_KEYS {len(keys)}개")
        if not self.effective.get("MYSQL_PASSWORD"):
            self.add("error", "S03", "MYSQL_PASSWORD 가 비어 있어요",
                     "Compose: export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호> 를 먼저")
        if "*" in self.effective.get("CORS_ORIGINS", ""):
            self.add("error", "S04", "운영 모드에서 CORS_ORIGINS='*' 는 거부돼요", "접속 주소만 적으세요")

    def check_demo_accounts(self) -> None:
        """데모 계정: 개수·약한 비밀번호 허용·사용 기한(앱의 DemoAccountProvisioner 와 같은 기준)."""
        env = self.effective
        accounts = parse_accounts(env.get("DEMO_USERNAME", "demo"), env.get("DEMO_PASSWORD", ""), env.get("DEMO_ACCOUNTS", ""))
        names = ", ".join(a.username for a in accounts)
        if not accounts:
            self.add("warn", "D01", "로그인할 데모 계정이 0개예요", "DEMO_PASSWORD=0000 · DEMO_ACCOUNTS=demo1:0000,demo2:0000,demo3:0000")
            return
        weak = [a.username for a in accounts if password_weaknesses(a.password)]
        allow = _bool_or_none(env.get("DEMO_ALLOW_WEAK_PASSWORD"))
        allowed = allow if allow is not None else not self.production
        if weak and not allowed:
            self.add("error", "D02", f"약한 비밀번호 계정 {len(weak)}개({', '.join(weak)})가 이 실행 환경에서 거부돼 로그인 401 이 돼요",
                     "시연용이면 DEMO_ALLOW_WEAK_PASSWORD=true, 아니면 강한 비밀번호로")
            ready = [a.username for a in accounts if a.username not in weak]
        else:
            ready = [a.username for a in accounts]
            if weak:
                self.add("warn", "D02", f"약한 비밀번호(예: 0000) 계정 {len(weak)}개를 허용 중 — 주소를 아는 사람은 누구나 로그인",
                         "시연 뒤 DEMO_ACCOUNTS=none · 운영은 사용 기한(DEMO_ACCOUNTS_EXPIRE_AT)")
        expires, valid = _expiry_utc(env.get("DEMO_ACCOUNTS_EXPIRE_AT", ""))
        if not valid:
            self.add("error", "D03", "DEMO_ACCOUNTS_EXPIRE_AT 형식이 틀려요 — 데모 로그인이 모두 거부돼요(403)", "YYYY-MM-DD 또는 none")
            ready = []
        elif expires is not None and expires < dt.datetime.now(dt.timezone.utc):
            self.add("warn", "D03", "데모 계정 사용 기한이 지났어요 — 로그인하면 403 '사용 기간이 끝났어요'", "기한을 늘리거나 비우세요")
            ready = []
        self._check_ops_users(env, accounts, set(weak))
        self.add("ok" if ready else "warn", "D00", f"데모 계정 {len(accounts)}개({names}) 중 로그인 가능 {len(ready)}개")

    def _check_ops_users(self, env: dict[str, str], accounts: list, weak: set[str]) -> None:
        """운영 정보 탭(연동 상태·웹크롤러·공공 데이터) 권한 — 약한 비밀번호 계정에 주지 않았는지(운영 모드만).

        데모 계정이라도 비밀번호가 강하면 운영 탭 전용 계정으로 쓸 수 있습니다(데모 사용 기한은 함께 적용).
        """
        ops = {u.strip() for u in env.get("OPS_USERNAMES", "").split(",") if u.strip()}
        if not self.production or not ops:
            return
        names = {a.username for a in accounts}
        weak_ops = sorted(ops & weak)
        strong_ops = sorted((ops & names) - weak)
        if weak_ops:
            self.add("warn", "D04", f"약한 비밀번호 계정 {', '.join(weak_ops)} 이(가) OPS_USERNAMES 에 있어 운영 정보 탭"
                     "(연동 상태·웹크롤러·공공 데이터)이 짐작하기 쉬운 비밀번호로 열려요",
                     "운영 탭은 강한 비밀번호 계정으로 따로: ./deploy/local/compose.sh ops-account (아이디 ops)")
        if strong_ops:
            self.add("ok", "D04", f"운영 탭 계정 {', '.join(strong_ops)}(강한 비밀번호)")
        missing = sorted(ops - names)
        if missing:
            self.add("warn", "D05", f"OPS_USERNAMES 의 {', '.join(missing)} 은(는) 데모 계정 목록에 없어요 — 따로 만든 계정이 "
                     "아니면 운영 정보 탭을 볼 사람이 없어요", "./deploy/local/compose.sh ops-account 로 만들거나 OPS_USERNAMES 정리")

    def check_compose(self) -> None:
        """Compose 결과: API·워커가 MySQL 컨테이너와 같은 계정으로, TCP 로 접속하는지 + 포트 노출."""
        if self.compose is None:
            if self.target == "compose":
                self.add("warn", "C00", "docker compose config 결과 없이 파일만 점검했어요",
                         "./deploy/local/compose.sh check 가 컨테이너 값까지 봅니다")
            return
        mysql_env = compose_service_env(self.compose, "mysql")
        for service in ("api", "worker"):
            env = compose_service_env(self.compose, service)
            if not env:
                continue
            if env.get("MYSQL_UNIX_SOCKET", ""):
                self.add("error", "C01", f"{service}: MYSQL_UNIX_SOCKET 이 비어 있지 않아요 → 소켓 파일로 접속하다 'Errno 2' 로 멈춰요",
                         "docker-compose.yml(2026-12-15 판)으로 바꾸거나 .env 의 그 줄을 비우세요")
            differ = [key for key in ("MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE")
                      if mysql_env and env.get(key, "") != mysql_env.get(key, "")]
            if differ:
                self.add("error", "C02", f"{service}: {', '.join(differ)} 가 mysql 컨테이너와 달라요 → 1045 Access denied",
                         "docker-compose.yml(2026-12-15 판)은 둘 다 셸의 MYSQL_* 를 씀")
        if not any(f.code in {"C01", "C02"} for f in self.findings):
            self.add("ok", "C01", "API·워커 → MySQL 컨테이너 접속값 일치(TCP)")
        weak = any(f.code == "D02" for f in self.findings)
        for ip in published_ips(self.compose, "api"):
            if ip in ALL_INTERFACES:
                self.add("warn", "C03", "8080 포트가 모든 네트워크에 열려 있어요" + (" — 같은 망 누구나 0000 으로 로그인" if weak else ""),
                         "이 PC 에서만 쓰려면 AIDUL_BIND_ADDR 를 비우세요(기본 127.0.0.1)")

    def check_mcp(self) -> None:
        """MCP 프로필(streamable-http): 외부 접속 토큰과 API 키 짝."""
        if not self.mcp:
            return
        env = dict(self.file_values)
        if self.compose is not None:
            env.update(compose_service_env(self.compose, "mcp"))
        tokens = [t.strip() for t in env.get(f"{MCP_PREFIX}ACCESS_TOKENS", "").split(",") if t.strip()]
        if not tokens:
            self.add("error", "M01", f"{MCP_PREFIX}ACCESS_TOKENS 가 비어 있어 MCP 컨테이너가 바로 꺼져요", "compose.sh fix --mcp")
        elif any(len(t) < JWT_MIN or t.startswith("#") for t in tokens):
            self.add("error", "M01", f"{MCP_PREFIX}ACCESS_TOKENS 가 32자보다 짧거나 주석 글자예요", "compose.sh fix --mcp")
        else:
            self.add("ok", "M01", f"MCP 접속 토큰 {len(tokens)}개")
        api_keys = {k.strip() for k in self.effective.get("API_KEYS", "").split(",") if k.strip()}
        if env.get(f"{MCP_PREFIX}API_KEY", "") not in api_keys:
            self.add("error", "M02", f"{MCP_PREFIX}API_KEY 가 API_KEYS 에 없어 MCP → API 호출이 403", "compose.sh fix --mcp")

    def run(self) -> list[Finding]:
        """모든 규칙을 순서대로 적용합니다."""
        try:
            self.check_file()
            self.check_secrets()
            self.check_demo_accounts()
            self.check_compose()
            self.check_mcp()
            return self.findings
        except Exception:
            logger.exception("사전 점검 중 오류")
            raise
        finally:
            logger.debug("사전 점검 끝: %d건", len(self.findings))


def apply_fixes(env_path: Path, mcp: bool) -> list[str]:
    """고칠 수 있는 것을 고칩니다(먼저 백업). 값은 화면에 출력하지 않고 바꾼 키 이름만 돌려줍니다.

    고치는 것: 줄 끝 주석이 값이 된 줄 · JWT_SECRET(예시·짧음) · API_KEYS(예시) + MCP 키 맞추기 ·
    (--mcp) MCP 접속 토큰 · 파일 권한 600. 무작위 값은 ``secrets`` 모듈(시큐어코딩 '적절하지 않은 난수 값').
    """
    changed: list[str] = []
    text = env_path.read_text(encoding="utf-8")
    backup = env_path.with_name(f"{env_path.name}.bak-{dt.datetime.now(KST):%Y%m%d-%H%M%S}")
    tmp = env_path.with_name(f".{env_path.name}.tmp")
    try:
        new, fixed = fix_comment_lines(text)
        changed += [f"{key}(주석을 윗줄로)" for key in fixed]
        rows = new.splitlines(keepends=True)
        for idx, row in enumerate(rows):  # 빈 TOPIC_CLASSIFIER_PATH= → 주석(기본 꺼짐과 같은 뜻, 오류 로그만 없앰)
            if re.fullmatch(r"TOPIC_CLASSIFIER_PATH=[ \t]*\r?\n?", row):
                rows[idx] = "# " + row
                changed.append("TOPIC_CLASSIFIER_PATH(빈 값 → 주석)")
        new = "".join(rows)
        values = parse_env_text(new).as_dict()
        jwt = values.get("JWT_SECRET", "")
        if len(jwt) < JWT_MIN or jwt.lower().startswith("change-me"):
            new = set_value(new, "JWT_SECRET", secrets.token_urlsafe(48))
            changed.append("JWT_SECRET(무작위 64자)")
        keys = [k.strip() for k in values.get("API_KEYS", "").split(",") if k.strip()]
        if not keys or any(k.lower().startswith("change-me") for k in keys):
            fresh = secrets.token_hex(24)
            new = set_value(new, "API_KEYS", fresh)
            changed.append("API_KEYS(무작위 48자)")
            keys = [fresh]
        if values.get(f"{MCP_PREFIX}API_KEY", "") not in keys:
            new = set_value(new, f"{MCP_PREFIX}API_KEY", keys[0])
            changed.append(f"{MCP_PREFIX}API_KEY(API_KEYS 와 맞춤)")
        tokens = [t.strip() for t in values.get(f"{MCP_PREFIX}ACCESS_TOKENS", "").split(",") if t.strip()]
        if mcp and (not tokens or any(len(t) < JWT_MIN for t in tokens)):
            new = set_value(new, f"{MCP_PREFIX}ACCESS_TOKENS", secrets.token_urlsafe(32))
            changed.append(f"{MCP_PREFIX}ACCESS_TOKENS(무작위 43자)")
        if new != text:
            backup.write_text(text, encoding="utf-8")
            tmp.write_text(new, encoding="utf-8")
            os.replace(tmp, env_path)
            for path in (env_path, backup):
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    logger.debug("권한 변경 불가(윈도 드라이브 등): %s", path)
            changed.append(f"백업: {backup.name}")
        return changed
    except Exception:
        logger.exception(".env 고치기 실패 — 원본은 그대로예요")
        raise
    finally:
        if tmp.exists():
            tmp.unlink()


def add_ops_account(env_path: Path, ops_id: str) -> list[str]:
    """운영 정보 탭 전용 계정을 만듭니다: DEMO_ACCOUNTS 에 '아이디:무작위 비밀번호'(바꿔치기 또는 추가),
    OPS_USERNAMES 에서 약한 비밀번호 계정을 빼고 이 아이디를 넣음. 먼저 백업, 비밀번호는 출력하지 않음.

    Args:
        env_path: backend/.env 경로.
        ops_id: 아이디(영문·숫자 2~40자, 앱의 아이디 규칙).

    Returns:
        바꾼 내용 설명(키·아이디만).
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,39}", ops_id):
        raise ValueError("아이디는 영문·숫자로 시작하는 2~40자(영문·숫자·_ . -)여야 해요")
    text = env_path.read_text(encoding="utf-8")
    values = parse_env_text(text).as_dict()
    backup = env_path.with_name(f"{env_path.name}.bak-{dt.datetime.now(KST):%Y%m%d-%H%M%S}")
    tmp = env_path.with_name(f".{env_path.name}.tmp")
    changed: list[str] = []
    try:
        password = secrets.token_urlsafe(15)  # 20자 영문 대소문자·숫자·-_ (앱 비밀번호 규칙 통과)
        while password_weaknesses(password):
            password = secrets.token_urlsafe(15)
        items = [item.strip() for item in re.split(r"[,\n\r]+", values.get("DEMO_ACCOUNTS", "")) if item.strip()]
        if len(items) == 1 and items[0].lower() in {"none", "unset", "-"}:
            items = []
        kept = [item for item in items if item.partition(":")[0].strip() != ops_id]
        new_accounts = ",".join([*kept, f"{ops_id}:{password}"])
        accounts = parse_accounts(values.get("DEMO_USERNAME", "demo"), values.get("DEMO_PASSWORD", ""), new_accounts)
        weak = {a.username for a in accounts if password_weaknesses(a.password)}
        ops = [u.strip() for u in values.get("OPS_USERNAMES", "").split(",") if u.strip()]
        new_ops = [u for u in ops if u not in weak and u != ops_id] + [ops_id]
        removed = [u for u in ops if u in weak]
        new = set_value(text, "DEMO_ACCOUNTS", new_accounts)
        new = set_value(new, "OPS_USERNAMES", ",".join(new_ops))
        backup.write_text(text, encoding="utf-8")
        tmp.write_text(new, encoding="utf-8")
        os.replace(tmp, env_path)
        for path in (env_path, backup):
            try:
                os.chmod(path, 0o600)
            except OSError:
                logger.debug("권한 변경 불가(윈도 드라이브 등): %s", path)
        changed.append(f"DEMO_ACCOUNTS 에 {ops_id}(무작위 20자 비밀번호){' 바꿈' if len(kept) < len(items) else ' 추가'}")
        changed.append(f"OPS_USERNAMES={','.join(new_ops)}" + (f"(약한 비밀번호 계정 {', '.join(removed)} 뺌)" if removed else ""))
        changed.append(f"백업: {backup.name}")
        logger.info("운영 탭 계정 준비: %s", ops_id)
        return changed
    except Exception:
        logger.exception("운영 탭 계정 만들기 실패 — 원본은 그대로예요")
        raise
    finally:
        if tmp.exists():
            tmp.unlink()


def render(findings: list[Finding], title: str) -> str:
    """사람이 읽는 표(○ 정상 · △ 경고 · × 오류)."""
    mark = {"ok": "○", "warn": "△", "error": "×"}
    rows = [title]
    order = {"error": 0, "warn": 1, "ok": 2}
    for f in sorted(findings, key=lambda x: order[x.level]):
        rows.append(f" {mark[f.level]} [{f.code}] {f.message}")
        if f.hint and f.level != "ok":
            rows.append(f"      → {f.hint}")
    counts = {lvl: sum(1 for f in findings if f.level == lvl) for lvl in ("error", "warn", "ok")}
    rows.append(f"결과: 오류 {counts['error']} · 경고 {counts['warn']} · 정상 {counts['ok']}")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    """명령줄 진입점."""
    parser = argparse.ArgumentParser(description="배포 전 .env 사전 점검(비밀값은 출력하지 않음)")
    parser.add_argument("--env-file", default="backend/.env", help="점검할 .env (기본 backend/.env)")
    parser.add_argument("--compose-json", help="docker compose config --format json 결과 파일(- 는 표준 입력)")
    parser.add_argument("--target", choices=("compose", "local"), default="compose",
                        help="compose: 운영 모드 컨테이너 · local: uvicorn 이 .env 를 직접 읽음")
    parser.add_argument("--mcp", action="store_true", help="MCP 프로필(streamable-http)도 점검")
    parser.add_argument("--fix", action="store_true", help="고칠 수 있는 것 고치기(백업 .env.bak-… 남김)")
    parser.add_argument("--fix-only", action="store_true", help="고치기만 하고 점검표는 출력하지 않음(compose.sh fix 용)")
    parser.add_argument("--ops-account", metavar="아이디", help="운영 정보 탭 전용 강한 비밀번호 계정 만들기(비밀번호는 .env 에만)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    env_path = Path(args.env_file)
    try:
        if not env_path.is_file():
            print(f"× {env_path} 이 없어요 → cp backend/.env.example backend/.env", file=sys.stderr)
            return 2
        if args.ops_account:
            print("바꾼 것: " + ", ".join(add_ops_account(env_path, args.ops_account)))
            return 0
        if args.fix or args.fix_only:
            changed = apply_fixes(env_path, args.mcp)
            print("고친 것: " + (", ".join(changed) if changed else "없음(이미 괜찮아요)"))
            if args.fix_only:
                return 0
        compose = None
        if args.compose_json:
            raw = sys.stdin.read() if args.compose_json == "-" else Path(args.compose_json).read_text(encoding="utf-8")
            compose = json.loads(raw) if raw.strip() else None
        checker = EnvChecker(env_path, env_path.read_text(encoding="utf-8"), compose, args.mcp, args.target)
        findings = checker.run()
        title = f"[사전 점검] {env_path} — {'Docker Compose(운영 모드)' if args.target == 'compose' else '로컬 실행'}"
        print(render(findings, title))
        return 1 if any(f.level == "error" for f in findings) else 0
    except json.JSONDecodeError:
        print("× docker compose config 결과(JSON)를 읽지 못했어요", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"× {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"× 파일을 읽거나 쓰지 못했어요: {exc.__class__.__name__}", file=sys.stderr)
        return 2
    finally:
        logger.debug("env_check 종료")


if __name__ == "__main__":
    sys.exit(main())
