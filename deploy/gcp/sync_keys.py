"""외부 API 키를 내 PC 의 backend/.env 에서 GCP Secret Manager 로 옮기는 도구(2026-12-17).

왜 필요한가요?
    Cloud Run 은 내 PC 의 ``backend/.env`` 를 읽지 않습니다(.gcloudignore·.dockerignore 가 업로드·이미지에서 뺌).
    그래서 .env 에 EASYLAW_API_KEY·NL_CERT_KEY·ASSEMBLY_API_KEY 를 넣어도 「연동 상태」는 '키 비어 있음'이었습니다.
    운영 서버의 키는 Secret Manager 에만 두고, ``deploy.sh deploy`` 가 값이 있는 시크릿만 Cloud Run 에 연결합니다.
    이 도구는 .env 의 키를 **값을 화면·명령줄에 남기지 않고** Secret Manager 로 옮깁니다.

모드:
    plan  — 키마다 상태 한 줄(기계용): ``ENV 시크릿이름 상태``. 값은 절대 출력하지 않음.
            상태: gcp(GCP 에만 값) · same(둘 다 같음) · differ(둘 다 있고 다름) · local(.env 에만) ·
                  bad-local(.env 값이 자리표시·띄어쓰기·한글 — 옮기지 않음) · none(둘 다 없음)
    apply — local·differ 인 키를 Secret Manager 에 넣고(없으면 시크릿 만들기, 있으면 새 버전) 사람용 표를 출력.
    tidy  — (2026-12-17 오후) 시크릿 최신 값의 앞뒤 줄바꿈·공백을 지운 새 버전을 넣음(.env 는 보지 않음).
            ``setup`` 이 ``openssl rand -hex 24 | …`` 로 만든 API_KEYS 시크릿은 끝에 줄바꿈이 붙어 있어,
            FastAPI(API_KEYS 는 공백을 지우고 비교)와 MCP 서비스 키(그대로 HTTP 헤더에 넣음)가 서로 달라졌습니다.
            출력: ``ENV 시크릿이름 상태`` — clean(그대로) · tidied(새 버전) · none(값 없음) · failed.

보안(시큐어코딩):
    - 값은 gcloud 의 표준 입력(``--data-file=-``)으로만 넘김 — 명령줄 인자·로그·화면에 없음(하드코드·정보노출 방지).
    - 허용한 키 이름만 다룸(deploy.sh 의 OPTIONAL_KEY_SECRETS) — DB 비밀번호·JWT 같은 운영 비밀값은 .env 에서 옮기지 않음
      (내 PC 의 개발용 값이 운영을 덮지 않게).
    - gcloud 는 질문 끄기·입력 닫기·시간 제한(60초)으로 부름.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import re
import subprocess  # nosec B404 — gcloud 를 인자 목록으로만 실행(셸 없음)
import sys
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger("aidul.deploy.sync_keys")

GCLOUD_TIMEOUT_S = 60
PLACEHOLDERS = {"", "unset", "none", "-", "null", "changeme", "change-me"}
SECRET_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{2,62}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


@dataclass(frozen=True)
class KeyPlan:
    """키 하나의 판단 결과(값은 들고 있지 않음 — 지문만)."""

    env: str
    secret: str
    state: str
    note: str = ""


def _gcloud(args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess:
    """gcloud 실행(질문 끄기 · 입력 닫기 또는 지정 · 60초 제한). 값은 stdin 으로만 넘김."""
    env = {**os.environ, "CLOUDSDK_CORE_DISABLE_PROMPTS": "1"}
    if stdin is None:   # 조회는 입력을 닫음(/dev/null) — 숨은 질문이 키보드를 기다리지 않게(deploy.sh 의 gq 와 같음)
        return subprocess.run(["gcloud", *args], stdin=subprocess.DEVNULL, capture_output=True,  # nosec B603 B607
                              timeout=GCLOUD_TIMEOUT_S, env=env, check=False)
    return subprocess.run(["gcloud", *args], input=stdin, capture_output=True,  # nosec B603 B607
                          timeout=GCLOUD_TIMEOUT_S, env=env, check=False)


def read_local_env(path: Path) -> dict[str, str]:
    """``.env`` 를 앱·Docker Compose 와 같은 규칙으로 읽음(deploy/envfile.py, 표준 라이브러리만). 없으면 빈 dict."""
    try:
        if not path.is_file():
            return {}
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from envfile import read_env_values  # deploy/envfile.py

        return read_env_values(path.read_text(encoding="utf-8"))
    finally:
        logger.debug(".env 읽기 시도: %s", path.name)


def local_problem(value: str) -> str:
    """.env 값이 '진짜 키'로 보이지 않는 이유(없으면 빈 문자열). 값 자체는 돌려주지 않음."""
    text = value.strip()
    if text.lower() in PLACEHOLDERS:
        return "비어 있음·자리표시"
    if text.startswith("<") or text.endswith(">"):
        return "<자리표시> 그대로"
    if re.search(r"\s", text):
        return "띄어쓰기가 있음(줄 끝 주석이 값에 붙었는지 확인)"
    if not text.isascii():
        return "한글 등 영문이 아닌 글자가 있음(예시 문구 그대로인지 확인)"
    return ""


def _fingerprint(value: str) -> str:
    """비교용 지문(값을 출력·저장하지 않고 같은지만 봄)."""
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()


def current_secret(project: str, secret: str) -> tuple[bool, str]:
    """(시크릿 있음, 최신 값 지문 — 자리표시·없으면 빈 문자열)."""
    try:
        got = _gcloud(["secrets", "versions", "access", "latest", "--secret", secret, "--project", project])
        if got.returncode != 0:
            exists = _gcloud(["secrets", "describe", secret, "--project", project]).returncode == 0
            return exists, ""
        value = got.stdout.decode("utf-8", "replace")
        return True, "" if value.strip().lower() in PLACEHOLDERS else _fingerprint(value)
    except subprocess.TimeoutExpired:
        logger.warning("시크릿 %s 를 %d초 안에 읽지 못했어요", secret, GCLOUD_TIMEOUT_S)
        return False, ""


def make_plan(project: str, pairs: list[tuple[str, str]], local: dict[str, str]) -> list[KeyPlan]:
    """키마다 상태를 정합니다(값은 지문으로만 비교).

    Args:
        project: GCP 프로젝트 ID.
        pairs: (환경 변수 이름, 시크릿 이름) 목록 — 허용 목록.
        local: .env 값(없으면 빈 dict).

    Returns:
        KeyPlan 목록.
    """
    plans: list[KeyPlan] = []
    for env, secret in pairs:
        raw = local.get(env, "")
        problem = local_problem(raw) if raw.strip() else ""
        local_fp = _fingerprint(raw) if raw.strip() and not problem else ""
        _, gcp_fp = current_secret(project, secret)
        if problem and raw.strip().lower() not in PLACEHOLDERS:
            state, note = ("gcp" if gcp_fp else "bad-local"), problem
        elif local_fp and gcp_fp:
            state, note = ("same" if local_fp == gcp_fp else "differ"), ""
        elif local_fp:
            state, note = "local", ""
        elif gcp_fp:
            state, note = "gcp", ""
        else:
            state, note = "none", ""
        plans.append(KeyPlan(env, secret, state, note))
    return plans


def read_secret(project: str, secret: str) -> str | None:
    """시크릿 최신 값(없거나 읽지 못하면 None). 값은 호출한 함수 안에서만 쓰고 출력하지 않음."""
    try:
        got = _gcloud(["secrets", "versions", "access", "latest", "--secret", secret, "--project", project])
        return got.stdout.decode("utf-8", "replace") if got.returncode == 0 else None
    except subprocess.TimeoutExpired:
        logger.warning("시크릿 %s 를 %d초 안에 읽지 못했어요", secret, GCLOUD_TIMEOUT_S)
        return None


def tidy_secret(project: str, secret: str) -> str:
    """최신 값의 앞뒤 줄바꿈·공백을 지운 새 버전을 넣음.

    Args:
        project: GCP 프로젝트 ID.
        secret: 시크릿 이름.

    Returns:
        "clean"(이미 깨끗함) · "tidied"(새 버전을 넣음) · "none"(값 없음) · "failed"(저장 실패).
    """
    value = read_secret(project, secret)
    try:
        if value is None or not value.strip():
            return "none"
        if value == value.strip():
            return "clean"
        return "tidied" if put_secret(project, secret, value) else "failed"   # put_secret 이 앞뒤 공백을 지움
    finally:
        value = None  # 값을 오래 들고 있지 않게


def put_secret(project: str, secret: str, value: str) -> bool:
    """값을 표준 입력으로 넣음(시크릿이 없으면 만들기, 있으면 새 버전)."""
    data = value.strip().encode("utf-8")
    exists = _gcloud(["secrets", "describe", secret, "--project", project]).returncode == 0
    args = (["secrets", "versions", "add", secret, "--data-file=-", "--project", project] if exists else
            ["secrets", "create", secret, "--replication-policy=automatic", "--data-file=-", "--project", project])
    done = _gcloud(args, stdin=data)
    if done.returncode != 0:
        # gcloud 오류 글에는 값이 없지만, 혹시 몰라 마지막 줄만(200자) 보여 줌
        tail = (done.stderr.decode("utf-8", "replace").strip().splitlines() or [""])[-1][:200]
        logger.error("시크릿 %s 저장 실패: %s", secret, tail)
        return False
    return True


LABELS = {
    "gcp": "GCP 에 있음(.env 에 없음) — 그대로",
    "same": ".env 와 GCP 가 같음 — 그대로",
    "differ": ".env 와 GCP 가 다름 → .env 값으로 바꿈",
    "local": ".env 에만 있음 → GCP 에 넣음",
    "bad-local": ".env 값을 쓸 수 없음",
    "none": "둘 다 없음 — 그 기능은 '키 없음'으로 동작",
}


def main(argv: list[str] | None = None) -> int:
    """진입점.

    Returns:
        0 성공, 1 저장 실패가 있음, 2 입력 오류.
    """
    parser = argparse.ArgumentParser(description="backend/.env 의 외부 API 키 → Secret Manager(값은 출력하지 않음)")
    parser.add_argument("--project", required=True)
    parser.add_argument("--env-file", default="backend/.env")
    parser.add_argument("--mode", choices=("plan", "apply", "tidy"), default="plan")
    parser.add_argument("pairs", nargs="+", help="ENV=시크릿이름 (deploy.sh 의 OPTIONAL_KEY_SECRETS)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    failed = 0
    try:
        pairs: list[tuple[str, str]] = []
        for item in args.pairs:
            env, _, secret = item.partition("=")
            if not ENV_NAME_RE.match(env) or not SECRET_NAME_RE.match(secret):
                logger.error("잘못된 키 이름: %s", item)
                return 2
            pairs.append((env, secret))
        if args.mode == "tidy":
            for env, secret in pairs:
                state = tidy_secret(args.project, secret)
                failed += state == "failed"
                print(f"{env} {secret} {state}")
            return 1 if failed else 0
        path = Path(args.env_file)
        local = read_local_env(path)
        plans = make_plan(args.project, pairs, local)
        if args.mode == "plan":
            for p in plans:
                print(f"{p.env} {p.secret} {p.state}")
            return 0
        if not path.is_file():
            print(f"  {path} 가 없어요 — 키를 넣을 .env 를 찾지 못했어요(KEYS_ENV_FILE=경로 로 지정 가능)")
        width = max(len(p.env) for p in plans)
        for p in plans:
            result = LABELS[p.state] + (f"({p.note})" if p.note else "")
            if p.state in {"local", "differ"}:
                ok = put_secret(args.project, p.secret, local[p.env])
                result += " … 완료" if ok else " … 실패"
                failed += 0 if ok else 1
            mark = "○" if p.state in {"gcp", "same", "local", "differ"} else "△" if p.state == "bad-local" else "—"
            print(f"  {mark} {p.env:<{width}}  {result}")
        return 1 if failed else 0
    except (OSError, UnicodeDecodeError) as exc:
        logger.error(".env 를 읽지 못했어요(%s)", type(exc).__name__)
        return 2
    finally:
        local = {}  # 값을 오래 들고 있지 않게
        logger.debug("sync_keys 끝(실패 %d)", failed)


if __name__ == "__main__":
    sys.exit(main())
