"""GCP Cloud Run 배포 스크립트(deploy/gcp/deploy.sh) 시험 — 2026-12-15 저녁.

재현한 실패: 윈도 'Google Cloud SDK Shell'(cmd)에서 bash 명령을 실행
    export … → "'export'은(는) 내부 또는 외부 명령 … 아닙니다", ./deploy/gcp/deploy.sh → "'.'은(는) …",
    export PROJECT_ID=<PROJECT_ID> → "지정된 파일을 찾을 수 없습니다"(< > 는 파일 입출력 기호),
    set PROJECT_ID=aidul-agent CORS_ORIGINS=… → PROJECT_ID 하나에 뒤 글자가 모두 들어감.
그다음 막힐 곳: WSL 에서 윈도용 gcloud(/mnt/c/…)가 잡혀 매우 느리거나 멈춤.

실제 gcloud·GCP 없이, 호출을 기록하는 가짜 gcloud 로 스크립트가 무엇을 부르는지(또는 부르지 않는지)를 확인합니다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from pathlib import Path

import pytest

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SH = ROOT / "deploy" / "gcp" / "deploy.sh"

# 가짜 gcloud — 호출을 FAKE_LOG 에 한 줄씩 기록하고, 서비스 상태는 FAKE_SERVICE(json) 파일로 흉내
FAKE_GCLOUD = r"""#!/usr/bin/env bash
echo "gcloud $*" >> "$FAKE_LOG"
case "$1 $2" in
  "--version ") echo "Google Cloud SDK 549.0.0" ;;
  "auth list") echo "${FAKE_ACCOUNT:-intern@example.com}" ;;
  "config get-value") echo "${FAKE_CONFIG_PROJECT:-}" ;;
  "projects describe") [[ ",${FAKE_PROJECTS:-aidul-agent}," == *",$3,"* ]] && echo 123456789012 || exit 1 ;;
  "projects list") tr ',' '\n' <<<"${FAKE_PROJECT_LIST:-}" | tr ':' '\t' ;;
  "billing projects") echo True ;;
  "secrets describe") exit 1 ;;
  "secrets create") cat >/dev/null ;;
  "secrets versions") [[ "$3" == list ]] && echo 1; [[ "$3" == add ]] && cat >/dev/null; true ;;
  "run services")
    if [[ "$3" == describe ]]; then
      [[ -f "${FAKE_SERVICE:-/nonexistent}" ]] || exit 1
      python3 - "$*" <<'PY'
import json, os, sys
svc = json.load(open(os.environ["FAKE_SERVICE"])); args = sys.argv[1]
img = svc.get("image", "")
if "--format=json" in args:
    print(json.dumps({"spec": {"template": {"spec": {"containers": [
        {"image": img, "env": [{"name": k, "value": v} for k, v in svc.get("env", {}).items()]}]}}}}))
elif "latestReadyRevisionName" in args:
    print(f"http://127.0.0.1:9\tsvc-00001\t{img}")
elif "status.url" in args:
    print("http://127.0.0.1:9")
elif "image" in args:
    print(img)
PY
    fi ;;
  "redis instances") echo 10.0.0.3 ;;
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

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        """deploy.sh 실행(표준 입력 없음 — 대화형 질문을 하지 않게)."""
        base = {
            "PATH": f"{self.install_dir}:{self.fake_bin}:{self.tools}",
            "HOME": str(self.tmp), "LANG": "C.UTF-8",
            "FAKE_LOG": str(self.log), "FAKE_SERVICE": str(self.service),
            "FAKE_INSTALL_DIR": str(self.install_dir), "FAKE_GCLOUD_SRC": str(self.gcloud_src),
        }
        base.update(env)
        try:
            return subprocess.run(["bash", str(DEPLOY_SH), *args], env=base, capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=60, check=False)
        finally:
            logger.debug("deploy.sh %s 실행 끝", args)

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
    assert "--min-instances 0 --max-instances 3 --cpu 1 --memory 2Gi" in line
    assert "--no-cpu-throttling" in line and "DEPLOY_PROFILE=demo" in line


def test_existing_service_without_profile_keeps_prod_size(runner: Runner) -> None:
    """예전에 배포한 서비스(프로필 기록 없음)는 몰래 줄이지 않음 = prod."""
    line = _deploy_call(runner.with_linux_gcloud().with_service({"ENV": "production"}))
    assert "--min-instances 1 --max-instances 10 --cpu 2 --memory 2Gi" in line and "DEPLOY_PROFILE=prod" in line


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
    assert "ALLOWED_HOSTS=*.run.app,old.example.kr,test-aidul-agent.co.kr@" in line
    assert "CORS_ORIGINS=https://test-aidul-agent.co.kr@" in line


def test_scale_changes_size_only(runner: Runner) -> None:
    """scale: PROFILE 필수, 크기·프로필만 바꾸는 update(이미지 재배포 없음)."""
    runner.with_linux_gcloud().with_service({"DEPLOY_PROFILE": "demo"})
    res = runner.run("scale", PROJECT_ID="aidul-agent")
    assert res.returncode == 2 and "PROFILE" in res.stderr
    res = runner.run("scale", PROJECT_ID="aidul-agent", PROFILE="prod")
    assert res.returncode == 0, res.stderr
    upd = runner.call("gcloud run services update")
    assert "--min-instances 1 --max-instances 10 --cpu 2" in upd and "DEPLOY_PROFILE=prod" in upd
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
