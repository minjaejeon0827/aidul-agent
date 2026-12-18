"""Cloud Run 리비전 로그를 사람이 읽기 쉽게 줄이고, 흔한 시작 실패 원인을 한 줄로 알려 줍니다(2026-12-16).

`deploy.sh deploy` 가 실패하거나 `deploy.sh logs` 를 실행하면, `gcloud logging read ... --format json` 결과(최신 → 과거 순)를
표준 입력으로 받아 시간 순서로 바꿔 출력하고, 알려진 원인(가짜 OpenAI 키·메모리 한도·Cloud SQL·Redis·파일 권한·
워커 재시작)을 찾아 '무엇을 고치면 되는지'를 보여 줍니다.

비밀값: 앱은 비밀값을 로그에 쓰지 않지만, 혹시 섞여 들어온 경우를 대비해 키·토큰처럼 보이는 글자는 가려서 출력합니다.

사용:
    gcloud logging read FILTER --format json | python3 deploy/gcp/run_logs.py --max-lines 40
    gcloud storage cat gs://…/crawler_runs/…/run.log | python3 deploy/gcp/run_logs.py --text   # 수집 Job 실행 기록(2026-12-18 오후)

2026-12-18 오후: 수집 Job 의 자식 프로세스 출력(run.log)은 Cloud Logging 이 아니라 버킷에 있어 `crawler_job.sh logs` 가
그 끝부분을 ``--text`` 로 넘깁니다. 원인 안내에 '수집 이미지에 빠진 라이브러리'·'기관 서버 시간 초과'를 더했습니다.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from dataclasses import dataclass

logger = logging.getLogger("run_logs")

# 키·토큰처럼 보이는 글자(OpenAI sk-…, Google AIza…, JWT, 긴 16진수) — 출력 전에 가림
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"\b[0-9a-f]{40,}\b"),
)


@dataclass(frozen=True)
class Hint:
    """알려진 실패 원인 하나: 로그에서 찾을 글자(정규식)와 고치는 방법."""

    code: str
    pattern: re.Pattern[str]
    message: str


# 위에서부터 먼저 맞는 것이 더 구체적인 원인(여러 개가 함께 맞으면 모두 보여 줌)
HINTS: tuple[Hint, ...] = (
    Hint("openai_key", re.compile(r"invalid_api_key|Incorrect API key|AuthenticationError|OpenAI 문서 임베딩 실패"
                                  r"|OpenAI 질의 임베딩 실패", re.IGNORECASE),
         "OpenAI 키가 틀렸거나 자리표시(unset)예요. 키가 없으면 deploy.sh 가 비워서 배포해 오프라인 엔진으로 떠요 — "
         "새 deploy.sh 로 다시 deploy. 키를 쓰려면(화면에 안 남게): read -rs K; printf '%s' \"$K\" | "
         "gcloud secrets versions add aidul-openai-api-key --data-file=-; unset K → deploy"),
    Hint("memory", re.compile(r"Memory limit of .* exceeded", re.IGNORECASE),
         "메모리 한도 초과 — 워커 1개가 약 1.1 GiB 예요. 새 deploy.sh 는 demo=워커 1개·2 GiB, prod=워커 2개·4 GiB 로 배포합니다"
         "(워커 수를 바꾸는 시작 명령은 새 이미지에만 있어요 → build 다시 → deploy)"),
    Hint("worker_restart", re.compile(r"Child process \[\d+\] died", re.IGNORECASE),
         "워커가 시작 중에 응답이 없어 다시 시작됐어요(1 vCPU 에 워커 여러 개). 새 이미지는 demo 에서 워커 1개 → build 다시 → deploy"),
    Hint("cloud_sql", re.compile(r"Can't connect to MySQL|Access denied for user|MySQL 연결은 필수|\(2003|\(1045|"
                                 r"cloudsql", re.IGNORECASE),
         "Cloud SQL 접속 실패 — 인스턴스가 RUNNABLE 인지(gcloud sql instances list), 실행 계정의 cloudsql.client 권한, "
         "DB 비밀번호 시크릿(aidul-mysql-password)과 DB 사용자 aidul 이 같은지 확인"),
    Hint("redis", re.compile(r"Error \d+ connecting to .*6379|redis\.exceptions\.ConnectionError|Redis 연결 실패", re.IGNORECASE),
         "Memorystore(Redis) 접속 실패 — VPC 커넥터(aidul-connector) 상태와 REDIS_URL(내부 IP) 확인"),
    Hint("jwt", re.compile(r"JWT_SECRET", re.IGNORECASE),
         "JWT_SECRET 설정 문제 — 시크릿 aidul-jwt-secret 이 32자 이상 무작위 값인지 확인"),
    Hint("permission", re.compile(r"Permission denied|PermissionError", re.IGNORECASE),
         "파일 쓰기 권한 문제 — /app/reports 는 Cloud Storage 버킷 마운트(기본 root 소유). 새 deploy.sh 는 "
         "mount-options=uid=10001;gid=10001 로 앱 사용자에게 쓰기 권한을 줍니다 → 다시 deploy"),
    Hint("module_missing", re.compile(r"ModuleNotFoundError|ImportError: cannot import", re.IGNORECASE),
         "이미지에 라이브러리·파일이 빠졌어요(예: 수집 이미지에 fastapi) — 새 이미지로 다시: 웹은 build → deploy, "
         "수집 Job 은 ./deploy/gcp/deploy.sh crawler(빌드 마지막 단계 python -m crawler.image_check 가 빠진 것을 알려 줌)"),
    Hint("egress_timeout", re.compile(r"(ConnectTimeout|ReadTimeout|timed out).*(data\.go\.kr|kosis|easylaw|assembly)"
                                      r"|(data\.go\.kr|kosis|easylaw|assembly).*(ConnectTimeout|ReadTimeout|timed out)", re.IGNORECASE),
         "기관 서버 응답 시간 초과 — 공유 IP 풀로 나가고 있을 수 있어요: ./deploy/gcp/deploy.sh doctor 의 '나가는 IP' 줄 → "
         "필요하면 build → deploy → egress"),
    Hint("startup_failed", re.compile(r"failed to start, stopping the parent process|Application startup failed", re.IGNORECASE),
         "앱이 시작 단계에서 멈췄어요 — 바로 위의 ERROR 줄(마지막 예외 메시지)이 진짜 원인이에요"),
)


def mask(text: str) -> str:
    """키·토큰처럼 보이는 부분을 가립니다.

    Args:
        text: 로그 한 줄.

    Returns:
        가린 문자열.
    """
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("***", text)
    return text


def entry_text(entry: dict) -> str:
    """Cloud Logging 항목 하나에서 사람이 읽을 글자를 뽑습니다.

    텍스트 로그(textPayload), 앱의 JSON 로그(jsonPayload.message + 예외 종류), 시스템 로그(예: 메모리 한도)를 모두 다룹니다.

    Args:
        entry: `gcloud logging read --format json` 의 항목 하나.

    Returns:
        한 줄 문자열(없으면 빈 문자열).
    """
    try:
        if entry.get("textPayload"):
            return str(entry["textPayload"]).rstrip()
        payload = entry.get("jsonPayload") or {}
        if payload:
            message = payload.get("message") or payload.get("msg") or ""
            extra = payload.get("exc_type") or ""
            return f"{message} ({extra})" if extra else str(message)
        proto = entry.get("protoPayload") or {}
        status = proto.get("status") or {}
        return str(status.get("message") or "")
    except (AttributeError, TypeError):
        logger.debug("알 수 없는 로그 항목 형식 — 건너뜀")
        return ""


def summarize(entries: list[dict], max_lines: int = 40) -> tuple[list[str], list[Hint]]:
    """로그 항목을 시간 순서의 줄 목록과 해당하는 원인 안내로 바꿉니다.

    Args:
        entries: 최신 → 과거 순 항목(gcloud 기본 순서).
        max_lines: 출력할 최대 줄 수(끝부분 = 가장 최근).

    Returns:
        (출력할 줄 목록, 맞은 원인 안내 목록).
    """
    lines: list[str] = []
    for entry in reversed(entries):  # 과거 → 최신
        text = entry_text(entry)
        if not text.strip():
            continue
        severity = str(entry.get("severity") or "DEFAULT")[:7]
        stamp = str(entry.get("timestamp") or "")[11:19]
        for part in text.splitlines():
            if part.strip():
                lines.append(f"{stamp} {severity:<7} {mask(part)[:300]}")
    joined = "\n".join(lines)
    hints = [hint for hint in HINTS if hint.pattern.search(joined)]
    return lines[-max_lines:], hints


def print_text(raw: str, max_lines: int = 40) -> int:
    """일반 글(run.log) 끝부분을 가려서 출력하고 원인 안내를 붙입니다.

    Args:
        raw: 로그 전체 글.
        max_lines: 보여 줄 마지막 줄 수.

    Returns:
        0(출력함).
    """
    lines = [mask(line)[:300] for line in raw.splitlines() if line.strip()]
    try:
        if not lines:
            print("  (run.log 가 비어 있어요)")
        for line in lines[-max_lines:]:
            print("  " + line)
        hints = [hint for hint in HINTS if hint.pattern.search("\n".join(lines))]
        if hints:
            print("\n원인 안내:")
            for hint in hints:
                print(f"  → [{hint.code}] {hint.message}")
        return 0
    finally:
        lines.clear()


def main(argv: list[str] | None = None) -> int:
    """표준 입력의 로그 JSON 을 읽어 요약을 출력합니다.

    Args:
        argv: 명령줄 인자(시험용).

    Returns:
        종료 코드(0: 출력함, 1: 입력을 읽지 못함).
    """
    parser = argparse.ArgumentParser(description="Cloud Run 리비전 로그 요약·원인 안내")
    parser.add_argument("--max-lines", type=int, default=40, help="보여 줄 최근 줄 수")
    parser.add_argument("--text", action="store_true",
                        help="입력이 JSON 이 아니라 일반 글(수집 Job 의 run.log)일 때 — 가린 끝부분과 원인 안내만")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    raw = ""
    try:
        raw = sys.stdin.read()
        if args.text:
            return print_text(raw, args.max_lines)
        entries = json.loads(raw) if raw.strip() else []
        if not isinstance(entries, list):
            raise TypeError("로그 목록이 아니에요")
        lines, hints = summarize(entries, args.max_lines)
        if not lines:
            print("  (이 리비전의 로그가 아직 없어요 — 1~2분 뒤 ./deploy/gcp/deploy.sh logs 로 다시 보기)")
        for line in lines:
            print("  " + line)
        if hints:
            print("\n원인 안내:")
            for hint in hints:
                print(f"  → [{hint.code}] {hint.message}")
        return 0
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        logger.warning("로그를 읽지 못했어요(%s) — 콘솔의 Logs URL 에서 확인하세요", exc)
        return 1
    finally:
        raw = ""  # 큰 입력을 오래 들고 있지 않게


if __name__ == "__main__":
    sys.exit(main())
