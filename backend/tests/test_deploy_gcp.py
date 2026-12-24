"""GCP Cloud Run 배포 스크립트(deploy/gcp/deploy.sh) 시험 — 2026-12-15 저녁.

재현한 실패: 윈도 'Google Cloud SDK Shell'(cmd)에서 bash 명령을 실행
    export … → "'export'은(는) 내부 또는 외부 명령 … 아닙니다", ./deploy/gcp/deploy.sh → "'.'은(는) …",
    export PROJECT_ID=<PROJECT_ID> → "지정된 파일을 찾을 수 없습니다"(< > 는 파일 입출력 기호),
    set PROJECT_ID=aidul-agent CORS_ORIGINS=… → PROJECT_ID 하나에 뒤 글자가 모두 들어감.
그다음 막힐 곳: WSL 에서 윈도용 gcloud(/mnt/c/…)가 잡혀 매우 느리거나 멈춤.
2026-12-16 재현: doctor 가 '결제 계정 연결' 뒤 멈춤 — 새 프로젝트는 Secret Manager·Cloud Run API 가 꺼져 있고, gcloud 는
'API 를 켤까요? (y/N)' 를 stderr 에 쓰고 키보드를 기다리는데 스크립트가 stderr 를 숨겨 질문 없이 멈춤.
가짜 gcloud 는 진짜처럼 동작: FAKE_PROMPT_ON 의 명령은 질문이 켜져 있으면 키보드(stdin)를 기다리고,
CLOUDSDK_CORE_DISABLE_PROMPTS=1 이면 바로 실패(기본값 N).
2026-12-16 오후 재현: build 가 403 '…-compute@developer.gserviceaccount.com does not have storage.objects.get access' —
새 프로젝트의 Cloud Build 는 계정을 지정하지 않으면 Compute Engine 기본 계정으로 빌드하는데 그 계정이 소스 버킷을 못 읽음.
가짜 gcloud 는 만든 계정·버킷·권한을 상태 폴더(FAKE_LOG.state)에 기억하고, builds submit 은 FAKE_BUILD_FAIL_TIMES 번 403 으로 실패.

실제 gcloud·GCP 없이, 호출을 기록하는 가짜 gcloud 로 스크립트가 무엇을 부르는지(또는 부르지 않는지)를 확인합니다.
"""

from __future__ import annotations

import http.server
import json
import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SH = ROOT / "deploy" / "gcp" / "deploy.sh"

# 가짜 gcloud — 호출을 FAKE_LOG 에 한 줄씩 기록하고, 서비스 상태는 FAKE_SERVICE(json) 파일로 흉내
FAKE_GCLOUD = r"""#!/usr/bin/env bash
echo "gcloud $*" >> "$FAKE_LOG"
echo "prompts=${CLOUDSDK_CORE_DISABLE_PROMPTS:-unset} stdin=$(readlink /proc/self/fd/0 2>/dev/null) :: $1 $2 $3" >> "$FAKE_LOG.env"
if [[ ",${FAKE_PROMPT_ON:-}," == *",$1,"* ]]; then   # 진짜 gcloud 의 'API 를 켤까요? (y/N)' 흉내
  echo "API [$1.googleapis.com] not enabled on project [123456789012]. Would you like to enable and retry? (y/N)?" >&2
  [[ "${CLOUDSDK_CORE_DISABLE_PROMPTS:-}" == 1 ]] && exit 1   # 질문 꺼짐 → 기본값 N → 바로 실패
  read -r _answer || true                                   # 질문 켜짐 → 키보드 입력을 기다림(닫혀 있으면 바로 N)
  exit 1
fi
case "$1 $2" in
  "--version ") echo "Google Cloud SDK 549.0.0" ;;
  "auth list") echo "${FAKE_ACCOUNT:-intern@example.com}" ;;
  "config get-value") echo "${FAKE_CONFIG_PROJECT:-}" ;;
  "projects describe") [[ ",${FAKE_PROJECTS:-aidul-agent}," == *",$3,"* ]] && echo 123456789012 || exit 1 ;;
  "projects list") tr ',' '\n' <<<"${FAKE_PROJECT_LIST:-}" | tr ':' '\t' ;;
  "billing projects") echo True ;;
  "services list") [[ -n "${FAKE_ENABLED:-}" ]] && tr ',' '\n' <<<"$FAKE_ENABLED"; true ;;
  "compute networks")   # default 네트워크 + 고정 IP 용 서브넷·커넥터(2026-12-17 오후) — 만든 것은 상태 폴더에 기억
    st="$FAKE_LOG.state"; mkdir -p "$st"
    case "$3" in
      describe) [[ -z "${FAKE_NO_NETWORK:-}" ]] || exit 1 ;;
      subnets) case "$4" in
        describe) [[ -n "${FAKE_EGRESS:-}" || -f "$st/egress-subnet" ]] || exit 1 ;;
        create) touch "$st/egress-subnet" ;; esac ;;
      vpc-access) case "$5 $6" in
        "describe aidul-egress") [[ -n "${FAKE_EGRESS:-}" || -f "$st/egress-conn" ]] || exit 1
                                  [[ "$*" != *"value(state)"* ]] || echo "${FAKE_EGRESS_STATE:-READY}" ;;
        "describe aidul-connector")
          [[ -z "${FAKE_DESCRIBE_FAIL:-}" ]] || { echo "ERROR: UNAVAILABLE: network error" >&2; exit 1; }
          [[ -z "${FAKE_NO_OLD_CONNECTOR:-}" && ! -f "$st/old-conn-deleted" ]] || { echo "ERROR: NOT_FOUND: connector" >&2; exit 1; }
          [[ "$*" != *"value(state)"* ]] || echo "${FAKE_OLD_STATE:-READY}" ;;
        "create aidul-egress") touch "$st/egress-conn" ;;
        "delete aidul-connector")   # FAKE_DELETE_ERRORS: 오류 문구를 '|' 로 — 부를 때마다 하나씩 실패하고, 다 쓰면 성공
          n=$(cat "$st/delete-tries" 2>/dev/null || echo 0); echo $((n + 1)) > "$st/delete-tries"
          err="$(cut -d'|' -f$((n + 1)) <<<"${FAKE_DELETE_ERRORS:-}|")"
          [[ -z "$err" ]] || { echo "ERROR: (gcloud.compute.networks.vpc-access.connectors.delete) $err" >&2; exit 1; }
          touch "$st/old-conn-deleted" ;; esac ;;
    esac ;;
  "compute addresses")
    st="$FAKE_LOG.state"; mkdir -p "$st"
    case "$3" in
      describe) [[ -n "${FAKE_EGRESS:-}" || -f "$st/egress-ip" ]] || exit 1
                [[ "$*" != *"value(address)"* ]] || echo 203.0.113.10 ;;
      create) touch "$st/egress-ip" ;; esac ;;
  "compute routers")
    st="$FAKE_LOG.state"; mkdir -p "$st"; what=router; [[ "$3" == nats ]] && { what=nat; shift; }
    case "$3" in
      describe) [[ -n "${FAKE_EGRESS:-}" || -f "$st/egress-$what" ]] || exit 1 ;;
      create) touch "$st/egress-$what" ;; esac ;;
  "secrets describe") [[ -n "${FAKE_SECRETS_EXIST:-}" || -f "$FAKE_LOG.state/secret-$3" ]] || exit 1 ;;
  "secrets create")   # 값은 표준 입력으로만 — 상태 폴더에 저장(시험이 값이 명령줄에 없었는지 확인)
    mkdir -p "$FAKE_LOG.state"; cat > "$FAKE_LOG.state/secret-$3" ;;
  "secrets versions")
    [[ "$3" == list ]] && echo 1
    if [[ "$3" == add ]]; then mkdir -p "$FAKE_LOG.state"; cat > "$FAKE_LOG.state/secret-$4"; fi
    if [[ "$3" == access ]]; then   # 외부 키: 넣은 값 → FAKE_KEYS(이름=값,…) → setup 의 자리표시 'unset'
      python3 - "$*" <<'PY'
import os, re, sys
from pathlib import Path
name = re.search(r"--secret (\S+)", sys.argv[1]).group(1)
stored = Path(os.environ["FAKE_LOG"] + ".state") / f"secret-{name}"
keys = dict(kv.split("=", 1) for kv in os.environ.get("FAKE_KEYS", "").split(",") if "=" in kv)
if stored.is_file():
    print(stored.read_text(), end="")
elif name in keys:
    print(keys[name], end="")
elif name.endswith("-api-keys"):
    print(os.environ.get("FAKE_API_KEYS", "fake-service-key-0123"), end="")
elif name.endswith("-key"):
    print("unset", end="")
PY
    fi; true ;;
  "run jobs")
    if [[ "$3" == list ]]; then
      [[ -n "${FAKE_CRAWLER_JOB:-}" ]] || { echo "[]"; exit 0; }
      printf '[{"metadata":{"name":"aidul-crawler"},"spec":{"template":{"metadata":{"annotations":{"run.googleapis.com/vpc-access-connector":"%s"}}}}}]\n' \
        "${FAKE_JOB_CONNECTOR:-}"; exit 0
    fi
    [[ "$3" != describe || -n "${FAKE_CRAWLER_JOB:-}" ]] || exit 1
    if [[ "$3" == describe && "$*" == *--format=json* ]]; then
      printf '{"spec":{"template":{"metadata":{"annotations":{"run.googleapis.com/vpc-access-connector":"%s"}}}}}\n' \
        "${FAKE_JOB_CONNECTOR:-}"
    fi ;;
  "run deploy")
    if [[ -n "${FAKE_DEPLOY_FAIL:-}" ]]; then
      echo "ERROR: (gcloud.run.deploy) The user-provided container failed to start and listen on the port defined provided by the PORT=8080 environment variable within the allocated timeout." >&2
      exit 1
    fi ;;
  "logging read") cat "${FAKE_LOGS_JSON:-/dev/null}" 2>/dev/null || echo "[]" ;;
  "run services")
    if [[ "$3" == list ]]; then
      [[ -z "${FAKE_LIST_FAIL:-}" ]] || { echo "ERROR: UNAVAILABLE" >&2; exit 1; }
      python3 - <<'PY'
import json, os
svc = json.load(open(os.environ["FAKE_SERVICE"]))
print(json.dumps([{"metadata": {"name": "aidul-agent"}, "spec": {"template": {"metadata": {"annotations": {
    "run.googleapis.com/vpc-access-connector": svc.get("connector", "aidul-connector")}}}}}]))
PY
    elif [[ "$3" == describe ]]; then
      [[ -f "${FAKE_SERVICE:-/nonexistent}" ]] || exit 1
      python3 - "$*" <<'PY'
import json, os, sys
svc = json.load(open(os.environ["FAKE_SERVICE"])); args = sys.argv[1]
img = svc.get("image", "")
if "--format=json" in args:
    print(json.dumps({"spec": {"template": {
        "metadata": {"annotations": {"run.googleapis.com/vpc-access-connector": svc.get("connector", "aidul-connector")}},
        "spec": {"containers": [
            {"image": img, "env": [{"name": k, "value": v} for k, v in svc.get("env", {}).items()]}]}}}}))
elif "latestReadyRevisionName" in args:
    print(f"{os.environ.get('FAKE_URL', 'http://127.0.0.1:9')}\tsvc-00001\t{img}")
elif "status.url" in args:
    print(os.environ.get("FAKE_URL", "http://127.0.0.1:9"))
elif "latestCreatedRevisionName" in args:
    print("aidul-agent-00001-gnd")
elif "image" in args:
    print(img)
PY
    fi ;;
  "redis instances") echo 10.0.0.3 ;;
  "sql instances") [[ "$3" != describe ]] || echo "${FAKE_SQL_NETS:-}" ;;
  # 빌드 전용 계정(2026-12-16 오후) — 만든 것·준 권한을 상태 폴더에 기억(FAKE_BUILD_READY=1 이면 처음부터 다 있음)
  "iam service-accounts")
    st="$FAKE_LOG.state"; mkdir -p "$st"
    case "$3" in
      create) touch "$st/sa-$4" ;;
      describe) [[ "$4" != *-build@* || -n "${FAKE_BUILD_READY:-}" || -f "$st/sa-${4%%@*}" ]] || exit 1 ;;
    esac ;;
  "storage cat")   # 2026-12-18: crawler_job.sh status 가 버킷의 crawler_status.json(auto_run 구역)을 읽음
    if [[ "$3" == */run.log ]]; then   # 2026-12-18 오후: crawler_job.sh logs 가 실행 기록 폴더의 run.log 를 읽음
      [[ -n "${FAKE_RUN_LOG:-}" ]] || exit 1
      printf '%s\n' "$FAKE_RUN_LOG"; exit 0
    fi
    [[ -n "${FAKE_STATUS_JSON:-}" ]] || exit 1
    printf '%s' "$FAKE_STATUS_JSON" ;;
  "storage ls")    # 2026-12-18 오후: crawler_job.sh logs — 실행 기록 폴더 목록(이름 순 = 시간 순)
    [[ -n "${FAKE_RUN_DIRS:-}" ]] || exit 1
    tr ',' '\n' <<<"$FAKE_RUN_DIRS" ;;
  "storage buckets")
    st="$FAKE_LOG.state"; mkdir -p "$st"
    case "$3" in
      create) touch "$st/bucket" ;;
      describe) [[ "$4" != *-build || -n "${FAKE_BUILD_READY:-}" || -f "$st/bucket" ]] || exit 1 ;;
      add-iam-policy-binding) [[ "$4" == *-build ]] && touch "$st/role-bucket" ;;
      get-iam-policy) [[ -n "${FAKE_BUILD_READY:-}" || -f "$st/role-bucket" ]] && \
        echo '{"bindings":[{"role":"roles/storage.admin","members":["serviceAccount:aidul-build@aidul-agent.iam.gserviceaccount.com"]}]}' ;;
    esac; true ;;
  "artifacts repositories")
    st="$FAKE_LOG.state"; mkdir -p "$st"
    case "$3" in
      add-iam-policy-binding) touch "$st/role-repo" ;;
      get-iam-policy) [[ -n "${FAKE_BUILD_READY:-}" || -f "$st/role-repo" ]] && \
        echo '{"bindings":[{"role":"roles/artifactregistry.writer","members":["serviceAccount:aidul-build@aidul-agent.iam.gserviceaccount.com"]}]}' ;;
      describe) [[ -z "${FAKE_NO_REPO:-}" ]] || exit 1 ;;
    esac; true ;;
  "projects add-iam-policy-binding")
    st="$FAKE_LOG.state"; mkdir -p "$st"
    [[ "$*" == *aidul-build@*logging.logWriter* ]] && touch "$st/role-log"; true ;;
  "projects get-iam-policy")
    [[ -n "${FAKE_BUILD_READY:-}" || -f "$FAKE_LOG.state/role-log" ]] && \
      echo '{"bindings":[{"role":"roles/logging.logWriter","members":["serviceAccount:aidul-build@aidul-agent.iam.gserviceaccount.com"]}]}'; true ;;
  "builds submit")
    st="$FAKE_LOG.state"; mkdir -p "$st"
    [[ -f "$st/build-fails" ]] || echo "${FAKE_BUILD_FAIL_TIMES:-0}" > "$st/build-fails"
    left="$(cat "$st/build-fails")"
    if ((left > 0)); then
      echo $((left - 1)) > "$st/build-fails"
      echo "${FAKE_BUILD_ERR:-ERROR: (gcloud.builds.submit) INVALID_ARGUMENT: could not resolve source: googleapi: Error 403: aidul-build@aidul-agent.iam.gserviceaccount.com does not have storage.objects.get access to the Google Cloud Storage object.}" >&2
      exit 1
    fi
    echo "Step #0: Successfully built (가짜)"; echo "DONE" ;;
  *) : ;;
esac
exit 0
"""

# 가짜 sudo·curl — install-gcloud 가 무엇을 어떤 순서로 실행하는지 기록(실제로 설치하지 않음)
FAKE_SUDO = r"""#!/usr/bin/env bash
echo "sudo $*" >> "$FAKE_LOG"
case "$1" in
  tee|gpg) cat > "$FAKE_LOG.stdin.$1" ;;
esac
if [[ "$*" == "apt-get install -y google-cloud-cli" ]]; then   # 설치되면 /usr/bin/gcloud 처럼 PATH 앞쪽에 생김
  cp "$FAKE_GCLOUD_SRC" "$FAKE_INSTALL_DIR/gcloud"; chmod +x "$FAKE_INSTALL_DIR/gcloud"
fi
exit 0
"""
FAKE_CURL = r"""#!/usr/bin/env bash
echo "curl $*" >> "$FAKE_LOG"
echo "-----BEGIN PGP PUBLIC KEY BLOCK----- (가짜)"
"""


def _write_exec(path: Path, text: str) -> Path:
    """실행 파일 하나를 씁니다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _tools_without_gcloud(tmp_path: Path) -> Path:
    """시스템 명령(bash·python3·grep…)은 그대로, gcloud·gsutil·bq 만 뺀 PATH 폴더(작업 환경에 진짜 gcloud 가 있어서)."""
    tools = tmp_path / "tools"
    if tools.exists():
        return tools
    tools.mkdir()
    try:
        for d in ("/usr/local/bin", "/usr/bin", "/bin"):
            for f in Path(d).iterdir():
                name = f.name
                if name.startswith(("gcloud", "gsutil", "bq", "docker-credential-gcloud")):
                    continue
                target = tools / name
                if not target.exists() and os.access(f, os.X_OK):
                    target.symlink_to(f)
    except OSError:
        logger.exception("PATH 폴더 만들기 실패")
        raise
    finally:
        logger.debug("PATH 폴더: %s", tools)
    return tools


class Runner:
    """deploy.sh 를 깨끗한 환경 변수로 실행하고 가짜 gcloud 호출 기록을 읽습니다."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.log = tmp_path / "calls.log"
        self.fake_bin = tmp_path / "fakebin"
        self.install_dir = tmp_path / "installed"
        self.install_dir.mkdir()
        self.gcloud_src = _write_exec(tmp_path / "src" / "gcloud", FAKE_GCLOUD)
        self.tools = _tools_without_gcloud(tmp_path)
        self.service = tmp_path / "service.json"

    def with_linux_gcloud(self) -> Runner:
        """Ubuntu 에 설치된 gcloud 처럼(옆에 gcloud.cmd 없음)."""
        _write_exec(self.fake_bin / "gcloud", FAKE_GCLOUD)
        return self

    def with_windows_gcloud(self) -> Runner:
        """WSL 에서 윈도용 gcloud 가 잡히는 경우(옆에 gcloud.cmd 가 있음)."""
        _write_exec(self.fake_bin / "gcloud", FAKE_GCLOUD)
        (self.fake_bin / "gcloud.cmd").write_text("@echo off\r\n", encoding="utf-8")
        return self

    def with_service(self, env: dict[str, str] | None = None, image: str = "img:old") -> Runner:
        """이미 배포된 Cloud Run 서비스(환경 변수 포함)."""
        self.service.write_text(json.dumps({"image": image, "env": env or {}}), encoding="utf-8")
        return self

    def run(self, *args: str, keyboard_open: bool = False, timeout: int = 60, script: Path = DEPLOY_SH,
            **env: str) -> subprocess.CompletedProcess:
        """deploy.sh(또는 script) 실행. keyboard_open=True 면 사람이 아무것도 안 누른 터미널처럼 입력을 열어 둠(멈춤 재현)."""
        base = {
            "PATH": f"{self.install_dir}:{self.fake_bin}:{self.tools}",
            "HOME": str(self.tmp), "LANG": "C.UTF-8",
            "FAKE_LOG": str(self.log), "FAKE_SERVICE": str(self.service),
            "FAKE_INSTALL_DIR": str(self.install_dir), "FAKE_GCLOUD_SRC": str(self.gcloud_src),
            "BUILD_IAM_WAIT": "0", "IAM_RETRY_WAIT": "0", "API_PROPAGATION_WAIT": "0",   # 시험에서는 기다리지 않음
            "KEYS_ENV_FILE": str(self.tmp / "no-such.env"),   # 작업 환경의 backend/.env 가 섞이지 않게(시험마다 따로 씀)
        }
        base.update(env)
        read_fd, write_fd = os.pipe() if keyboard_open else (None, None)
        try:
            return subprocess.run(["bash", str(script), *args], env=base, capture_output=True, text=True,
                                  stdin=read_fd if keyboard_open else subprocess.DEVNULL, timeout=timeout, check=False)
        finally:
            for fd in (read_fd, write_fd):
                if fd is not None:
                    os.close(fd)
            logger.debug("deploy.sh %s 실행 끝", args)

    def env_calls(self) -> list[str]:
        """가짜 gcloud 가 본 질문 설정·표준 입력(호출마다 한 줄)."""
        path = Path(str(self.log) + ".env")
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def calls(self) -> list[str]:
        """가짜 gcloud·sudo·curl 호출 기록."""
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def call(self, prefix: str) -> str:
        """prefix 로 시작하는 첫 호출(없으면 빈 문자열)."""
        return next((c for c in self.calls() if c.startswith(prefix)), "")


@pytest.fixture
def runner(tmp_path: Path) -> Runner:
    """매 시험마다 새 가짜 환경."""
    return Runner(tmp_path)


# ── 1. 도움말·명령 표기 ─────────────────────────────────────────────


def test_help_needs_no_project_and_says_where_to_run(runner: Runner) -> None:
    """PROJECT_ID·gcloud 없이도 사용법이 나오고, 어느 창에서 실행하는지·한 줄에 하나씩을 알려 줌."""
    for args in ((), ("help",)):
        res = runner.run(*args)
        assert res.returncode == 0, res.stderr
        out = res.stdout
        assert "install-gcloud" in out and "Ubuntu(WSL)" in out and "Google Cloud SDK Shell" in out
        assert not re.search(r"deploy\.sh\s+[a-z-]+\s+\|\s*[a-z-]+", out)   # 'a | b' 표기 없음(셸 파이프)
        lines = [ln for ln in out.splitlines() if "./deploy/gcp/deploy.sh " in ln]
        assert len(lines) >= 10   # 명령마다 한 줄
    bad = runner.run("depoly")
    assert bad.returncode == 2 and "모르는 명령: depoly" in bad.stderr


# ── 2. 입력 실수는 gcloud 를 부르기 전에 멈춤 ─────────────────────────────


@pytest.mark.parametrize(
    ("value", "expect"),
    [
        ("aidul-agent CORS_ORIGINS=https://test-aidul-agent.co.kr", "set A=1 B=2"),   # 사용자 로그의 cmd set
        ("<PROJECT_ID>", "< > 가 있어요"),
        ("Aidul-Agent", "소문자"),
        ("ab", "형식이 아니에요"),
    ],
)
def test_project_id_mistakes_stop_before_any_gcloud_call(runner: Runner, value: str, expect: str) -> None:
    """PROJECT_ID 실수는 설명과 함께 종료 코드 2, 가짜 gcloud 호출 0번."""
    runner.with_linux_gcloud()
    res = runner.run("deploy", PROJECT_ID=value)
    assert res.returncode == 2
    assert expect in res.stderr
    assert runner.calls() == []


@pytest.mark.parametrize(
    ("value", "expect"),
    [
        ("https://<서비스 도메인>", "< > 가 있어요"),
        ("https://test-aidul-agent.co.kr/", "출처 형식이 아니에요"),
        ("https://a.kr https://b.kr", "띄어쓰기"),
    ],
)
def test_cors_mistakes_stop_before_any_gcloud_call(runner: Runner, value: str, expect: str) -> None:
    """CORS_ORIGINS 실수(자리표시·끝의 /·띄어쓰기)도 gcloud 전에 멈춤."""
    runner.with_linux_gcloud()
    res = runner.run("status", PROJECT_ID="aidul-agent", CORS_ORIGINS=value)
    assert res.returncode == 2 and expect in res.stderr
    assert runner.calls() == []


def test_missing_project_id_suggests_gcloud_default(runner: Runner) -> None:
    """PROJECT_ID 가 없으면 gcloud 기본 프로젝트를 '확인하라'는 말과 함께 제안(그대로 쓰지는 않음)."""
    runner.with_linux_gcloud()
    res = runner.run("deploy", FAKE_CONFIG_PROJECT="quiet-meadow-123456-a1")
    assert res.returncode == 2
    assert "export PROJECT_ID=quiet-meadow-123456-a1" in res.stderr and "gcloud projects list" in res.stderr
    assert not runner.call("gcloud run")


# ── 3. 어떤 gcloud 인가 ─────────────────────────────────────────────────


def test_windows_gcloud_in_wsl_is_refused_with_install_hint(runner: Runner) -> None:
    """WSL 에서 윈도용 gcloud 가 잡히면 아무것도 부르지 않고 install-gcloud 를 안내."""
    runner.with_windows_gcloud()
    res = runner.run("status", PROJECT_ID="aidul-agent")
    assert res.returncode == 2
    assert "윈도용 gcloud" in res.stderr and "install-gcloud" in res.stderr
    assert runner.calls() == []
    doc = runner.run("doctor", PROJECT_ID="aidul-agent")
    assert doc.returncode == 1 and "× 윈도용 gcloud" in doc.stdout


def test_no_gcloud_points_to_install(runner: Runner) -> None:
    """gcloud 가 아예 없으면 설치 명령 한 줄을 알려 줌."""
    res = runner.run("build", PROJECT_ID="aidul-agent")
    assert res.returncode == 2 and "install-gcloud" in res.stderr


# ── 4. install-gcloud(공식 apt 저장소·서명) ─────────────────────────────


def _install_env(runner: Runner, os_id: str = "ubuntu") -> dict[str, str]:
    """가짜 sudo·curl 과 os-release."""
    _write_exec(runner.fake_bin / "sudo", FAKE_SUDO)
    _write_exec(runner.fake_bin / "curl", FAKE_CURL)
    osr = runner.tmp / "os-release"
    osr.write_text(f'NAME="X"\nID={os_id}\n', encoding="utf-8")
    return {"OS_RELEASE_FILE": str(osr)}


def test_install_gcloud_uses_signed_apt_repo_in_order(runner: Runner) -> None:
    """윈도용 gcloud 만 보이는 WSL: 공식 순서대로 설치하고, 설치 뒤에는 Ubuntu 용이 먼저 잡힘."""
    runner.with_windows_gcloud()
    res = runner.run("install-gcloud", **_install_env(runner))
    assert res.returncode == 0, res.stderr
    calls = [c for c in runner.calls() if c.startswith(("sudo", "curl"))]
    assert calls[:2] == ["sudo apt-get update", "sudo apt-get install -y ca-certificates gnupg curl"]
    # curl | gpg 는 한 파이프라인이라 둘의 기록 순서는 정해져 있지 않음 → 한 단계로 봄
    assert sorted(calls[2:4]) == sorted(["curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg",
                                         "sudo gpg --dearmor --yes -o /usr/share/keyrings/cloud.google.gpg"])
    assert calls[4:] == [
        "sudo tee /etc/apt/sources.list.d/google-cloud-sdk.list",
        "sudo apt-get update",
        "sudo apt-get install -y google-cloud-cli",
    ]
    listed = Path(str(runner.log) + ".stdin.tee").read_text(encoding="utf-8").strip()
    assert listed == ("deb [signed-by=/usr/share/keyrings/cloud.google.gpg] "
                      "https://packages.cloud.google.com/apt cloud-sdk main")
    assert "설치 완료" in res.stdout and "gcloud auth login" in res.stdout
    code = [ln.split(" #", 1)[0] for ln in DEPLOY_SH.read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("#")]   # 주석('curl | bash 를 하지 않음' 설명)은 빼고 코드만
    assert not any(re.search(r"\|\s*(sudo\s+)?(ba)?sh\b", ln) for ln in code)   # 검증 없는 원격 스크립트 실행 없음


def test_install_gcloud_skips_when_linux_gcloud_exists_and_refuses_other_os(runner: Runner) -> None:
    """이미 Ubuntu 용이 있으면 아무것도 안 하고, Ubuntu·Debian 이 아니면 멈춤."""
    env = _install_env(runner, os_id="fedora")
    res = runner.run("install-gcloud", **env)
    assert res.returncode == 2 and "Ubuntu·Debian 이 아니에요" in res.stderr
    assert not runner.call("sudo")
    runner.with_linux_gcloud()
    res = runner.run("install-gcloud", **_install_env(runner))
    assert res.returncode == 0 and "이미 설치돼 있어요" in res.stdout
    assert not runner.call("sudo")


# ── 5. doctor ────────────────────────────────────────────────────────


def test_doctor_explains_project_name_vs_id(runner: Runner) -> None:
    """콘솔의 프로젝트 '이름'을 ID 로 쓰면 목록에서 찾아 올바른 export 한 줄을 알려 줌."""
    runner.with_linux_gcloud()
    res = runner.run("doctor", PROJECT_ID="aidul-agent", FAKE_PROJECTS="quiet-meadow-123456-a1",
                     FAKE_PROJECT_LIST="quiet-meadow-123456-a1:aidul-agent")
    assert res.returncode == 1
    assert "× 프로젝트 aidul-agent 에 접근할 수 없어요" in res.stdout
    assert "export PROJECT_ID=quiet-meadow-123456-a1" in res.stdout


def test_doctor_custom_domain_dns_and_seoul_mapping(runner: Runner) -> None:
    """연결 안 된 직접 도메인: DNS 없음 △ + 서울 도메인 매핑 불가 △ + ALLOWED_HOSTS 자동 포함 + 프로필·기본 프로젝트 안내."""
    runner.with_linux_gcloud()
    res = runner.run("doctor", PROJECT_ID="aidul-agent", CORS_ORIGINS="https://test-aidul-agent.invalid",
                     FAKE_CONFIG_PROJECT="quiet-meadow-123456-a1")
    out = res.stdout
    assert res.returncode == 0, out
    assert "○ 실행 위치" in out and "○ gcloud 549.0.0" in out
    assert "△ 도메인 test-aidul-agent.invalid 을(를) 찾을 수 없어요" in out
    assert "서울 리전은 Cloud Run 도메인 매핑을 지원하지 않아요" in out
    assert "ALLOWED_HOSTS(배포 때 값): *.run.app,test-aidul-agent.invalid" in out
    assert "배포 프로필 demo" in out
    assert "gcloud 기본 프로젝트는 quiet-meadow-123456-a1" in out


# ── 6. 배포 프로필·허용 호스트 ─────────────────────────────────────────


def _deploy_call(runner: Runner, **env: str) -> str:
    """deploy 를 실행하고 gcloud run deploy 호출 줄을 돌려줌(가짜라 그 뒤 /healthz 는 실패해도 됨)."""
    runner.run("deploy", PROJECT_ID="aidul-agent", DEPLOY_IMAGE="asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:t1",
               **env)
    line = runner.call("gcloud run deploy")
    assert line, runner.calls()
    return line


def test_first_deploy_uses_demo_profile(runner: Runner) -> None:
    """처음 배포(서비스 없음): 0~3대·1 vCPU(쓸 때만 과금), 프로필을 서비스에 기록."""
    line = _deploy_call(runner.with_linux_gcloud())
    assert "--min-instances 0 --max-instances 3 --cpu 1 --memory 3Gi --cpu-boost" in line   # 웹 1.1 + Celery 워커 0.5 GiB
    assert "--no-cpu-throttling" in line and "DEPLOY_PROFILE=demo" in line and "UVICORN_WORKERS=1" in line


def test_existing_service_without_profile_keeps_prod_size(runner: Runner) -> None:
    """예전에 배포한 서비스(프로필 기록 없음)는 몰래 줄이지 않음 = prod."""
    line = _deploy_call(runner.with_linux_gcloud().with_service({"ENV": "production"}))
    assert "--min-instances 1 --max-instances 10 --cpu 2 --memory 4Gi --cpu-boost" in line and "DEPLOY_PROFILE=prod" in line
    assert "UVICORN_WORKERS=2" in line


def test_profile_is_kept_on_redeploy_and_can_be_overridden(runner: Runner) -> None:
    """다시 배포하면 지금 프로필 유지, PROFILE 을 주면 바뀜, 틀린 값은 gcloud 전에 멈춤."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    assert "--min-instances 0" in _deploy_call(runner)
    runner.log.unlink()
    assert "--min-instances 1 --max-instances 10" in _deploy_call(runner, PROFILE="prod")
    runner.log.unlink()
    res = runner.run("deploy", PROJECT_ID="aidul-agent", PROFILE="big")
    assert res.returncode == 2 and "demo 또는 prod" in res.stderr and runner.calls() == []


def test_allowed_hosts_kept_and_cors_domain_added(runner: Runner) -> None:
    """ALLOWED_HOSTS 는 지금 값을 유지(예전: *.run.app 로 되돌아감)하고 CORS 의 직접 도메인을 더함."""
    runner.with_linux_gcloud().with_service({"ALLOWED_HOSTS": "*.run.app,old.example.kr", "DEPLOY_PROFILE": "demo"})
    line = _deploy_call(runner, CORS_ORIGINS="https://test-aidul-agent.co.kr")
    # 127.0.0.1: 컨테이너 안 MCP 점검이 FastAPI 를 부를 때의 Host(밖에서는 이 Host 로 들어올 수 없음, 2026-12-17)
    assert "ALLOWED_HOSTS=*.run.app,old.example.kr,test-aidul-agent.co.kr,127.0.0.1@" in line
    assert "CORS_ORIGINS=https://test-aidul-agent.co.kr@" in line


def test_scale_changes_size_only(runner: Runner) -> None:
    """scale: PROFILE 필수, 크기·프로필만 바꾸는 update(이미지 재배포 없음)."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("scale", PROJECT_ID="aidul-agent")
    assert res.returncode == 2 and "PROFILE" in res.stderr
    res = runner.run("scale", PROJECT_ID="aidul-agent", PROFILE="prod")
    assert res.returncode == 0, res.stderr
    upd = runner.call("gcloud run services update")
    assert "--min-instances 1 --max-instances 10 --cpu 2 --memory 4Gi" in upd and "DEPLOY_PROFILE=prod,UVICORN_WORKERS=2" in upd
    assert not runner.call("gcloud run deploy")


# ── 7. 문서·CI·로그인 확인 도구 ──────────────────────────────────────────


def _code_lines(md: Path) -> list[str]:
    """마크다운 코드 블록 안의 줄."""
    out, inside = [], False
    for line in md.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            inside = not inside
            continue
        if inside:
            out.append(line)
    return out


def test_deploy_docs_have_no_placeholder_brackets_in_runnable_lines() -> None:
    """복사해 실행하는 GCP 줄(export·gcloud config set project)에 <자리표시> 없음 — 셸에서 < > 는 파일 입출력."""
    for md in (ROOT / "docs" / "RUN_GUIDE.md", ROOT / "docs" / "DEMO_ACCOUNTS.md"):
        for line in _code_lines(md):
            code = line.split("#", 1)[0]
            if re.match(r"\s*(export\s+(PROJECT_ID|CORS_ORIGINS|PROFILE)\b|gcloud config set project)", code):
                assert "<" not in code and ">" not in code, f"{md.name}: {line}"
    guide = (ROOT / "docs" / "RUN_GUIDE.md").read_text(encoding="utf-8")
    assert "Google Cloud SDK Shell" in guide and "install-gcloud" in guide and "PROFILE=prod" in guide


def test_cloudbuild_does_not_overwrite_cors_with_example() -> None:
    """CI 배포가 예시 주소로 CORS_ORIGINS 를 덮지 않음(기본 비움 = 지금 값 유지)."""
    text = (ROOT / "deploy" / "gcp" / "cloudbuild.yaml").read_text(encoding="utf-8")
    assert '_CORS_ORIGINS: ""' in text
    assert "CORS_ORIGINS=https://" not in text.split("steps:", 1)[1]


def test_verify_login_waits_for_cold_start() -> None:
    """로그인 확인 도구가 첫 /healthz 를 넉넉히(기본 120초) 기다림 — demo 프로필 0대에서 켜지는 시간."""
    res = subprocess.run(["python3", str(ROOT / "deploy" / "gcp" / "verify_login.py"), "--help"],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0 and "--health-timeout" in res.stdout and "120" in res.stdout


# ── 8. 2026-12-16 — API 가 꺼진 새 프로젝트에서 doctor 가 멈추지 않음 ─────────────────────

DEFAULT_ON = ("bigquery.googleapis.com,cloudresourcemanager.googleapis.com,logging.googleapis.com,"
              "serviceusage.googleapis.com,storage.googleapis.com,cloudbilling.googleapis.com")


def test_doctor_finishes_when_secret_manager_and_run_are_off(runner: Runner) -> None:
    """사용자 상황: 결제 ○ 뒤 Secret Manager·Cloud Run API 꺼짐 + 터미널 입력 열림 → 예전엔 멈춤, 지금은 끝까지."""
    runner.with_linux_gcloud()
    res = runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent",
                     FAKE_ENABLED=DEFAULT_ON, FAKE_PROMPT_ON="secrets,run")
    out = res.stdout
    assert res.returncode == 0, out + res.stderr
    assert "○ 결제 계정 연결" in out and "5/8 API" in out and "8/8 크기·비용" in out
    assert "아직 꺼진 API 9개" in out and "compute" in out and "secretmanager" in out
    assert "Secret Manager API 가 아직 꺼져 있어 확인을 건너뜀" in out
    assert "다음: " in out and "setup" in out.splitlines()[-1]
    assert not runner.call("gcloud secrets") and not runner.call("gcloud run")   # 꺼진 API 는 아예 부르지 않음


def test_every_gcloud_call_has_prompts_off_and_queries_close_keyboard(runner: Runner) -> None:
    """모든 gcloud 호출은 질문 꺼짐(CLOUDSDK_CORE_DISABLE_PROMPTS=1), 읽기 전용 조회는 표준 입력이 /dev/null."""
    runner.with_linux_gcloud()
    runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent", FAKE_ENABLED=DEFAULT_ON)
    lines = runner.env_calls()
    assert lines and all(ln.startswith("prompts=1 ") for ln in lines), lines
    queries = [ln for ln in lines if ":: --version" not in ln]
    assert queries and all("stdin=/dev/null" in ln for ln in queries), queries


def test_doctor_does_not_hang_even_if_api_list_is_unreadable(runner: Runner) -> None:
    """API 목록을 못 읽어도(권한·일시 장애) 질문이 꺼져 있어 꺼진 API 호출은 바로 실패하고 끝까지 진행."""
    runner.with_linux_gcloud()
    res = runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent", FAKE_PROMPT_ON="secrets,run")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "켜진 API 목록을 읽지 못했어요" in res.stdout and "아직 없는 비밀값" in res.stdout


def test_setup_enables_only_missing_apis_then_checks_network(runner: Runner) -> None:
    """setup: 꺼진 필수 API 만 한 번에 켜고(compute·iam 포함) → default 네트워크 확인 → 그다음 자원."""
    runner.with_linux_gcloud()
    runner.run("setup", PROJECT_ID="aidul-agent", FAKE_ENABLED=DEFAULT_ON, API_PROPAGATION_WAIT="0")
    calls = runner.calls()
    enable = runner.call("gcloud services enable")
    for api in ("run", "artifactregistry", "cloudbuild", "sqladmin", "secretmanager", "redis", "vpcaccess",
                "compute", "iam"):
        assert f"{api}.googleapis.com" in enable, enable
    assert "storage.googleapis.com" not in enable and "cloudresourcemanager.googleapis.com" not in enable
    i_enable = calls.index(enable)
    i_net = calls.index(runner.call("gcloud compute networks describe default"))
    i_repo = calls.index(runner.call("gcloud artifacts repositories describe"))
    assert i_enable < i_net < i_repo


def test_setup_creates_default_network_only_when_missing(runner: Runner) -> None:
    """default 네트워크가 끝내 없으면 자동 모드로 만듦(있으면 만들지 않음)."""
    runner.with_linux_gcloud()
    runner.run("setup", PROJECT_ID="aidul-agent", FAKE_ENABLED=DEFAULT_ON, API_PROPAGATION_WAIT="0",
               NETWORK_WAIT_S="0", FAKE_NO_NETWORK="1")
    assert runner.call("gcloud compute networks create default --subnet-mode=auto")
    runner.log.unlink()
    runner.run("setup", PROJECT_ID="aidul-agent", FAKE_ENABLED=DEFAULT_ON, API_PROPAGATION_WAIT="0")
    assert not runner.call("gcloud compute networks create")


def test_required_apis_cover_every_service_the_script_uses() -> None:
    """스크립트가 쓰는 gcloud 서비스마다 REQUIRED_APIS 에 API 가 있어야 함(새 명령을 넣고 API 를 빠뜨리는 실수 방지)."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    block = text.split("REQUIRED_APIS=(", 1)[1].split("\n)\n", 1)[0]   # 주석 속 괄호(MySQL)에서 끊기지 않게
    required = set(re.findall(r"([a-z]+)\.googleapis\.com", block))
    uses = {
        r"\bg(?:cloud|q) run ": "run", r"\bg(?:cloud|q) artifacts ": "artifactregistry",
        r"\bg(?:cloud|q) builds ": "cloudbuild", r"\bg(?:cloud|q) sql ": "sqladmin",
        r"\bg(?:cloud|q) secrets ": "secretmanager", r"\bg(?:cloud|q) redis ": "redis",
        r"vpc-access connectors": "vpcaccess", r"\bg(?:cloud|q) compute networks (?:describe|create) default": "compute",
        r"\bg(?:cloud|q) iam ": "iam", r"add-iam-policy-binding": "cloudresourcemanager",
        r"\bg(?:cloud|q) storage ": "storage",
    }
    for pattern, api in uses.items():
        if re.search(pattern, text):
            assert api in required, f"{pattern} 를 쓰는데 REQUIRED_APIS 에 {api} 가 없음"


# ── 9. 2026-12-16 오후 — build 가 Compute Engine 기본 계정으로 돌아 403(소스 버킷 읽기 권한 없음) ─────────

BUILD_SA = "aidul-build@aidul-agent.iam.gserviceaccount.com"
BUILD_BUCKET = "gs://aidul-agent-aidul-build"
ALL_ON = ",".join(f"{a}.googleapis.com" for a in (
    "run", "artifactregistry", "cloudbuild", "sqladmin", "secretmanager", "redis", "vpcaccess", "compute", "iam",
    "cloudresourcemanager", "storage", "logging"))
CRAWLER_JOB_SH = ROOT / "deploy" / "gcp" / "crawler_job.sh"


def test_build_uses_dedicated_account_with_resource_level_roles(runner: Runner) -> None:
    """처음 build: 빌드 전용 계정·버킷을 만들고, 권한은 그 버킷·그 저장소·로그 쓰기만 → 기다림 → 그 계정으로 빌드."""
    runner.with_linux_gcloud()
    res = runner.run("build", PROJECT_ID="aidul-agent")
    assert res.returncode == 0, res.stdout + res.stderr
    calls = runner.calls()
    create_sa = runner.call("gcloud iam service-accounts create aidul-build")
    create_bucket = runner.call(f"gcloud storage buckets create {BUILD_BUCKET}")
    assert create_sa and create_bucket
    assert "--location asia-northeast3" in create_bucket and "--uniform-bucket-level-access" in create_bucket
    assert "--public-access-prevention" in create_bucket
    assert runner.call(f"gcloud storage buckets update {BUILD_BUCKET} --lifecycle-file=")
    bucket_role = runner.call(f"gcloud storage buckets add-iam-policy-binding {BUILD_BUCKET}")
    repo_role = runner.call("gcloud artifacts repositories add-iam-policy-binding aidul")
    log_role = runner.call("gcloud projects add-iam-policy-binding aidul-agent --member serviceAccount:aidul-build@")
    assert "roles/storage.admin" in bucket_role and f"serviceAccount:{BUILD_SA}" in bucket_role
    assert "roles/artifactregistry.writer" in repo_role and "--location asia-northeast3" in repo_role
    assert "roles/logging.logWriter" in log_role
    submit = runner.call("gcloud builds submit")
    assert f"--service-account projects/aidul-agent/serviceAccounts/{BUILD_SA}" in submit
    assert f"--gcs-source-staging-dir {BUILD_BUCKET}/source" in submit and f"--gcs-log-dir {BUILD_BUCKET}/logs" in submit
    assert max(calls.index(c) for c in (create_sa, bucket_role, repo_role, log_role)) < calls.index(submit)
    # 넓은 권한·기본 계정에는 아무것도 주지 않음(최소 권한)
    joined = "\n".join(calls)
    assert "roles/editor" not in joined and "-compute@" not in joined and "cloudbuild.builds.builder" not in joined
    assert not [c for c in calls if c.startswith("gcloud projects add-iam-policy-binding") and "storage.admin" in c]
    assert "퍼지기를" in res.stdout                                  # 새로 준 권한 → 기다림 안내
    assert (ROOT / "deploy" / "gcp" / ".last_image").read_text(encoding="utf-8").startswith(
        "asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:")


def test_build_again_skips_account_setup_and_wait(runner: Runner) -> None:
    """두 번째 build: 계정·권한이 이미 있으면 아무것도 만들지 않고 기다리지도 않음(멱등)."""
    runner.with_linux_gcloud()
    res = runner.run("build", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", BUILD_IAM_WAIT="999")
    assert res.returncode == 0, res.stdout + res.stderr
    assert not runner.call("gcloud iam service-accounts create") and not runner.call("gcloud storage buckets create")
    assert not [c for c in runner.calls() if "add-iam-policy-binding" in c]
    assert "퍼지기를" not in res.stdout and len([c for c in runner.calls() if c.startswith("gcloud builds submit")]) == 1


def test_build_retries_once_only_while_new_permissions_propagate(runner: Runner) -> None:
    """방금 준 권한으로 403 → 한 번만 다시(성공). 두 번 모두 실패하면 고칠 한 줄과 함께 종료 1."""
    runner.with_linux_gcloud()
    res = runner.run("build", PROJECT_ID="aidul-agent", FAKE_BUILD_FAIL_TIMES="1")
    assert res.returncode == 0, res.stdout + res.stderr
    assert len([c for c in runner.calls() if c.startswith("gcloud builds submit")]) == 2
    assert "한 번만 다시" in res.stdout

    (runner.tmp / "second").mkdir()
    other = Runner(runner.tmp / "second")
    other.with_linux_gcloud()
    res = other.run("build", PROJECT_ID="aidul-agent", FAKE_BUILD_FAIL_TIMES="5")
    assert res.returncode == 1
    assert len([c for c in other.calls() if c.startswith("gcloud builds submit")]) == 2
    assert "빌드 계정 권한 오류" in res.stderr and "doctor" in res.stderr


def test_build_does_not_retry_when_permissions_are_old(runner: Runner) -> None:
    """권한을 새로 주지 않았는데(이미 있음) 403 이면 기다려도 소용없으므로 다시 하지 않고 바로 안내."""
    runner.with_linux_gcloud()
    res = runner.run("build", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", FAKE_BUILD_FAIL_TIMES="1")
    assert res.returncode == 1
    assert len([c for c in runner.calls() if c.startswith("gcloud builds submit")]) == 1
    assert "빌드 계정 권한 오류" in res.stderr


def test_build_failure_hint_names_compute_default_account(runner: Runner) -> None:
    """사용자 화면과 같은 오류(Compute Engine 기본 계정)가 나오면 그 이유를 그대로 알려 줌."""
    runner.with_linux_gcloud()
    err = ("ERROR: (gcloud.builds.submit) INVALID_ARGUMENT: could not resolve source: googleapi: Error 403: "
           "123456789012-compute@developer.gserviceaccount.com does not have storage.objects.get access")
    res = runner.run("build", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", FAKE_BUILD_FAIL_TIMES="1",
                     FAKE_BUILD_ERR=err)
    assert res.returncode == 1 and "Compute Engine 기본 계정" in res.stderr


def test_build_without_repository_points_to_setup(runner: Runner) -> None:
    """이미지 저장소가 없으면(setup 전) 계정만 만들다 멈추지 않고 setup 으로 안내."""
    runner.with_linux_gcloud()
    res = runner.run("build", PROJECT_ID="aidul-agent", FAKE_NO_REPO="1")
    assert res.returncode == 2 and "setup" in res.stderr
    assert not runner.call("gcloud builds submit")


def test_setup_prepares_build_account_without_waiting(runner: Runner) -> None:
    """setup 도 빌드 계정을 준비(이후 단계가 몇 분 걸리므로 여기서는 기다리지 않음)."""
    runner.with_linux_gcloud()
    # 끝의 비밀값 입력은 대화형(read -s)이라 입력이 닫힌 시험에서는 거기서 끝남 — 그 앞 단계 순서만 확인
    res = runner.run("setup", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, BUILD_IAM_WAIT="999")
    calls = runner.calls()
    i_build_sa = calls.index(runner.call("gcloud iam service-accounts create aidul-build"))
    i_sql = calls.index(runner.call("gcloud sql instances describe"))
    assert i_build_sa < i_sql and "퍼지기를" not in res.stdout


def test_doctor_reports_build_account_and_cloud_sql_networks(runner: Runner) -> None:
    """doctor 6/8: 빌드 계정이 없으면 △ + '다음: build', 있으면 ○. Cloud SQL 허용 네트워크가 열려 있으면 △."""
    runner.with_linux_gcloud()
    res = runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON,
                     FAKE_SECRETS_EXIST="1")
    out = res.stdout
    assert res.returncode == 0, out + res.stderr
    assert "6/8 비밀값·빌드 계정·업로드 제외" in out and "필요한 API 12개 모두 켜짐" in out
    assert "△ 빌드 전용 계정 aidul-build 준비 전" in out and "Compute Engine 기본 계정" in out
    assert "○ Cloud SQL 직접 접속 막힘" in out
    assert "다음: " in out.splitlines()[-1] and "build" in out.splitlines()[-1]
    assert not [c for c in runner.calls() if "create" in c.split()[:4] or "add-iam-policy-binding" in c]   # 점검은 바꾸지 않음

    runner.log.unlink()
    res = runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON,
                     FAKE_SECRETS_EXIST="1", FAKE_BUILD_READY="1", FAKE_SQL_NETS="0.0.0.0/0")
    out = res.stdout
    assert "○ 빌드 전용 계정 aidul-build" in out and "배포할 준비가 됐어요" in out.splitlines()[-1]
    assert "△ Cloud SQL 허용 네트워크가 열려 있어요(0.0.0.0/0)" in out and "--clear-authorized-networks" in out
    assert all("stdin=/dev/null" in ln for ln in runner.env_calls() if ":: --version" not in ln)


def test_crawler_job_build_uses_the_same_build_account(runner: Runner) -> None:
    """crawler_job.sh build 도 같은 빌드 전용 계정·버킷(없으면 build-account 안내, 기본 계정으로 빌드하지 않음)."""
    runner.with_linux_gcloud()
    res = runner.run("build", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent")
    assert res.returncode == 2 and "build-account" in res.stderr and not runner.call("gcloud builds submit")
    res = runner.run("build", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1")
    assert res.returncode == 0, res.stdout + res.stderr
    submit = runner.call("gcloud builds submit")
    assert f"--service-account projects/aidul-agent/serviceAccounts/{BUILD_SA}" in submit
    assert f"--gcs-source-staging-dir {BUILD_BUCKET}/source" in submit and f"--gcs-log-dir {BUILD_BUCKET}/logs" in submit


def test_build_account_command_is_idempotent(runner: Runner) -> None:
    """build-account 를 두 번 실행해도 두 번째는 아무것도 만들거나 주지 않음."""
    runner.with_linux_gcloud()
    assert runner.run("build-account", PROJECT_ID="aidul-agent").returncode == 0
    first = len([c for c in runner.calls() if "create" in c or "add-iam-policy-binding" in c])
    assert first >= 5
    assert runner.run("build-account", PROJECT_ID="aidul-agent").returncode == 0
    assert len([c for c in runner.calls() if "create" in c or "add-iam-policy-binding" in c]) == first


def test_build_turns_on_only_the_apis_it_needs(runner: Runner) -> None:
    """예전 setup 으로 준비한 프로젝트에서 build 만 다시 해도 되게: 빌드에 필요한 API 중 꺼진 것만 켬(DB·Redis 등은 건드리지 않음)."""
    runner.with_linux_gcloud()
    on = ALL_ON.replace(",logging.googleapis.com", "")
    res = runner.run("build", PROJECT_ID="aidul-agent", FAKE_ENABLED=on, FAKE_BUILD_READY="1")
    assert res.returncode == 0, res.stdout + res.stderr
    enable = runner.call("gcloud services enable")
    assert enable.split()[3:4] == ["logging.googleapis.com"] and "sqladmin" not in enable and "redis" not in enable
    runner.log.unlink()
    runner.run("build", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_BUILD_READY="1")
    assert not runner.call("gcloud services enable")



# ── 10. 2026-12-16 저녁 — deploy 가 'failed to start and listen on the port … PORT=8080' ────────────────
# 원인 ①: 외부 키 시크릿 자리표시 'unset' 을 그대로 연결 → 앱이 진짜 키로 알고 시작 때 OpenAI 임베딩 → 401 → 시작 실패
# 원인 ②: 이미지가 워커 2개 고정(워커 1개 ≈ 1.1 GiB) → 2 GiB 인스턴스에서 한도, 1 vCPU 에서 워커 재시작 반복
# 다음 함정: 버킷 마운트(/app/reports)는 기본 root 소유 → 앱 사용자(uid 10001)가 카드 PNG 를 못 씀

DOCKERFILE = ROOT / "Dockerfile"
REAL_KEY = "sk-test-REALKEY-should-never-appear-0123456789"


def _env_part(line: str) -> str:
    """gcloud run deploy 줄의 --set-env-vars 값."""
    return line.split("--set-env-vars ", 1)[1].split(" --set-secrets", 1)[0]


def _secret_part(line: str) -> str:
    """gcloud run deploy 줄의 --set-secrets 값."""
    return line.split("--set-secrets ", 1)[1].split(" ", 1)[0]


def test_placeholder_keys_are_not_connected_as_secrets(runner: Runner) -> None:
    """setup 에서 Enter(= 'unset')인 외부 키는 시크릿으로 연결하지 않고 빈 값 — 앱은 '키 없음'(오프라인 엔진)으로 뜸."""
    line = _deploy_call(runner.with_linux_gcloud())
    secrets, envs = _secret_part(line), _env_part(line)
    for env, name in (("OPENAI_API_KEY", "aidul-openai-api-key"), ("DATA_GO_KR_SERVICE_KEY", "aidul-data-go-kr-key"),
                      ("CAREERNET_API_KEY", "aidul-careernet-key"), ("KOSIS_API_KEY", "aidul-kosis-key"),
                      ("EASYLAW_API_KEY", "aidul-easylaw-key"), ("NL_CERT_KEY", "aidul-nl-cert-key"),
                      ("ASSEMBLY_API_KEY", "aidul-assembly-key")):
        assert f"{env}={name}" not in secrets
        assert f"@{env}=@" in envs + "@"
    for required in ("MYSQL_PASSWORD=", "JWT_SECRET=", "API_KEYS=", "DEMO_ACCOUNTS="):
        assert required in secrets


def test_real_key_is_connected_and_its_value_never_printed(runner: Runner) -> None:
    """값이 있는 키만 시크릿으로 연결. 판정은 값을 읽지만 화면·gcloud 호출 기록 어디에도 값이 남지 않음."""
    runner.with_linux_gcloud()
    res = runner.run("deploy", PROJECT_ID="aidul-agent",
                     DEPLOY_IMAGE="asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:t1",
                     FAKE_KEYS=f"aidul-openai-api-key={REAL_KEY}")
    line = runner.call("gcloud run deploy")
    assert "OPENAI_API_KEY=aidul-openai-api-key:latest" in _secret_part(line)
    assert "@OPENAI_API_KEY=@" not in _env_part(line) + "@" and "@DATA_GO_KR_SERVICE_KEY=" in _env_part(line)
    assert "OPENAI_API_KEY 연결" in res.stdout and "DATA_GO_KR_SERVICE_KEY 없음" in res.stdout
    every = res.stdout + res.stderr + "\n".join(runner.calls()) + runner.log.with_name(runner.log.name + ".env").read_text()
    assert REAL_KEY not in every


def test_deploy_sizes_workers_to_profile_and_mounts_bucket_for_app_user(runner: Runner) -> None:
    """demo: 워커 1·2Gi·시작 CPU 부스트 / prod: 워커 2·4Gi. 버킷 마운트는 앱 사용자 uid/gid(10001)로."""
    runner.with_linux_gcloud()
    demo = _deploy_call(runner)
    assert "UVICORN_WORKERS=1" in _env_part(demo) and "--memory 3Gi --cpu-boost" in demo
    assert "--add-volume name=reports,type=cloud-storage,bucket=aidul-agent-aidul-reports,mount-options=uid=10001;gid=10001" in demo
    runner.log.unlink()
    prod = _deploy_call(runner, PROFILE="prod")
    assert "UVICORN_WORKERS=2" in _env_part(prod) and "--cpu 2 --memory 4Gi --cpu-boost" in prod


def _load_serve():
    """backend/scripts/serve.py(컨테이너 시작 프로그램)를 모듈로."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location("serve_under_test", ROOT / "backend" / "scripts" / "serve.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_dockerfile_start_command_matches_deploy_assumptions() -> None:
    """Dockerfile 의 실행 사용자 uid = deploy.sh RUN_UID, 시작 프로그램은 serve.py(웹 워커 수 UVICORN_WORKERS 기본 2 =
    Compose 그대로, 상태 확인 30초), Compose 의 api 는 이미지 CMD 그대로·worker 는 따로(2026-12-17)."""
    docker = DOCKERFILE.read_text(encoding="utf-8")
    uid = re.search(r"useradd --uid (\d+)", docker).group(1)
    assert re.search(rf'RUN_UID="\$\{{RUN_UID:-{uid}\}}"', DEPLOY_SH.read_text(encoding="utf-8"))
    cmd = json.loads(next(ln for ln in docker.splitlines() if ln.startswith("CMD "))[4:])
    assert cmd == ["python", "scripts/serve.py"] and "COPY backend/scripts/serve.py ./scripts/serve.py" in docker
    argv = _load_serve().uvicorn_argv({"PORT": "8080"})
    assert argv[:2] == ["uvicorn", "app.main:app"] and argv[argv.index("--workers") + 1] == "2"
    assert argv[argv.index("--timeout-worker-healthcheck") + 1] == "30" and "--no-server-header" in argv
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    api_block = compose.split("\n  api:", 1)[1].split("\n  worker", 1)[0]
    assert "command:" not in api_block and "RUN_CELERY_WORKER" not in compose   # Compose 는 웹만, 워커는 worker 서비스
    # 빌드 로그 경고 끄기는 빌드 단계에서만(실행 환경 변수로 남기지 않음)
    assert "ENV DEBIAN_FRONTEND" not in docker and "export DEBIAN_FRONTEND=noninteractive" in docker


def test_old_build_record_asks_for_rebuild_before_deploy(runner: Runner) -> None:
    """예전 시작 명령(워커 2개 고정)으로 만든 이미지 기록이면 deploy 전에 build 다시 안내(gcloud run deploy 0번)."""
    record = ROOT / "deploy" / "gcp" / ".last_image"
    saved = record.read_text(encoding="utf-8") if record.exists() else None
    try:
        record.write_text("asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:20261216-122646\n", encoding="utf-8")
        runner.with_linux_gcloud()
        res = runner.run("deploy", PROJECT_ID="aidul-agent")
        assert res.returncode == 2 and "build" in res.stderr and "Celery" in res.stderr
        assert not runner.call("gcloud run deploy")
        doc = runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON,
                         FAKE_SECRETS_EXIST="1", FAKE_BUILD_READY="1")
        assert "예전 시작 명령" in doc.stdout and "build" in doc.stdout.splitlines()[-1]
        record.write_text("asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:t2\nstart-contract=3\n",
                          encoding="utf-8")
        runner.log.unlink()
        res = runner.run("deploy", PROJECT_ID="aidul-agent")
        assert "aidul-agent:t2" in runner.call("gcloud run deploy")
    finally:
        if saved is None:
            record.unlink(missing_ok=True)
        else:
            record.write_text(saved, encoding="utf-8")


def _log_file(tmp: Path, entries: list[dict]) -> Path:
    """가짜 Cloud Logging 결과(최신 → 과거 순, gcloud logging read --format json 모양)."""
    path = tmp / "logs.json"
    path.write_text(json.dumps(list(reversed(entries)), ensure_ascii=False), encoding="utf-8")
    return path


USER_REVISION_LOGS = [  # 사용자 리비전에서 나올 모양(이 작업 환경 재현 로그를 Cloud Run 형식으로)
    {"timestamp": "2026-12-16T03:31:50Z", "severity": "DEFAULT", "textPayload": "INFO:     Started parent process [1]"},
    {"timestamp": "2026-12-16T03:31:58Z", "severity": "INFO",
     "jsonPayload": {"message": "LLM 공급자: OpenAI gpt-6-luna"}},
    {"timestamp": "2026-12-16T03:32:01Z", "severity": "ERROR",
     "jsonPayload": {"message": "OpenAI 문서 임베딩 실패", "exc_type": "AuthenticationError"}},
    {"timestamp": "2026-12-16T03:32:01Z", "severity": "ERROR",
     "textPayload": "openai.AuthenticationError: Error code: 401 - {'error': {'message': 'Incorrect API key provided: "
                    "unset.', 'code': 'invalid_api_key'}} key=sk-proj-abcdefghijklmnop"},
    {"timestamp": "2026-12-16T03:32:01Z", "severity": "ERROR", "textPayload": "ERROR:    Application startup failed. Exiting."},
    {"timestamp": "2026-12-16T03:32:02Z", "severity": "ERROR",
     "textPayload": "ERROR:    Child process [7] failed to start, stopping the parent process."},
]


def test_failed_deploy_prints_revision_logs_with_cause(runner: Runner, tmp_path: Path) -> None:
    """배포가 실패하면 그 리비전 로그를 읽어 원인(가짜 OpenAI 키·시작 실패)을 보여 주고 종료 1. 키처럼 보이는 글자는 ***."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})   # 실패해도 서비스·리비전은 만들어짐
    res = runner.run("deploy", PROJECT_ID="aidul-agent",
                     DEPLOY_IMAGE="asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:t1",
                     FAKE_DEPLOY_FAIL="1", FAKE_LOGS_JSON=str(_log_file(tmp_path, USER_REVISION_LOGS)))
    assert res.returncode == 1
    out = res.stdout
    assert "리비전 aidul-agent-00001-gnd 의 최근 로그" in out
    assert "[openai_key]" in out and "[startup_failed]" in out and "Incorrect API key provided" in out
    assert out.index("Started parent process") < out.index("stopping the parent process")   # 시간 순서
    assert "sk-proj-abcdefghijklmnop" not in out and "***" in out
    read = runner.call("gcloud logging read")
    assert 'resource.labels.revision_name="aidul-agent-00001-gnd"' in read
    assert "배포 실패" in res.stderr and "logs" in res.stderr
    assert all("stdin=/dev/null" in ln for ln in runner.env_calls() if ":: logging read" in ln)


def test_logs_command_shows_latest_revision(runner: Runner, tmp_path: Path) -> None:
    """logs: 최근 리비전 로그 + 원인 안내(메모리 한도), REVISION 으로 다른 리비전도. 서비스가 없으면 deploy 안내."""
    runner.with_linux_gcloud()
    res = runner.run("logs", PROJECT_ID="aidul-agent")
    assert res.returncode == 1 and "아직 리비전이 없어요" in res.stdout
    runner.with_service({"DEPLOY_PROFILE": "demo"})
    mem = [{"timestamp": "2026-12-16T03:40:00Z", "severity": "ERROR",
            "textPayload": "Memory limit of 2048 MiB exceeded with 2101 MiB used. Consider increasing the memory limit"}]
    res = runner.run("logs", PROJECT_ID="aidul-agent", FAKE_LOGS_JSON=str(_log_file(tmp_path, mem)))
    assert res.returncode == 0 and "[memory]" in res.stdout and "워커 1개" in res.stdout
    res = runner.run("logs", PROJECT_ID="aidul-agent", REVISION="aidul-agent-00002-abc",
                     FAKE_LOGS_JSON=str(_log_file(tmp_path, [])))
    assert "aidul-agent-00002-abc" in res.stdout and "로그가 아직 없어요" in res.stdout


def test_doctor_shows_external_key_status_without_values(runner: Runner) -> None:
    """doctor 6/8: 외부 키는 있음/없음만(값은 표시하지 않음)."""
    runner.with_linux_gcloud()
    res = runner.run("doctor", keyboard_open=True, timeout=30, PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON,
                     FAKE_SECRETS_EXIST="1", FAKE_BUILD_READY="1", FAKE_KEYS=f"aidul-kosis-key={REAL_KEY}")
    assert "OPENAI_API_KEY 없음" in res.stdout and "KOSIS_API_KEY 있음" in res.stdout
    assert REAL_KEY not in res.stdout + res.stderr


# ── 2026-12-17 「연동 상태」 오류 6개(Celery·MCP·웹크롤러·생활법령·국립중앙도서관·열린국회정보) ─────────────
# 공통 원인: Cloud Run 은 backend/.env 를 읽지 않음(업로드·이미지에서 빠짐) — 설정은 deploy.sh 의 환경 변수·시크릿으로만
LAW_KEY = "law-REALVALUE-0123456789abcdef"
NL_KEY = "nl-REALVALUE-fedcba9876543210"
DEPLOY_IMG = "asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-agent:t1"


def _write_env(runner: Runner, text: str) -> Path:
    """시험용 backend/.env(실제 저장소의 .env 와 따로)."""
    path = runner.tmp / "backend.env"
    path.write_text(text, encoding="utf-8")
    return path


def test_deploy_turns_on_in_container_celery_and_mcp_check(runner: Runner) -> None:
    """CASE 1·2: JOB_RUNNER=background 고정 → auto + 같은 컨테이너 Celery 워커, MCP 키 = API_KEYS(키 1개) 시크릿."""
    line = _deploy_call(runner.with_linux_gcloud())
    envs, secrets = _env_part(line) + "@", _secret_part(line)
    for item in ("JOB_RUNNER=auto", "CELERY_BROKER_URL=redis://10.0.0.3:6379/1", "CELERY_RESULT_BACKEND=redis://10.0.0.3:6379/1",
                 "RUN_CELERY_WORKER=true", "CELERY_CONCURRENCY=2", "MCP_CHECK=true",
                 "AIDUL_MCP_API_BASE_URL=http://127.0.0.1:8080", "CRAWLER_JOB="):
        assert f"@{item}@" in envs, item
    assert "JOB_RUNNER=background" not in envs and "REDIS_URL=redis://10.0.0.3:6379/0" in envs   # 세션 DB 0, Celery DB 1
    assert "AIDUL_MCP_API_KEY=aidul-api-keys:latest" in secrets
    assert re.search(r"@ALLOWED_HOSTS=[^@]*\b127\.0\.0\.1\b", envs)
    assert "fake-service-key-0123" not in "\n".join(runner.calls())   # 판정은 값을 읽지만 명령줄에는 이름만


def test_mcp_key_is_not_guessed_when_api_keys_holds_several(runner: Runner) -> None:
    """API_KEYS 에 키가 여러 개면 어느 것을 쓸지 모르므로 연결하지 않고 빈 값 + 안내(「연동 상태」가 고치는 곳을 알려 줌)."""
    runner.with_linux_gcloud()
    res = runner.run("deploy", PROJECT_ID="aidul-agent", DEPLOY_IMAGE=DEPLOY_IMG, FAKE_API_KEYS="key-a,key-b")
    line = runner.call("gcloud run deploy")
    assert "AIDUL_MCP_API_KEY" not in _secret_part(line) and "@AIDUL_MCP_API_KEY=@" in _env_part(line) + "@"
    assert "여러 개" in res.stdout and "key-a" not in res.stdout + res.stderr


def test_keys_moves_env_values_to_secret_manager_via_stdin_only(runner: Runner) -> None:
    """CASE 4~6: .env 의 키 → Secret Manager. 값은 표준 입력으로만(명령줄·화면에 없음), 허용한 7개 키만, 자리표시는 안 옮김."""
    runner.with_linux_gcloud()
    env_file = _write_env(runner, f"EASYLAW_API_KEY={LAW_KEY}\nNL_CERT_KEY=\"{NL_KEY}\"  # 국립중앙도서관\n"
                                  "ASSEMBLY_API_KEY=unset\nKOSIS_API_KEY=<여기에 키>\nCAREERNET_API_KEY=키 넣기\n"
                                  "MYSQL_PASSWORD=never-moved-pw\nJWT_SECRET=never-moved-jwt\n")
    res = runner.run("keys", PROJECT_ID="aidul-agent", KEYS_ENV_FILE=str(env_file))
    assert res.returncode == 0, res.stdout + res.stderr
    state = Path(str(runner.log) + ".state")
    assert (state / "secret-aidul-easylaw-key").read_text(encoding="utf-8") == LAW_KEY
    assert (state / "secret-aidul-nl-cert-key").read_text(encoding="utf-8") == NL_KEY       # 따옴표·줄 끝 주석은 Compose 규칙대로
    for skipped in ("aidul-assembly-key", "aidul-kosis-key", "aidul-careernet-key"):
        assert not (state / f"secret-{skipped}").exists()
    assert not list(state.glob("secret-*mysql*")) and not list(state.glob("secret-*jwt*"))  # 운영 비밀값은 .env 에서 안 옮김
    every = res.stdout + res.stderr + "\n".join(runner.calls())
    assert LAW_KEY not in every and NL_KEY not in every and "never-moved" not in every
    out = {ln.split()[1]: ln for ln in res.stdout.splitlines() if ln.strip()[:1] in {"○", "△", "—"}}
    assert "GCP 에 넣음 … 완료" in out["EASYLAW_API_KEY"] and "<자리표시>" in out["KOSIS_API_KEY"]
    assert "띄어쓰기" in out["CAREERNET_API_KEY"] and "deploy" in res.stdout.splitlines()[-1]
    runner.log.unlink()   # 다시 실행 → 같음(새 버전을 만들지 않음)
    again = runner.run("keys", PROJECT_ID="aidul-agent", KEYS_ENV_FILE=str(env_file))
    assert again.returncode == 0 and "같음" in again.stdout
    assert not [c for c in runner.calls() if "secrets versions add" in c or "secrets create" in c]


def test_deploy_points_to_keys_when_only_env_has_the_key(runner: Runner) -> None:
    """.env 에만 있는 키는 deploy 가 '먼저 keys' 라고 알려 주고, 값을 명령줄로 넘기지 않음(빈 값으로 배포)."""
    runner.with_linux_gcloud()
    env_file = _write_env(runner, f"EASYLAW_API_KEY={LAW_KEY}\n")
    res = runner.run("deploy", PROJECT_ID="aidul-agent", DEPLOY_IMAGE=DEPLOY_IMG, KEYS_ENV_FILE=str(env_file))
    line = runner.call("gcloud run deploy")
    assert "EASYLAW_API_KEY" in res.stdout and "keys" in res.stdout and "Cloud Run 은 .env 를 읽지 않아요" in res.stdout
    assert "@EASYLAW_API_KEY=@" in _env_part(line) + "@"
    assert LAW_KEY not in res.stdout + res.stderr + "\n".join(runner.calls())


def test_key_flags_prints_names_only(runner: Runner) -> None:
    """crawler_job.sh 가 쓰는 판정: 값이 있는 시크릿만 연결 인자로(이름만), 나머지는 빈 값."""
    res = runner.with_linux_gcloud().run("key-flags", PROJECT_ID="aidul-agent", FAKE_KEYS=f"aidul-nl-cert-key={NL_KEY}")
    flags = dict(ln.split("=", 1) for ln in res.stdout.splitlines() if ln.startswith(("secrets=", "empty=")))
    assert res.returncode == 0 and flags["secrets"] == ",NL_CERT_KEY=aidul-nl-cert-key:latest"
    assert "@ASSEMBLY_API_KEY=" in flags["empty"] and "@EASYLAW_API_KEY=" in flags["empty"]
    assert NL_KEY not in res.stdout + res.stderr


def test_crawler_builds_job_schedules_runs_once_and_links_service(runner: Runner) -> None:
    """CASE 3: deploy.sh crawler = 수집 이미지 빌드 → Cloud Run Job → 스케줄러 → 지금 한 번 → 웹 서비스에 Job 이름."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"}, image="img:web")
    record = ROOT / "deploy" / "gcp" / ".last_crawler_image"
    try:
        res = runner.run("crawler", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", timeout=90,
                         FAKE_KEYS=f"aidul-easylaw-key={LAW_KEY}")
        assert res.returncode == 0, res.stdout + res.stderr
        calls = runner.calls()
        submit, job = runner.call("gcloud builds submit"), runner.call("gcloud run jobs deploy aidul-crawler")
        execute, link = runner.call("gcloud run jobs execute aidul-crawler"), runner.call("gcloud run services update aidul-agent")
        sched = next(c for c in calls if c.startswith("gcloud scheduler jobs") and " http " in c)
        assert all((submit, job, execute, link, sched))
        assert "mount-options=uid=10001;gid=10001" in job and "--set-cloudsql-instances aidul-agent:asia-northeast3:aidul-mysql" in job
        assert "EASYLAW_API_KEY=aidul-easylaw-key:latest" in job and "@NL_CERT_KEY=" in job   # 값 없는 키는 빈 값
        assert "--schedule */10 0-5 * * * --time-zone Asia/Seoul" in sched and "--args=--force" in execute
        assert "CRAWLER_JOB=aidul-crawler@CRAWLER_SCHEDULE=*/10 0-5 * * *" in link and "--image" not in link
        assert calls.index(submit) < calls.index(job) < calls.index(sched) < calls.index(execute) < calls.index(link)
        assert not [c for c in calls if "runWithOverrides" in c or "jobsExecutor" in c]   # 웹 계정에 실행 권한을 주지 않음
        assert LAW_KEY not in res.stdout + res.stderr + "\n".join(calls)
        assert record.read_text(encoding="utf-8").startswith("asia-northeast3-docker.pkg.dev/aidul-agent/aidul/aidul-crawler:")
    finally:
        record.unlink(missing_ok=True)


def test_crawler_job_keeps_discovery_files_on_the_bucket(runner: Runner) -> None:
    """2026-12-18: Job 은 실행마다 새 컨테이너 → 작품 찾기 대기열 사본·Open API 본문을 버킷 마운트(/app/reports/crawler)에."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"}, image="img:web")
    record = ROOT / "deploy" / "gcp" / ".last_crawler_image"
    try:
        assert runner.run("crawler", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", timeout=90).returncode == 0
        job = runner.call("gcloud run jobs deploy aidul-crawler")
        assert "@CRAWL_DISCOVERY_DIR=/app/reports/crawler" in job
        assert "--task-timeout 900s" in job  # 작품 찾기 9분 + 시작·정리(600초면 마지막 기록 전에 끊길 수 있음)
        assert "bucket=aidul-agent-aidul-reports" in job and "mount-path=/app/reports" in job  # 같은 버킷 안
    finally:
        record.unlink(missing_ok=True)


def test_crawler_job_status_shows_the_last_automatic_check(runner: Runner) -> None:
    """crawler_job.sh status: 마지막 자동 확인(한국 시각·할 일·이유) — '밤새 쉼'이 기준 때문인지 바로 보임."""
    tick = {"auto_run": {"at": "2026-12-17T20:50:31+00:00", "task": "idle", "status": "idle", "exit_code": 0,
                         "reason": "최근 7일 동안 새로 모은 글 57편 — 사람 검토 속도에 맞춰 작품 찾기 쉼(기준 40편)"},
            "run_crawl": {"ok": True}}
    res = runner.with_linux_gcloud().run("status", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent",
                                         FAKE_STATUS_JSON=json.dumps(tick, ensure_ascii=False), timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "시각(한국) 12-18 05:50 · 할 일 idle · 결과 idle" in res.stdout and "새로 모은 글 57편" in res.stdout
    cat = runner.call("gcloud storage cat gs://aidul-agent-aidul-reports/crawler_status.json")
    assert cat and "--project aidul-agent" in cat
    none = runner.run("status", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent", timeout=60)
    assert none.returncode == 0 and "기록 파일이 아직 없어요" in none.stdout
    old = runner.run("status", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent", timeout=60,
                     FAKE_STATUS_JSON=json.dumps({"run_crawl": {"ok": True}}))
    assert old.returncode == 0 and "deploy.sh crawler" in old.stdout


def test_crawler_needs_the_web_service_first(runner: Runner) -> None:
    res = runner.with_linux_gcloud().run("crawler", PROJECT_ID="aidul-agent")
    assert res.returncode == 2 and "deploy" in res.stderr and not runner.call("gcloud builds submit")


def test_deploy_links_an_existing_crawler_job(runner: Runner) -> None:
    """수집 Job 이 있으면 다시 deploy 해도 Job 이름이 유지됨(「연동 상태」 웹크롤러 줄)."""
    line = _deploy_call(runner.with_linux_gcloud(), FAKE_CRAWLER_JOB="1")
    assert "@CRAWLER_JOB=aidul-crawler@CRAWLER_SCHEDULE=*/10 0-5 * * *@" in _env_part(line)


def test_doctor_reports_the_crawler_job(runner: Runner) -> None:
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    common = {"PROJECT_ID": "aidul-agent", "FAKE_ENABLED": ALL_ON, "FAKE_SECRETS_EXIST": "1", "FAKE_BUILD_READY": "1"}
    missing = runner.run("doctor", keyboard_open=True, timeout=30, **common)
    assert "△ 웹크롤러 수집 작업(Cloud Run Job aidul-crawler)이 없어요" in missing.stdout and " crawler" in missing.stdout
    there = runner.run("doctor", keyboard_open=True, timeout=30, FAKE_CRAWLER_JOB="1", **common)
    assert "○ 웹크롤러 수집 작업(Cloud Run Job aidul-crawler)" in there.stdout


def test_crawler_job_script_matches_the_crawler_image_user() -> None:
    """버킷 마운트 uid = Dockerfile.crawler 의 실행 사용자(기본 root 소유라 실행 기록을 못 쓰던 함정)."""
    docker = (ROOT / "deploy" / "gcp" / "Dockerfile.crawler").read_text(encoding="utf-8")
    uid = re.search(r"useradd[^\n]*--uid (\d+)", docker).group(1)
    script = (ROOT / "deploy" / "gcp" / "crawler_job.sh").read_text(encoding="utf-8")
    assert f'RUN_UID="${{RUN_UID:-{uid}}}"' in script and "CLOUDSDK_CORE_DISABLE_PROMPTS=1" in script


# ── 2026-12-17 오후 「연동 상태」 MCP·공공데이터포털·KOSIS·생활법령·열린국회정보 ─────────────────────────────────
# CASE 1: API_KEYS 시크릿 끝 줄바꿈(setup 의 openssl 출력) → MCP 키가 FastAPI 키와 다름 + 헤더 오류
# CASE 2~5: Cloud Run 공유 IP 풀을 기관 서버가 막음 → 서울 고정 IP(Cloud NAT) egress
EGRESS_IP = "203.0.113.10"   # 문서용 예시 주소(RFC 5737)


HEALTHY = {"status": "ok", "components": {"store": "mysql", "session_store": "redis"}}
MEMORY_ONLY = {"status": "ok", "components": {"store": "memory", "session_store": "memory"}}


@pytest.fixture
def health_server():
    """가짜 Cloud Run 서비스. 진짜처럼 'z 로 끝나는 주소'(/healthz)는 컨테이너에 닿지 않고 404(2026-12-18 오후 —
    예전 가짜는 /healthz 에 200 을 줘서 운영과 달랐고, 그래서 시험은 통과했는데 운영 egress 는 늘 되돌렸음).
    state['body'] 는 기본 응답, state['sequence'] 에 (HTTP 상태, 본문)을 넣으면 /health 요청마다 차례로 씀(마지막은 반복).
    state['paths'] 에 요청 경로가 쌓임. state['health_404'] 가 참이면 /health 도 404(이 패치 전 이미지)."""
    state = {"body": HEALTHY, "sequence": [], "paths": [], "health_404": False}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # http.server 규칙(메서드 이름 고정)
            state["paths"].append(self.path)
            code, body = 200, state["body"]
            if self.path.rstrip("/").endswith("z") or self.path != "/health" or state["health_404"]:
                code = 404   # Cloud Run 예약 주소·없는 주소
            elif state["sequence"]:
                code, body = state["sequence"].pop(0) if len(state["sequence"]) > 1 else state["sequence"][0]
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # 시험 출력 조용히
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", state
    finally:
        server.shutdown()


def test_setup_creates_service_keys_without_trailing_newline() -> None:
    """원인 제거: setup 이 만드는 API_KEYS·JWT 시크릿은 printf '%s' 로(끝 줄바꿈 없음)."""
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert "openssl rand -hex 24 | secret_create_once" not in text
    assert "printf '%s' \"$(openssl rand -hex 24)\" | secret_create_once aidul-api-keys" in text


def test_deploy_tidies_api_keys_newline_via_stdin_only(runner: Runner) -> None:
    """이미 만든 프로젝트: deploy 가 API_KEYS 시크릿 끝 줄바꿈을 지운 새 버전을 넣음(값은 표준 입력으로만, 화면·명령줄에 없음)."""
    runner.with_linux_gcloud()
    res = runner.run("deploy", PROJECT_ID="aidul-agent", DEPLOY_IMAGE=DEPLOY_IMG, FAKE_API_KEYS="svc-key-abcdef0123\n")
    state = Path(str(runner.log) + ".state")
    assert (state / "secret-aidul-api-keys").read_text(encoding="utf-8") == "svc-key-abcdef0123"
    assert "줄바꿈을 지운 새 버전" in res.stdout
    assert "svc-key-abcdef0123" not in res.stdout + res.stderr + "\n".join(runner.calls())
    line = runner.call("gcloud run deploy")
    assert "AIDUL_MCP_API_KEY=aidul-api-keys:latest" in _secret_part(line) and "API_KEYS=aidul-api-keys:latest" in line
    runner.log.unlink()   # 두 번째 deploy: 이미 깨끗하면 새 버전을 만들지 않음
    again = runner.run("deploy", PROJECT_ID="aidul-agent", DEPLOY_IMAGE=DEPLOY_IMG)
    assert "줄바꿈을 지운" not in again.stdout
    assert not [c for c in runner.calls() if "secrets versions add aidul-api-keys" in c]


def test_deploy_uses_the_shared_pool_until_egress_is_set_up(runner: Runner) -> None:
    line = _deploy_call(runner.with_linux_gcloud())
    assert "--vpc-connector aidul-connector --vpc-egress private-ranges-only" in line
    assert "@EGRESS_MODE=shared@EGRESS_IP=@" in _env_part(line) + "@"


def test_egress_creates_nat_static_ip_and_moves_service_and_job(runner: Runner, health_server) -> None:
    """egress: 서브넷(비공개 Google 액세스) → 그 서브넷 커넥터 → 서울 고정 IP → 라우터 → NAT → 서비스 all-traffic → /healthz
    (MySQL·Redis) 확인 → 수집 Job 도 같은 길. 숨은 서브넷(--range) 커넥터는 NAT 가 못 보므로 새 커넥터는 --subnet."""
    url, _ = health_server
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, FAKE_CRAWLER_JOB="1", timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
    calls = runner.calls()
    subnet = runner.call("gcloud compute networks subnets create aidul-egress-subnet")
    conn = runner.call("gcloud compute networks vpc-access connectors create aidul-egress")
    addr = runner.call("gcloud compute addresses create aidul-egress-ip")
    router = runner.call("gcloud compute routers create aidul-router")
    nat = runner.call("gcloud compute routers nats create aidul-nat")
    update = runner.call("gcloud run services update aidul-agent")
    job = runner.call("gcloud run jobs update aidul-crawler")
    assert all((subnet, conn, addr, router, nat, update, job))
    assert "--range 10.8.1.0/28" in subnet and "--enable-private-ip-google-access" in subnet
    assert "--subnet aidul-egress-subnet" in conn and "--range" not in conn and "--max-instances 3" in conn
    assert "--nat-custom-subnet-ip-ranges aidul-egress-subnet" in nat and "--nat-external-ip-pool aidul-egress-ip" in nat
    assert "--vpc-connector aidul-egress --vpc-egress all-traffic" in update and f"EGRESS_IP={EGRESS_IP}" in update
    assert "--image" not in update and "--set-env-vars" not in update        # 다른 설정은 그대로(덮어쓰지 않음)
    assert "--vpc-connector aidul-egress --vpc-egress all-traffic" in job
    order = [calls.index(c) for c in (subnet, conn, addr, router, nat, update, job)]
    assert order == sorted(order)
    assert EGRESS_IP in res.stdout and "egress-cleanup" in res.stdout and "store=mysql" in res.stdout
    runner.log.unlink()   # 다시 해도 같음(이미 있으면 만들지 않음)
    again = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, timeout=60)
    assert again.returncode == 0 and not [c for c in runner.calls() if " create " in c]


def test_egress_rolls_back_when_db_or_redis_is_unreachable(runner: Runner, health_server) -> None:
    """고정 IP 로 바꾼 뒤 /healthz 가 MySQL·Redis 를 못 쓰면(메모리 저장소) 공유 풀로 되돌리고 실패로 끝남."""
    url, state = health_server
    state["sequence"] = [(200, HEALTHY), (200, MEMORY_ONLY)]   # 바꾸기 전 확인은 정상 → 바꾼 뒤 메모리 저장소
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, FAKE_EGRESS="1", timeout=120)
    updates = [c for c in runner.calls() if c.startswith("gcloud run services update aidul-agent")]
    assert res.returncode == 1 and len(updates) == 2 and "되돌렸어요" in res.stderr
    assert "--vpc-connector aidul-connector --vpc-egress private-ranges-only" in updates[1]
    assert "EGRESS_MODE=shared" in updates[1]


def test_egress_waits_for_a_ready_connector(runner: Runner, health_server) -> None:
    url, _ = health_server
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_EGRESS="1", FAKE_EGRESS_STATE="CREATING",
                     FAKE_URL=url)
    assert res.returncode == 1 and "READY" in res.stderr and not runner.call("gcloud run services update")


def test_egress_needs_a_deployed_service(runner: Runner) -> None:
    res = runner.with_linux_gcloud().run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON)
    assert res.returncode == 2 and "deploy" in res.stderr and not runner.call("gcloud compute")


def test_deploy_keeps_static_egress_and_respects_a_shared_choice(runner: Runner) -> None:
    """한 번 egress 하면 다시 deploy 해도 고정 IP 유지. EGRESS=shared(또는 서비스 값 shared)면 공유 풀 + 예전 커넥터."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo", "EGRESS_MODE": "static"})
    line = _deploy_call(runner, FAKE_EGRESS="1")
    assert "--vpc-connector aidul-egress --vpc-egress all-traffic" in line
    assert f"@EGRESS_MODE=static@EGRESS_IP={EGRESS_IP}@" in _env_part(line)
    runner.log.unlink()
    shared = _deploy_call(runner, FAKE_EGRESS="1", EGRESS="shared")
    assert "--vpc-connector aidul-connector --vpc-egress private-ranges-only" in shared


def test_shared_pool_falls_back_to_the_egress_connector_after_cleanup(runner: Runner) -> None:
    """예전 커넥터를 지운 뒤 공유 풀로 되돌려도 Redis(내부 주소)는 고정 IP 용 커넥터로 닿음."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo", "EGRESS_MODE": "shared"})
    line = _deploy_call(runner, FAKE_EGRESS="1", FAKE_NO_OLD_CONNECTOR="1")
    assert "--vpc-connector aidul-egress --vpc-egress private-ranges-only" in line


def test_egress_cleanup_deletes_the_old_connector_only_when_unused(runner: Runner) -> None:
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})     # 서비스가 아직 예전 커넥터를 씀
    busy = runner.run("egress-cleanup", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_EGRESS="1")
    assert busy.returncode == 2 and "egress" in busy.stderr and not runner.call("gcloud compute networks vpc-access connectors delete")
    svc = json.loads(runner.service.read_text(encoding="utf-8"))
    runner.service.write_text(json.dumps({**svc, "connector": "projects/p/locations/r/connectors/aidul-egress"}), encoding="utf-8")
    job_busy = runner.run("egress-cleanup", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_EGRESS="1",
                          FAKE_CRAWLER_JOB="1", FAKE_JOB_CONNECTOR="aidul-connector")
    assert job_busy.returncode == 2 and "수집 Job" in job_busy.stderr
    done = runner.run("egress-cleanup", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_EGRESS="1",
                      FAKE_CRAWLER_JOB="1", FAKE_JOB_CONNECTOR="aidul-egress")
    delete = runner.call("gcloud compute networks vpc-access connectors delete aidul-connector")
    assert done.returncode == 0 and delete and "--quiet" in delete and "완료" in done.stdout
    again = runner.run("egress-cleanup", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_EGRESS="1")
    assert again.returncode == 0 and "이미 없어요" in again.stdout      # 여러 번 실행해도 안전


@pytest.fixture()
def moved(runner: Runner) -> Runner:
    """웹 서비스가 고정 IP 용 커넥터로 옮겨 간 상태(예전 커넥터는 아무도 안 씀)."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    svc = json.loads(runner.service.read_text(encoding="utf-8"))
    runner.service.write_text(json.dumps({**svc, "connector": "projects/p/locations/r/connectors/aidul-egress"}), encoding="utf-8")
    return runner


def _cleanup(runner: Runner, **env: str):
    return runner.run("egress-cleanup", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_EGRESS="1", CLEANUP_RETRY_S="0", **env)


@pytest.mark.parametrize("broken", [{"FAKE_LIST_FAIL": "1"}, {"FAKE_DESCRIBE_FAIL": "1"}])
def test_egress_cleanup_never_deletes_when_it_cannot_check(moved: Runner, broken: dict[str, str]) -> None:
    """2026-12-24: 조회가 실패하면 '안 쓴다'·'이미 없다'고 보지 않고 멈춤(예전에는 그대로 지우기로 넘어갈 수 있었음)."""
    res = _cleanup(moved, **broken)
    assert res.returncode == 1 and "지우지 않았어요" in res.stderr
    assert not moved.call("gcloud compute networks vpc-access connectors delete")


def test_egress_cleanup_retries_a_passing_error(moved: Runner) -> None:
    res = _cleanup(moved, FAKE_DELETE_ERRORS="ABORTED: operation in progress")
    assert res.returncode == 0 and "완료" in res.stdout
    assert sum("connectors delete" in c for c in moved.calls()) == 2


@pytest.mark.parametrize(("error", "hint"), [
    ("PERMISSION_DENIED: Permission vpcaccess.connectors.delete denied", "roles/vpcaccess.admin"),
    ("Operation failed: Forbidden", "gcp-sa-vpcaccess"),
    ("FAILED_PRECONDITION: connector is in use", "사용 중인 리소스"),
])
def test_egress_cleanup_explains_the_error_without_retrying(moved: Runner, error: str, hint: str) -> None:
    res = _cleanup(moved, FAKE_DELETE_ERRORS=f"{error}|{error}|{error}")
    assert res.returncode == 1 and hint in res.stderr and "웹 서비스·웹크롤러는 정상" in res.stderr
    assert error in res.stdout                                            # 원래 오류도 숨기지 않음
    assert sum("connectors delete" in c for c in moved.calls()) == 1


def test_egress_cleanup_says_so_while_the_connector_is_being_deleted(moved: Runner) -> None:
    res = _cleanup(moved, FAKE_OLD_STATE="DELETING")
    assert res.returncode == 0 and "지워지는 중" in res.stdout
    assert not moved.call("gcloud compute networks vpc-access connectors delete")


def test_crawler_job_follows_the_static_egress(runner: Runner) -> None:
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo", "EGRESS_MODE": "static"}, image="img:web")
    record = ROOT / "deploy" / "gcp" / ".last_crawler_image"
    try:
        res = runner.run("crawler", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", FAKE_EGRESS="1", timeout=90)
        assert res.returncode == 0, res.stdout + res.stderr
        job = runner.call("gcloud run jobs deploy aidul-crawler")
        assert "--vpc-connector aidul-egress --vpc-egress all-traffic" in job and EGRESS_IP in res.stdout
    finally:
        record.unlink(missing_ok=True)


def test_crawler_job_stays_on_the_shared_pool_without_egress(runner: Runner) -> None:
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"}, image="img:web")
    record = ROOT / "deploy" / "gcp" / ".last_crawler_image"
    try:
        assert runner.run("crawler", PROJECT_ID="aidul-agent", FAKE_BUILD_READY="1", timeout=90).returncode == 0
        assert "--vpc-connector" not in runner.call("gcloud run jobs deploy aidul-crawler")
    finally:
        record.unlink(missing_ok=True)


def test_doctor_reports_the_egress_path(runner: Runner) -> None:
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    common = {"PROJECT_ID": "aidul-agent", "FAKE_ENABLED": ALL_ON, "FAKE_SECRETS_EXIST": "1", "FAKE_BUILD_READY": "1"}
    shared = runner.run("doctor", keyboard_open=True, timeout=30, **common)
    assert "△ 나가는 IP: Google 공유 풀" in shared.stdout and " egress" in shared.stdout
    ready = runner.run("doctor", keyboard_open=True, timeout=30, FAKE_EGRESS="1", **common)   # 12:13 되돌린 뒤 상태
    assert f"△ 나가는 IP: 서울 고정 IP {EGRESS_IP} 는 준비됐지만 서비스는 공유 풀" in ready.stdout and " egress" in ready.stdout
    runner.with_service({"DEPLOY_PROFILE": "demo", "EGRESS_MODE": "static"})
    static = runner.run("doctor", keyboard_open=True, timeout=30, FAKE_EGRESS="1", **common)
    assert f"○ 나가는 IP: 서울 고정 IP {EGRESS_IP}" in static.stdout and "egress-cleanup" in static.stdout


def test_egress_commands_need_only_required_apis() -> None:
    """새 gcloud 명령(compute addresses·routers·subnets, vpc-access)이 REQUIRED_APIS 의 compute·vpcaccess 안에 있음."""
    block = DEPLOY_SH.read_text(encoding="utf-8").split("REQUIRED_APIS=(", 1)[1].split("\n)\n", 1)[0]
    assert "compute.googleapis.com" in block and "vpcaccess.googleapis.com" in block


# ── 2026-12-18 오후 — egress 가 늘 '되돌렸어요'(Cloud Run 예약 주소 /healthz) · 수집 Job 실패 원인 보기 ─────────────────
# 사용자 로그 12:13: 6/6 → '/healthz 확인 실패: HTTPError' → '⚠ … 공유 풀로 되돌립니다' → '× 되돌렸어요'.
# Cloud Run 은 'z 로 끝나는 주소' 일부를 예약해 /healthz 는 컨테이너에 닿지 않음(Google 프런트엔드의 404). 위 가짜 서비스도 그렇게 답함.

def test_egress_checks_with_health_not_the_reserved_healthz(runner: Runner, health_server) -> None:
    """확인 주소는 /health 만 — /healthz 를 부르면 진짜 Cloud Run 에서 늘 404 라 늘 되돌림."""
    url, state = health_server
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, FAKE_EGRESS="1", timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
    assert state["paths"] and set(state["paths"]) == {"/health"}
    assert "0/6 지금 서비스 확인" in res.stdout and "되돌" not in res.stdout + res.stderr
    text = DEPLOY_SH.read_text(encoding="utf-8")
    assert '/healthz"' not in text and "$url/healthz" not in text and "$URL/healthz" not in text


def test_egress_changes_nothing_when_the_running_image_has_no_health_path(runner: Runner, health_server) -> None:
    """바꾸기 '전에' 확인: 이 패치 전 이미지(/health 없음)면 네트워크·서비스를 하나도 바꾸지 않고 'build → deploy 먼저'."""
    url, state = health_server
    state["health_404"] = True
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, FAKE_EGRESS="1", timeout=60)
    assert res.returncode == 2 and "build" in res.stderr and "deploy" in res.stderr and "아무것도 바꾸지 않았어요" in res.stderr
    assert not runner.call("gcloud run services update") and not runner.call("gcloud run jobs update")
    assert not [c for c in runner.calls() if c.startswith("gcloud compute") and " create " in c]


def test_egress_does_not_touch_an_unhealthy_service(runner: Runner, health_server) -> None:
    """지금 서비스가 이미 DB·Redis 를 못 쓰면(메모리 저장소) 나가는 길을 바꾸지 않음 — 바꾼 뒤 실패와 구분."""
    url, state = health_server
    state["body"] = MEMORY_ONLY
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, FAKE_EGRESS="1", timeout=60)
    assert res.returncode == 1 and "정상이 아니라" in res.stderr and not runner.call("gcloud run services update")


def test_egress_retries_a_momentary_failure_after_switching(runner: Runner, health_server) -> None:
    """새 리비전이 막 켜진 순간의 일시 오류(503) 한 번으로는 되돌리지 않음(몇 번 다시 확인)."""
    url, state = health_server
    state["sequence"] = [(200, HEALTHY), (503, {"detail": "starting"}), (200, HEALTHY)]
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("egress", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, FAKE_EGRESS="1", timeout=120)
    updates = [c for c in runner.calls() if c.startswith("gcloud run services update aidul-agent")]
    assert res.returncode == 0, res.stdout + res.stderr
    assert len(updates) == 1 and "HTTP 503" in res.stdout and "store=mysql" in res.stdout


def test_status_and_deploy_check_the_health_path(runner: Runner, health_server) -> None:
    """status 의 확인 줄도 /health(예전 /healthz → 운영에서 늘 '응답 없음')."""
    url, state = health_server
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("status", PROJECT_ID="aidul-agent", FAKE_ENABLED=ALL_ON, FAKE_URL=url, timeout=60)
    assert res.returncode == 0 and '"store": "mysql"' in res.stdout and "/health" in state["paths"]
    assert "/healthz" not in state["paths"]


def test_verify_login_uses_the_health_path_and_falls_back(health_server) -> None:
    """로그인 확인 도구: /health 먼저, 없으면(예전 이미지) /healthz. 둘 다 404 여도 로그인 확인은 계속(예약 주소일 뿐)."""
    url, state = health_server
    sys.path.insert(0, str(ROOT / "deploy" / "gcp"))
    try:
        import verify_login

        assert verify_login.wait_health(url, 10) == ("/health", 200)
        state["health_404"] = True
        assert verify_login.wait_health(url, 10) == ("/healthz", 404)
        assert state["paths"][-2:] == ["/health", "/healthz"]
    finally:
        sys.path.remove(str(ROOT / "deploy" / "gcp"))


def test_crawler_job_logs_shows_the_latest_run_log_masked(runner: Runner) -> None:
    """crawler_job.sh logs: 버킷의 최근 실행 기록 폴더 run.log 끝부분(키 가림) + 원인 안내 — 콘솔 로그엔 자식 출력이 없음."""
    dirs = ("gs://aidul-agent-aidul-reports/crawler_runs/20261218T031000_4_verify/,"
            "gs://aidul-agent-aidul-reports/crawler_runs/20261218T031226_5_discover/")
    log = ("Traceback (most recent call last):\n  File \"/app/app/core/errors.py\", line 12, in <module>\n"
           "    from fastapi import FastAPI\nModuleNotFoundError: No module named 'fastapi'\n"
           "GET https://example.invalid/?key=sk-abcdefghijklmnop0123")
    res = runner.with_linux_gcloud().run("logs", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent",
                                         FAKE_RUN_DIRS=dirs, FAKE_RUN_LOG=log, timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "20261218T031226_5_discover" in res.stdout and "ModuleNotFoundError" in res.stdout
    assert "[module_missing]" in res.stdout and "deploy.sh crawler" in res.stdout
    assert "sk-abcdefghijklmnop0123" not in res.stdout
    cat = runner.call("gcloud storage cat gs://aidul-agent-aidul-reports/crawler_runs/20261218T031226_5_discover/run.log")
    assert cat and not runner.call("gcloud storage cat gs://aidul-agent-aidul-reports/crawler_runs/20261218T031000_4_verify")
    empty = runner.run("logs", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent", timeout=60)
    assert empty.returncode == 0 and "실행 기록 폴더가 아직 없어요" in empty.stdout


def test_crawler_job_status_shows_why_a_run_failed(runner: Runner) -> None:
    """실패한 칸은 계획 이유('대기열이 비어 새 작품을 찾아요') 대신 결과(예외 — 고치는 방법)를 보여 줌(사용자 화면 12:12)."""
    tick = {"auto_run": {"at": "2026-12-18T03:12:45+00:00", "task": "discover", "status": "failed", "exit_code": 1,
                         "reason": "수집 대기열이 비어 새 작품을 찾아요(최근 7일 새 글 7편/기준 500편)",
                         "message": "수집기 종료 코드 1: ModuleNotFoundError: No module named 'fastapi' — 수집 이미지에 …"}}
    res = runner.with_linux_gcloud().run("status", script=CRAWLER_JOB_SH, PROJECT_ID="aidul-agent",
                                         FAKE_STATUS_JSON=json.dumps(tick, ensure_ascii=False), timeout=60)
    assert res.returncode == 0 and "이유 수집기 종료 코드 1: ModuleNotFoundError" in res.stdout


def test_crawler_job_deploy_lists_key_names_only(runner: Runner) -> None:
    """Job 배포 줄의 외부 키 표시는 이름만(예전: ',OPENAI_API_KEY=aidul-openai-api-key:latest,…' — 앞 쉼표·시크릿 이름)."""
    text = CRAWLER_JOB_SH.read_text(encoding="utf-8")
    assert "외부 키 연결: ${key_names:-없음}" in text and "s/=[^,]*//g" in text
