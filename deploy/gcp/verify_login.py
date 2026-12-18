#!/usr/bin/env python3
"""배포 뒤 데모 계정 로그인 확인 — 팀원에게 주소를 알리기 전에 계정마다 실제로 로그인해 봅니다(2026-12-15).

왜 필요한가요?
    배포는 성공(/health 200)했는데 계정 설정이 빠졌거나(Secret Manager 미연결), 약한 비밀번호가 운영에서 거절됐거나,
    사용 기한이 지나 팀원이 로그인하지 못하는 일은 화면을 열어 봐야 알 수 있습니다. 이 스크립트가 계정마다
    ``POST /api/v1/auth/token`` → ``GET /api/v1/auth/me`` 를 해 보고 결과를 표로 보여 줍니다.

보안
    - 비밀번호·토큰은 화면·로그에 남기지 않습니다(아이디와 결과만).
    - 비밀번호는 명령줄 인자로 받지 않습니다(프로세스 목록에 보임). 표준 입력·.env 파일·환경 변수로만 받습니다.
    - 표준 라이브러리만 씁니다(Cloud Shell·Cloud Build 이미지에서 바로 실행).

사용
    # 운영: Secret Manager 값을 표준 입력으로(deploy.sh verify-login 이 이렇게 부름)
    gcloud secrets versions access latest --secret aidul-demo-accounts | python3 deploy/gcp/verify_login.py --base https://…run.app --stdin
    # 로컬: backend/.env 의 DEMO_USERNAME·DEMO_PASSWORD·DEMO_ACCOUNTS 로
    python deploy/gcp/verify_login.py --base http://127.0.0.1:8000 --env-file backend/.env
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("verify_login")
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,39}$")  # app/services/demo_accounts.py 와 같은 규칙
EMPTY_MARKERS = {"", "none", "unset", "-"}
RATE_LIMIT_WAIT_S = 61  # 로그인 속도 제한(IP 당 분당 5회)이 풀릴 때까지
HEALTH_TIMEOUT_S = 120.0  # 첫 /health — Cloud Run 이 0대에서 인스턴스를 켜는 시간(콜드 스타트)까지 기다림
# 확인 주소(2026-12-18 오후): Cloud Run 은 'z 로 끝나는 주소' 일부를 예약해 /healthz 는 Google 프런트엔드가 404 로 답함
# → /health 먼저, 없으면(이 패치 전 이미지·로컬 예전 서버) /healthz
HEALTH_PATHS = ("/health", "/healthz")


@dataclass
class Account:
    """확인할 계정(비밀번호는 repr 에 나오지 않음)."""

    username: str
    password: str = field(repr=False)


@dataclass
class Result:
    """계정 하나의 확인 결과."""

    username: str
    ok: bool
    status: int | str
    message: str


def parse_accounts(legacy_user: str, legacy_password: str, raw: str) -> list[Account]:
    """``DEMO_USERNAME/DEMO_PASSWORD`` + ``DEMO_ACCOUNTS`` 를 앱과 같은 규칙으로 읽습니다(뒤의 값이 이김).

    Args:
        legacy_user: DEMO_USERNAME.
        legacy_password: DEMO_PASSWORD(비면 건너뜀).
        raw: DEMO_ACCOUNTS("아이디:비밀번호" 콤마·줄바꿈 구분).

    Returns:
        계정 목록(형식이 틀린 항목은 건너뜀).
    """
    accounts: dict[str, Account] = {}
    if legacy_password and USERNAME_RE.match(legacy_user.strip()):
        accounts[legacy_user.strip()] = Account(legacy_user.strip(), legacy_password)
    if raw.strip().lower() not in EMPTY_MARKERS:
        for item in re.split(r"[,\n\r]+", raw.strip()):
            username, sep, password = item.strip().partition(":")
            if sep and password and USERNAME_RE.match(username.strip()):
                accounts[username.strip()] = Account(username.strip(), password)
    return list(accounts.values())


def read_env_file(path: Path) -> dict[str, str]:
    """``.env`` 를 앱(python-dotenv)·Docker Compose 와 **같은 규칙**으로 읽습니다(deploy/envfile.py).

    2026-12-15: 예전에는 ``KEY=   # 설명`` 을 빈 값으로 읽어, 앱(주석 글자를 값으로 읽음)과 결과가 달랐습니다.
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from envfile import read_env_values  # deploy/envfile.py(표준 라이브러리만)

        return read_env_values(path.read_text(encoding="utf-8"))
    except OSError:
        logger.error("env 파일을 읽지 못했어요: %s", path)
        raise
    finally:
        logger.debug("env 파일 읽기 끝: %s", path)


def _request(url: str, data: bytes | None = None, headers: dict[str, str] | None = None,
             timeout: float = 15.0) -> tuple[int, dict]:
    """HTTP 요청(http·https 만). 오류 응답도 (상태, 본문) 으로 돌려줌."""
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError("http(s) 주소만 확인할 수 있어요.")
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        # 위에서 http(s) 주소만 허용했으므로 file:// 등 다른 스킴은 열리지 않음
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
            body = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(body) if body.strip().startswith("{") else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except ValueError:
            return exc.code, {}


def wait_health(base: str, timeout: float) -> tuple[str, int]:
    """서비스가 켜질 때까지(최대 timeout 초) 확인 주소를 부르고 (주소, HTTP 상태)를 돌려줍니다.

    /health 가 404 면 /healthz 를 한 번 더(이 패치 전 이미지). 둘 다 404 여도 로그인 확인은 계속합니다
    (Cloud Run 에서 /healthz 404 는 예약 주소 때문이지 서비스 장애가 아님).

    Args:
        base: 서비스 주소(끝 / 없음).
        timeout: 첫 요청을 기다릴 최대 초.

    Returns:
        (확인한 주소, HTTP 상태).

    Raises:
        urllib.error.URLError, TimeoutError, OSError: 접속 자체가 안 될 때.
    """
    path, status = HEALTH_PATHS[0], 0
    try:
        for i, path in enumerate(HEALTH_PATHS):
            status, _ = _request(f"{base}{path}", timeout=timeout if i == 0 else 15.0)
            if status != 404:
                break
        return path, status
    finally:
        logger.debug("확인 주소 %s → %s", path, status)


def check_account(base: str, account: Account) -> Result:
    """로그인 → /me 확인. 429 면 1분 기다렸다 한 번 더."""
    form = urllib.parse.urlencode({"username": account.username, "password": account.password,
                                   "grant_type": "password"}).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    try:
        status, body = _request(f"{base}/api/v1/auth/token", form, headers)
        if status == 429:
            logger.warning("로그인 속도 제한(429) — %d초 기다렸다 다시 시도", RATE_LIMIT_WAIT_S)
            time.sleep(RATE_LIMIT_WAIT_S)
            status, body = _request(f"{base}/api/v1/auth/token", form, headers)
        if status != 200 or "access_token" not in body:
            detail = body.get("detail") if isinstance(body.get("detail"), str) else ""
            return Result(account.username, False, status, detail or "로그인 실패")
        me_status, me = _request(f"{base}/api/v1/auth/me",
                                 headers={"Authorization": f"Bearer {body['access_token']}"})
        if me_status != 200 or me.get("subject") != account.username:
            return Result(account.username, False, me_status, "토큰 확인(/me) 실패")
        return Result(account.username, True, 200, "로그인 성공")
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return Result(account.username, False, "-", f"접속 실패({type(exc).__name__})")
    finally:
        logger.debug("계정 확인 끝: %s", account.username)


def main() -> int:
    """명령줄 진입점. 모두 성공하면 0, 하나라도 실패하면 1, 설정 문제면 2."""
    parser = argparse.ArgumentParser(description="배포 뒤 데모 계정 로그인 확인(비밀번호는 출력하지 않음)")
    parser.add_argument("--base", required=True, help="서비스 주소(예: https://aidul-agent-xxxx.a.run.app)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--stdin", action="store_true", help="표준 입력에서 DEMO_ACCOUNTS 형식으로 읽기")
    source.add_argument("--env-file", type=Path, help="DEMO_USERNAME·DEMO_PASSWORD·DEMO_ACCOUNTS 를 읽을 .env")
    parser.add_argument("--health-timeout", type=float, default=HEALTH_TIMEOUT_S,
                        help=f"첫 /health 를 기다릴 최대 초(기본 {HEALTH_TIMEOUT_S:.0f} — 0대에서 켜지는 시간 포함)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    base = args.base.rstrip("/")
    try:
        if args.stdin:
            accounts = parse_accounts("", "", sys.stdin.read())
        else:
            env = read_env_file(args.env_file) if args.env_file else dict(os.environ)
            accounts = parse_accounts(env.get("DEMO_USERNAME", "demo"), env.get("DEMO_PASSWORD", ""),
                                      env.get("DEMO_ACCOUNTS", ""))
        if not accounts:
            print("확인할 데모 계정이 없어요(DEMO_ACCOUNTS 가 비었거나 형식이 틀림).")
            return 2
        try:
            # 2026-12-15 저녁: demo 프로필(최소 0대)이면 첫 요청에 서버가 켜지느라 수십 초 걸릴 수 있어
            # 15초 만에 '접속 실패'로 끝내지 않고 넉넉히 기다림(로그인 요청은 그 뒤라 기본 15초로 충분)
            path, health = wait_health(base, args.health_timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"서비스 {base} 에 접속하지 못했어요({type(exc).__name__}) — 주소·배포 상태를 먼저 확인하세요.")
            return 2
        print(f"서비스 {base} {path} → {health}")
        results = [check_account(base, a) for a in accounts]
        width = max(len(r.username) for r in results)
        for r in results:
            print(f"  {'○' if r.ok else '×'} {r.username:<{width}}  {r.status}  {r.message}")
        failed = [r.username for r in results if not r.ok]
        print("모두 로그인 성공 — 팀원에게 주소와 아이디를 알려도 돼요." if not failed
              else f"로그인 실패 {len(failed)}개: {', '.join(failed)} — docs/DEMO_ACCOUNTS.md '문제 해결' 표를 보세요.")
        return 0 if not failed else 1
    except Exception:  # 명령줄 최상위: 원인을 기록하고 종료 코드로 알림
        logger.exception("로그인 확인 중 오류")
        return 2
    finally:
        logger.debug("로그인 확인 종료")


if __name__ == "__main__":
    sys.exit(main())
