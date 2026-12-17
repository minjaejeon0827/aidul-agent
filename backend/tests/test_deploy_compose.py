"""2026-12-15 Docker Compose(운영 모드) 기동 실패 재발 방지 — .env 읽기·사전 점검·Compose·Dockerfile·Cloud Build 업로드.

재현한 실패: ``MYSQL_UNIX_SOCKET=   # Cloud SQL…`` 줄의 주석 글자가 값이 되어 API 가 없는 소켓 파일로 접속
(``Can't connect to MySQL server on 'localhost' ([Errno 2] …)``) → 소켓을 고치면 다음은 MYSQL_PASSWORD 불일치(1045).
"""

from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

import pytest
from app.services.demo_accounts import password_weaknesses as app_password_weaknesses
from dotenv import dotenv_values

from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"

# 2026-12-15 사용자가 복사한 .env.example 의 문제 줄(요약) — 값이 빈 줄 뒤 같은 줄 주석
OLD_STYLE = """ENV=development
API_KEYS=change-me-service-key            # 서비스 간 호출
JWT_SECRET=change-me-32bytes-or-longer-random-string
DEMO_USERNAME=demo
DEMO_PASSWORD=0000                        # demo 계정 비밀번호
DEMO_ACCOUNTS=demo1:0000,demo2:0000,demo3:0000
DEMO_ALLOW_WEAK_PASSWORD=true
OPS_USERNAMES=                  # 운영에서 「연동 상태」 탭을 볼 계정
MYSQL_USER=aidul
MYSQL_PASSWORD=change-me
MYSQL_DATABASE=aidul
MYSQL_UNIX_SOCKET=              # Cloud SQL: /cloudsql/PROJECT:asia-northeast3:INSTANCE
TOPIC_CLASSIFIER_PATH=          # 예: models/topic_clf/ptq_dynamic.pt
AIDUL_MCP_API_KEY=change-me-service-key
AIDUL_MCP_ACCESS_TOKENS=       # streamable-http 로 외부 공개 시 Bearer 토큰
"""


def _load(name: str, path: Path):
    """deploy/ 아래 스크립트를 모듈로 불러옵니다(sys.modules 등록 — dataclass 가 모듈을 찾음)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


envfile = _load("envfile", DEPLOY / "envfile.py")
env_check = _load("env_check", DEPLOY / "local" / "env_check.py")


def _compose(api_env: dict, mysql_pw: str = "0000", host_ip: str = "127.0.0.1", mcp_env: dict | None = None) -> dict:
    """docker compose config --format json 과 같은 모양."""
    services = {
        "mysql": {"environment": {"MYSQL_USER": "aidul", "MYSQL_PASSWORD": mysql_pw, "MYSQL_DATABASE": "aidul"}},
        "api": {"environment": api_env, "ports": [{"host_ip": host_ip, "target": 8080, "published": "8080"}]},
        "worker": {"environment": dict(api_env)},
    }
    if mcp_env is not None:
        services["mcp"] = {"environment": mcp_env}
    return {"services": services}


# ── .env 읽기 규칙 ───────────────────────────────────────────────
def test_envfile_reads_like_python_dotenv() -> None:
    """앱(python-dotenv)과 같은 값 — 특히 'KEY=   # 설명' 은 '# 설명' 이 값(이번 사고의 원인)."""
    text = "A=\nB=   # c\nC=v # c\nD=v#c\nE='x y' # c\nF=\"p q\"\nexport G=1\nH = 2\n  I=3   \n"
    ours = envfile.read_env_values(text)
    theirs = dotenv_values(stream=io.StringIO(text), interpolate=False)
    assert ours == {k: v or "" for k, v in theirs.items()}
    assert ours["B"] == "# c"


def test_env_example_has_no_comment_values() -> None:
    """.env.example 을 그대로 복사해도 주석이 값이 되는 줄이 없음 + 빈 TOPIC_CLASSIFIER_PATH 없음."""
    parsed = envfile.parse_env_text((ROOT / "backend" / ".env.example").read_text(encoding="utf-8"))
    assert [line.key for line in parsed.lines if line.comment_as_value] == []
    values = parsed.as_dict()
    assert values["MYSQL_UNIX_SOCKET"] == "" and values["OPS_USERNAMES"] == ""
    assert "TOPIC_CLASSIFIER_PATH" not in values  # 주석 처리(빈 값은 Path('.') 로 읽혀 오류 로그)
    assert values["DEMO_PASSWORD"] == "0000" and values["DEMO_ACCOUNTS"] == "demo1:0000,demo2:0000,demo3:0000"


def test_fix_comment_lines_keeps_other_values() -> None:
    """주석만 윗줄로 옮기고 다른 키 값은 한 글자도 바꾸지 않음."""
    fixed, keys = envfile.fix_comment_lines(OLD_STYLE)
    assert keys == ["OPS_USERNAMES", "MYSQL_UNIX_SOCKET", "TOPIC_CLASSIFIER_PATH", "AIDUL_MCP_ACCESS_TOKENS"]
    before, after = envfile.read_env_values(OLD_STYLE), envfile.read_env_values(fixed)
    assert {k for k in before if before[k] != after[k]} == set(keys)
    assert all(after[k] == "" for k in keys)
    assert "# Cloud SQL: /cloudsql/PROJECT:asia-northeast3:INSTANCE\nMYSQL_UNIX_SOCKET=\n" in fixed


def test_verify_login_reads_env_like_app(tmp_path: Path) -> None:
    """로그인 확인 스크립트도 앱과 같은 값을 봄(예전엔 'KEY=   # x' 를 빈 값으로 읽어 앱과 달랐음)."""
    verify = _load("verify_login", DEPLOY / "gcp" / "verify_login.py")
    path = tmp_path / ".env"
    path.write_text("DEMO_PASSWORD=   # 설명\nDEMO_ACCOUNTS=demo1:0000 # 팀원\n", encoding="utf-8")
    assert verify.read_env_file(path) == {"DEMO_PASSWORD": "# 설명", "DEMO_ACCOUNTS": "demo1:0000"}


def test_password_rules_match_app() -> None:
    """사전 점검의 약한 비밀번호 규칙 = 앱의 규칙."""
    for pw in ("0000", "aaaaaaaaaa", "abc12345", "abc1234567", "Abc!2345", "x", "p@ss w0rd!"):
        assert env_check.password_weaknesses(pw) == app_password_weaknesses(pw), pw


# ── 사전 점검 ───────────────────────────────────────────────────
def _env(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text, encoding="utf-8")
    return path


def _codes(findings, level: str = "error") -> set[str]:
    return {f.code for f in findings if f.level == level}


def test_env_check_reproduces_compose_failure(tmp_path: Path) -> None:
    """예전 Compose(소켓 덮어쓰기 없음·.env 비밀번호)라면 C01(Errno 2)·C02(1045)·E01·S01·S02 를 모두 찾음."""
    path = _env(tmp_path, OLD_STYLE)
    api_env = envfile.read_env_values(OLD_STYLE) | {"ENV": "production", "MYSQL_HOST": "mysql"}
    findings = env_check.EnvChecker(path, OLD_STYLE, _compose(api_env, host_ip="")).run()
    assert {"E01", "S01", "S02", "C01", "C02"} <= _codes(findings)
    assert "C03" in _codes(findings, "warn")  # 0.0.0.0 공개 + 0000
    text = env_check.render(findings, "t")
    assert "change-me-32bytes" not in text and "0000" not in text.replace("(예: 0000)", "").replace("0000 으로", "")


def test_env_check_fix_then_clean(tmp_path: Path, capsys) -> None:
    """--fix-only: 백업 → 주석 정리·비밀값 생성 → 새 Compose(소켓 빈 값·셸 비밀번호)로 오류 0, 비밀값은 출력 안 함."""
    path = _env(tmp_path, OLD_STYLE)
    assert env_check.main(["--env-file", str(path), "--fix-only"]) == 0
    out = capsys.readouterr().out
    values = envfile.read_env_values(path.read_text(encoding="utf-8"))
    assert len(values["JWT_SECRET"]) >= 64 and values["JWT_SECRET"] not in out
    assert values["API_KEYS"] != "change-me-service-key" and values["API_KEYS"] not in out
    assert values["AIDUL_MCP_API_KEY"] == values["API_KEYS"]
    assert values["MYSQL_UNIX_SOCKET"] == "" and "TOPIC_CLASSIFIER_PATH" not in values
    assert len(list(tmp_path.glob(".env.bak-*"))) == 1
    api_env = values | {"ENV": "production", "MYSQL_UNIX_SOCKET": "", "MYSQL_PASSWORD": "0000"}
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps(_compose(api_env)), encoding="utf-8")
    assert env_check.main(["--env-file", str(path), "--compose-json", str(cfg)]) == 0
    assert "로그인 가능 4개" in capsys.readouterr().out


def test_env_check_weak_password_refused_in_production(tmp_path: Path, monkeypatch) -> None:
    """운영 모드에서 약한 비밀번호 허용을 빼면 '로그인 401' 을 미리 알려 줌(지난번 운영 로그인 불가와 같은 원인)."""
    monkeypatch.delenv("ENV", raising=False)  # Compose 의 ${ENV:-production} 처럼 셸 ENV 가 없으면 운영 모드
    text = OLD_STYLE.replace("DEMO_ALLOW_WEAK_PASSWORD=true", "DEMO_ALLOW_WEAK_PASSWORD=")
    checker = env_check.EnvChecker(_env(tmp_path, text), text, target="compose")
    assert "D02" in _codes(checker.run())


def test_env_check_expiry_bad_format(tmp_path: Path) -> None:
    """사용 기한 형식이 틀리면 앱이 데모 로그인을 모두 거부(403) — 미리 오류."""
    text = OLD_STYLE + "DEMO_ACCOUNTS_EXPIRE_AT=2027/01/31\n"
    assert "D03" in _codes(env_check.EnvChecker(_env(tmp_path, text), text, target="local").run())


def test_env_check_mcp_tokens(tmp_path: Path) -> None:
    """--mcp: 토큰이 주석 글자·빈 값이면 오류, fix --mcp 뒤에는 통과."""
    path = _env(tmp_path, OLD_STYLE)
    assert {"M01"} <= _codes(env_check.EnvChecker(path, OLD_STYLE, mcp=True, target="local").run())
    env_check.apply_fixes(path, mcp=True)
    fixed = path.read_text(encoding="utf-8")
    findings = env_check.EnvChecker(path, fixed, mcp=True, target="local").run()
    assert not {"M01", "M02"} & _codes(findings)


def test_ops_users_weak_vs_strong(tmp_path: Path, monkeypatch) -> None:
    """D04: 0000 계정에 운영 탭 권한이면 경고, 강한 비밀번호 계정이면 정상. D05: 목록에 없는 운영 아이디."""
    monkeypatch.delenv("ENV", raising=False)
    weak_text = OLD_STYLE + "OPS_USERNAMES=demo,ghost\n"
    findings = env_check.EnvChecker(_env(tmp_path, weak_text), weak_text, target="compose").run()
    assert "D04" in _codes(findings, "warn") and "D05" in _codes(findings, "warn")
    strong_text = OLD_STYLE + "DEMO_ACCOUNTS=demo1:0000,ops:Ops-Str0ng-Pass_2026\nOPS_USERNAMES=ops\n"
    findings = env_check.EnvChecker(_env(tmp_path, strong_text), strong_text, target="compose").run()
    assert "D04" in _codes(findings, "ok") and not {"D04", "D05"} & _codes(findings, "warn")


def test_ops_account_creates_strong_dedicated_login(tmp_path: Path, capsys) -> None:
    """compose.sh ops-account: 무작위 강한 비밀번호 계정 추가, 약한 계정은 운영 탭에서 빼고, 비밀번호는 출력하지 않음."""
    verify = _load("verify_login", DEPLOY / "gcp" / "verify_login.py")
    path = _env(tmp_path, OLD_STYLE + "OPS_USERNAMES=demo,demo1\n")
    assert env_check.main(["--env-file", str(path), "--ops-account", "ops"]) == 0
    out = capsys.readouterr().out
    values = envfile.read_env_values(path.read_text(encoding="utf-8"))
    accounts = {a.username: a.password for a in verify.parse_accounts("demo", values["DEMO_PASSWORD"], values["DEMO_ACCOUNTS"])}
    assert values["OPS_USERNAMES"] == "ops" and set(accounts) == {"demo", "demo1", "demo2", "demo3", "ops"}
    assert env_check.password_weaknesses(accounts["ops"]) == [] and accounts["ops"] not in out
    assert app_password_weaknesses(accounts["ops"]) == []
    assert len(list(tmp_path.glob(".env.bak-*"))) == 1
    assert env_check.main(["--env-file", str(path), "--ops-account", "bad id"]) == 2


def test_set_value_keeps_meaning_with_special_characters() -> None:
    """계정 목록(':'·',')과 공백·#·$ 가 든 값도 앱·Compose 가 같은 값으로 읽게 씀(필요하면 작은따옴표)."""
    for value in ("demo1:0000,ops:Ab-x_9", "p w#$x", "a#b", ""):
        assert envfile.read_env_values(envfile.set_value("K=old\n", "K", value))["K"] == value
    with pytest.raises(ValueError):
        envfile.set_value("", "K", "it's")


# ── 앱: 운영 JWT 서명 키 ─────────────────────────────────────────
@pytest.mark.parametrize("secret", ["change-me-32bytes-or-longer-random-string", "short-secret"])
def test_production_rejects_example_or_short_jwt(secret: str) -> None:
    """저장소에 공개된 예시 값·짧은 키로 운영 모드를 켜지 않음(토큰 위조 방지)."""
    with pytest.raises(ValueError, match="JWT_SECRET"):
        make_settings(env="production", api_keys="prod-key-0123456789", mysql_password="x", jwt_secret=secret,
                      cors_origins="https://aidul.example")


def test_production_accepts_random_jwt() -> None:
    """무작위 64자 키는 통과."""
    settings = make_settings(env="production", api_keys="prod-key-0123456789", mysql_password="x",
                             jwt_secret="Zk3" * 22, cors_origins="https://aidul.example")
    assert settings.is_production


# ── Compose·Dockerfile·Cloud Build 업로드 ─────────────────────────
def test_compose_wiring() -> None:
    """api·worker: 소켓 빈 값, MySQL 계정은 mysql 서비스와 같은 셸 변수, 포트는 기본 127.0.0.1, 워커 헬스체크 끔."""
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = doc["services"]
    for name in ("api", "worker"):
        env = services[name]["environment"]
        assert env["MYSQL_UNIX_SOCKET"] == "" and env["MYSQL_HOST"] == "mysql"
        for key in ("MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE"):
            assert env[key].split(":")[0] == services["mysql"]["environment"][key].split(":")[0], key
    assert services["api"]["ports"][0].startswith("${AIDUL_BIND_ADDR:-127.0.0.1}:")
    assert services["api"]["environment"]["FORWARDED_ALLOW_IPS"] == "127.0.0.1"
    assert services["api"]["environment"]["TRUSTED_PROXY_HOPS"] == "0"
    assert services["worker"]["healthcheck"] == {"disable": True}
    assert services["mcp"]["depends_on"]["api"]["condition"] == "service_healthy"


def test_dockerfile_forwarded_allow_ips_default() -> None:
    """Cloud Run(변수 없음)은 예전과 같은 '*', Compose 는 127.0.0.1 로 바뀜(2026-12-17: 시작 프로그램 serve.py 가 인자를 만듦)."""
    line = next(x for x in (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines() if x.startswith("CMD"))
    assert json.loads(line[3:]) == ["python", "scripts/serve.py"]
    spec = importlib.util.spec_from_file_location("serve_for_compose_test", ROOT / "backend" / "scripts" / "serve.py")
    serve = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = serve
    spec.loader.exec_module(serve)
    for value, expected in ((None, "--forwarded-allow-ips=*"), ("127.0.0.1", "--forwarded-allow-ips=127.0.0.1")):
        env = {"PORT": "8080"} | ({"FORWARDED_ALLOW_IPS": value} if value else {})
        assert expected in serve.uvicorn_argv(env)


def _ignore_patterns() -> list[tuple[bool, str]]:
    """.gcloudignore(+ #!include:.gitignore) 패턴 — (제외 해제 여부, 패턴)."""
    out: list[tuple[bool, str]] = []
    for name in (".gcloudignore", ".gitignore"):
        for raw in (ROOT / name).read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            if raw and not raw.startswith("#"):
                out.append((raw.startswith("!"), raw.lstrip("!")))
    return out


def _ignored(path: str) -> bool:
    """간단한 gitignore 판정(마지막 일치가 이김, 디렉터리 패턴은 하위 전체)."""
    result = False
    parts = path.split("/")
    candidates = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    for negate, pattern in _ignore_patterns():
        pat = pattern.rstrip("/").lstrip("/")
        hit = any(fnmatch(c, pat) or fnmatch(c, pat.replace("**/", "")) or fnmatch(c.split("/")[-1], pat)
                  for c in candidates)
        if hit:
            result = not negate
    return result


def test_gcloudignore_keeps_every_build_input_and_drops_secrets() -> None:
    """두 Dockerfile(웹·웹크롤러)이 COPY 하는 경로는 하나도 빠지지 않고, 비밀값·Redis 덤프·아이 그림은 빠짐."""
    sources: list[str] = []
    for dockerfile in (ROOT / "Dockerfile", ROOT / "deploy" / "gcp" / "Dockerfile.crawler"):
        for line in dockerfile.read_text(encoding="utf-8").splitlines():
            if line.startswith("COPY") and "--from=" not in line:
                sources += line.split()[1:-1]
    assert sources and all(not _ignored(src) for src in sources), [s for s in sources if _ignored(s)]
    for secret in ("backend/.env", "backend/.env.bak-20261215-1200", "dump.rdb", "backend/evaluation/private/D01.jpg",
                   "demo/2026_12_09_demo.mp4", "deploy/gcp/.last_image"):
        assert _ignored(secret), secret
    assert not _ignored("backend/.env.example")


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash 없음")
def test_scripts_syntax_and_lint() -> None:
    """compose.sh·deploy.sh: bash 문법(+ shellcheck 가 있으면 정적 분석), 윈도 줄바꿈 없음."""
    for script in (DEPLOY / "local" / "compose.sh", DEPLOY / "gcp" / "deploy.sh"):
        assert b"\r" not in script.read_bytes()
        subprocess.run(["bash", "-n", str(script)], check=True)
        if shutil.which("shellcheck"):
            subprocess.run(["shellcheck", str(script)], check=True)
    usage = subprocess.run(["bash", str(DEPLOY / "local" / "compose.sh"), "nope"], capture_output=True, text=True, check=False)
    assert usage.returncode == 2 and "모르는 명령: nope" in usage.stderr
    help_text = subprocess.run(["bash", str(DEPLOY / "local" / "compose.sh"), "help"], capture_output=True, text=True,
                               check=True).stdout
    # 2026-12-15 오후: 'status | logs | verify | down' 표기를 그대로 실행하면 셸 파이프가 됨 → 한 줄에 명령 하나
    for name in ("check", "fix", "up", "verify", "status", "logs", "down", "reset-db", "ops-account"):
        assert re.search(rf"^  {re.escape(name)}\s", help_text, re.MULTILINE), name
    assert not re.search(r"\w \| \w", help_text)


def test_compose_sh_runs_several_commands_in_order(tmp_path: Path) -> None:
    """'compose.sh help help' 처럼 띄어 쓴 명령은 차례로 실행(파이프 대신 쓰는 방법)."""
    out = subprocess.run(["bash", str(DEPLOY / "local" / "compose.sh"), "help", "help"], capture_output=True, text=True,
                         check=True).stdout
    assert out.count("사용법:") == 2


def test_docs_have_no_pipe_between_subcommands() -> None:
    """실행 예시 블록에 'compose.sh a | b' 처럼 명령을 '|' 로 잇지 않음(실제 사용자 오류 재발 방지)."""
    bad = re.compile(r"compose\.sh\s+[a-z-]+\s+\|\s+[a-z-]+")
    for doc in [ROOT / "README.md", DEPLOY / "local" / "compose.sh", *sorted((ROOT / "docs").rglob("*.md"))]:
        text = doc.read_text(encoding="utf-8")
        explain = ("'|'", "파이프", "다른 프로그램")  # 잘못된 예를 '설명'하는 줄은 제외
        hits = [line for line in text.splitlines() if bad.search(line) and not any(word in line for word in explain)]
        assert not hits, (doc.name, hits)
