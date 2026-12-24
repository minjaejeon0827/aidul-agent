"""「연동 상태」 점검: 권한, 구성 요소 판정(MySQL·Redis·Celery·MCP·크롤러), Open API 실제 호출, 비밀값 미노출."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.core.security import Principal, can_check_integrations
from app.openapi_clients.registry import OpenApiRegistry
from app.services import integration_check as ic
from app.services.infra_probe import CeleryProbe, PingResult
from app.services.integration_check import AUTH_PARTIAL_FIX, IntegrationChecker
from app.tasks.jobs import AdaptiveJobRunner
from tests.conftest import make_settings

DATA_KEY = "secret-data-go-kr-key-123"
EZ_KEY = "secret-easylaw-key-456"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """로컬 .env·실행 기록이 섞이지 않게."""
    monkeypatch.delenv("OPENAPI_OPERATIONS", raising=False)
    monkeypatch.setenv("CRAWLER_STATUS_PATH", str(tmp_path / "crawler_status.json"))


def _clean(**overrides):
    """CELERY·REDIS·Open API 값이 로컬 .env 에서 섞여 들어오지 않게 비워 둔 테스트 설정."""
    base = {"celery_broker_url": None, "celery_result_backend": None, "job_runner": "auto",
            "data_go_kr_service_key": "", "kosis_api_key": "", "careernet_api_key": "", "easylaw_api_key": "",
            "openapi_timeout_s": 2.0, "mcp_check": False}
    base.update(overrides)
    return make_settings(**base)


def _fake_container(settings, *, store_backend="memory", session_backend="memory", jobs=None,
                    session_ping=True, registry=None, candidate_stats=None):
    """IntegrationChecker 가 읽는 속성만 가진 가짜 컨테이너."""

    async def _ping() -> bool:
        return session_ping

    async def _arun(method: str, *args):
        assert method == "candidate_stats"
        return candidate_stats

    return SimpleNamespace(
        settings=settings,
        quotes=SimpleNamespace(retriever=SimpleNamespace(store=SimpleNamespace(ids=["Q001", "Q002"])),
                               llm=SimpleNamespace(name="offline-rules")),
        store=SimpleNamespace(backend=store_backend, pool=SimpleNamespace(ping=lambda: True), arun=_arun),
        sessions=SimpleNamespace(backend=session_backend, ping=_ping),
        jobs=jobs or SimpleNamespace(name="background"),
        openapi=registry or OpenApiRegistry(settings),
    )


def _async(value):
    async def _f(*_args, **_kwargs):
        return value
    return _f


# ── 권한 ─────────────────────────────────────────────────────────
def test_status_requires_credentials(client):
    assert client.get("/api/v1/integrations/status?probe_openapi=false").status_code == 401


def test_production_allows_only_service_key_and_ops_usernames():
    prod = make_settings(env="production", mysql_password="pw", ops_usernames="ops-kim, ops-lee")
    assert can_check_integrations(Principal("service-client", "service"), prod)
    assert can_check_integrations(Principal("ops-lee", "user"), prod)
    assert not can_check_integrations(Principal("demo", "user"), prod)
    assert can_check_integrations(Principal("demo", "user"), make_settings())  # 개발·테스트는 로그인만 하면 허용


def test_me_tells_the_frontend_whether_to_show_the_tab(client):
    token = client.post("/api/v1/auth/token", data={"username": "demo", "password": "demo-pass-1234"}).json()["access_token"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["can_check_integrations"] is True


# ── 엔드포인트 ───────────────────────────────────────────────────
def test_status_reports_every_component_without_calling_open_api(client, api_headers):
    res = client.get("/api/v1/integrations/status?probe_openapi=false", headers=api_headers)
    assert res.status_code == 200
    body = res.json()
    assert [c["id"] for c in body["components"]] == ["fastapi", "database", "redis", "celery", "mcp", "crawler"]
    fastapi = body["components"][0]
    assert fastapi["status"] == "ok" and fastapi["facts"]["quotes_servable"] >= 60
    assert [k["env"] for k in body["openapi"]] == ["DATA_GO_KR_SERVICE_KEY", "KOSIS_API_KEY", "CAREERNET_API_KEY",
                                                  "EASYLAW_API_KEY", "NL_CERT_KEY", "ASSEMBLY_API_KEY"]
    assert body["openapi_probed"] is False
    assert sum(body["counts"].values()) == 12  # 구성 요소 6 + 인증키 6(국립중앙도서관·열린국회정보 추가)
    mcp = body["components"][4]
    assert any(c["label"].startswith("HTTP 모드") for c in mcp["checks"])
    assert "no-store" in res.headers.get("cache-control", "")


def test_status_rate_limit(client, api_headers):
    codes = [client.get("/api/v1/integrations/status?probe_openapi=false", headers=api_headers).status_code
             for _ in range(8)]
    assert codes[:6] == [200] * 6 and 429 in codes


# ── MySQL·Redis ──────────────────────────────────────────────────
def test_memory_store_with_mysql_wanted_is_an_error_with_a_fix():
    checker = IntegrationChecker(_fake_container(_clean(use_mysql=True)))
    verdict = asyncio.run(checker.check_database())
    assert verdict.status == "error" and "MYSQL_HOST" in (verdict.hint or "")


def test_redis_started_after_fastapi_is_a_warning(monkeypatch):
    checker = IntegrationChecker(_fake_container(_clean(redis_url="redis://127.0.0.1:6399/0", env="development")))
    monkeypatch.setattr(checker, "ping_redis", _async(PingResult(True, latency_ms=1.0, target="127.0.0.1:6399/0")))
    verdict = asyncio.run(checker.check_redis())
    assert verdict.status == "warn" and "다시 시작" in (verdict.hint or "")


@pytest.mark.parametrize(
    ("kind", "phrase"),
    [("refused", "docker start aidul-redis"), ("dns", "127.0.0.1"), ("auth", "비밀번호"), ("timeout", "Docker Desktop")],
)
def test_redis_failures_say_why_and_how_to_fix(monkeypatch, kind, phrase):
    checker = IntegrationChecker(_fake_container(_clean(redis_url="redis://redis:6379/0", env="development")))
    monkeypatch.setattr(checker, "ping_redis", _async(PingResult(False, kind, "원인", target="redis:6379/0")))
    verdict = asyncio.run(checker.check_redis())
    assert verdict.status == "error" and phrase in (verdict.hint or "")
    assert "redis:6379/0" in verdict.summary


def test_redis_in_use_but_not_answering_is_an_error(monkeypatch):
    checker = IntegrationChecker(_fake_container(_clean(), session_backend="redis", session_ping=False))
    monkeypatch.setattr(checker, "ping_redis", _async(PingResult(False, "refused", "연결이 거부됐어요.")))
    assert asyncio.run(checker.check_redis()).status == "error"


# ── Celery ───────────────────────────────────────────────────────
def _runner(store_backend="mysql", workers=0):
    settings = _clean(celery_broker_url="redis://127.0.0.1:6399/1")
    return settings, AdaptiveJobRunner(settings, SimpleNamespace(backend=store_backend), workers=workers)


def _celery_checker(monkeypatch, probe, *, store_backend="mysql", jobs=None, settings=None):
    if jobs is None:
        settings, jobs = _runner(store_backend)
    checker = IntegrationChecker(_fake_container(settings or _clean(celery_broker_url="redis://127.0.0.1:6399/1"),
                                                 store_backend=store_backend, jobs=jobs))
    monkeypatch.setattr(checker, "celery_probe", _async(probe))
    return checker, jobs


BROKER_OK = PingResult(True, latency_ms=2.0, target="127.0.0.1:6399/1")


def test_worker_started_after_fastapi_switches_to_celery_without_restart(monkeypatch):
    checker, jobs = _celery_checker(monkeypatch, CeleryProbe("127.0.0.1:6399/1", BROKER_OK, ["celery@PC"]))
    assert jobs.name == "background"
    verdict = asyncio.run(checker.check_celery())
    assert verdict.status == "ok" and "방금 Celery로 전환" in verdict.summary
    assert jobs.name == "celery" and [c.status for c in verdict.checks] == ["ok", "ok", "ok"]


def test_no_worker_is_an_error_with_the_windows_aware_command(monkeypatch):
    checker, jobs = _celery_checker(monkeypatch, CeleryProbe("127.0.0.1:6399/1", BROKER_OK, []))
    verdict = asyncio.run(checker.check_celery())
    assert verdict.status == "error" and "celery -A app.tasks.celery_app.celery_app worker" in (verdict.hint or "")
    assert "재시작 없이" in (verdict.hint or "") and jobs.name == "background"


def test_windows_worker_command_uses_threads_pool(monkeypatch):
    monkeypatch.setattr(ic.infra_probe.sys, "platform", "win32")
    assert ic.infra_probe.worker_command().endswith("--pool=threads --concurrency=2")


def test_broker_down_explains_the_cause(monkeypatch):
    probe = CeleryProbe("127.0.0.1:6399/1", PingResult(False, "refused", "연결이 거부됐어요.", target="127.0.0.1:6399/1"))
    checker, _ = _celery_checker(monkeypatch, probe)
    verdict = asyncio.run(checker.check_celery())
    assert verdict.status == "error" and "연결이 거부됐어요" in verdict.summary
    assert "docker start aidul-redis" in (verdict.hint or "")


def test_localhost_only_reachable_as_127_is_a_warning(monkeypatch):
    broker = PingResult(True, latency_ms=3.0, target="localhost:6379/1", via_ipv4=True)
    checker, _ = _celery_checker(monkeypatch, CeleryProbe("localhost:6379/1", broker, ["celery@PC"]))
    verdict = asyncio.run(checker.check_celery())
    assert verdict.status == "warn" and "127.0.0.1" in (verdict.hint or "")


def test_celery_needs_mysql(monkeypatch):
    checker, _ = _celery_checker(monkeypatch, CeleryProbe("x", BROKER_OK, ["celery@PC"]), store_backend="memory")
    assert asyncio.run(checker.check_celery()).status == "warn"


def test_celery_without_broker_setting_is_off_not_error():
    checker = IntegrationChecker(_fake_container(_clean()))
    verdict = asyncio.run(checker.check_celery())
    assert verdict.status == "off" and "CELERY_BROKER_URL" in verdict.summary


# ── MCP 서버 ─────────────────────────────────────────────────────
def _mcp_checker(monkeypatch, *, api_keys="svc-key", mcp_key="svc-key", stdio=None, http=None, mcp_check=True):
    monkeypatch.setattr("app.mcp_server.config.ENV_FILES", ())
    monkeypatch.delenv("AIDUL_MCP_API_KEY", raising=False)
    monkeypatch.setenv("AIDUL_MCP_API_KEY", mcp_key)
    monkeypatch.setattr("app.mcp_server.config.MCPSettings.model_config",
                        {**__import__("app.mcp_server.config", fromlist=["x"]).MCPSettings.model_config, "env_file": None})
    checker = IntegrationChecker(_fake_container(_clean(api_keys=api_keys, mcp_check=mcp_check)))
    monkeypatch.setattr(checker, "mcp_stdio_check", _async(stdio or {"ok": True, "tools": 12, "backend_ok": True,
                                                                      "error": "", "kind": ""}))
    monkeypatch.setattr(checker, "mcp_http_check", _async(http or {"running": False, "ok": False, "tools": 0,
                                                                    "error": "", "url": "http://127.0.0.1:8765/mcp"}))
    return checker


def test_mcp_stdio_round_trip_ok(monkeypatch):
    verdict = asyncio.run(_mcp_checker(monkeypatch).check_mcp())
    assert verdict.status == "ok" and "도구 12개" in verdict.summary and "FastAPI 왕복" in verdict.summary
    assert [c.status for c in verdict.checks] == ["ok", "ok", "off"]


def test_mcp_key_not_in_api_keys_is_an_error_naming_the_variable(monkeypatch):
    verdict = asyncio.run(_mcp_checker(monkeypatch, mcp_key="other").check_mcp())
    assert verdict.status == "error" and "AIDUL_MCP_API_KEY" in verdict.summary
    assert "API_KEYS" in (verdict.hint or "")


def test_mcp_backend_rejection_is_reported(monkeypatch):
    stdio = {"ok": True, "tools": 11, "backend_ok": False, "error": "[HTTP_403] API 키", "kind": "auth"}
    verdict = asyncio.run(_mcp_checker(monkeypatch, stdio=stdio).check_mcp())
    assert verdict.status == "error" and "API_KEYS" in (verdict.hint or "")


def test_mcp_http_mode_is_checked_when_running(monkeypatch):
    http = {"running": True, "ok": True, "tools": 11, "error": "", "url": "http://127.0.0.1:8765/mcp"}
    verdict = asyncio.run(_mcp_checker(monkeypatch, http=http).check_mcp())
    assert verdict.status == "ok" and "stdio·HTTP" in verdict.summary


def test_mcp_settings_also_read_aidul_prefix(monkeypatch):
    from app.mcp_server.config import MCPSettings

    monkeypatch.delenv("AIDUL_MCP_API_KEY", raising=False)
    monkeypatch.setenv("AIDUL_MCP_API_KEY", "renamed-key")
    monkeypatch.setenv("PORT", "8080")  # Cloud Run 의 PORT 는 MCP 포트로 읽으면 안 됨
    settings = MCPSettings(_env_file=None)
    assert settings.api_key.get_secret_value() == "renamed-key" and settings.port == 8765


def test_real_mcp_stdio_server_starts_and_lists_all_tools(monkeypatch):
    """FastAPI 가 MCP 서버를 실제로 stdio 로 띄워 도구 목록을 받습니다(백엔드 없음 → 왕복은 unreachable)."""
    monkeypatch.setenv("AIDUL_MCP_API_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("AIDUL_MCP_MAX_RETRIES", "0")
    monkeypatch.setenv("AIDUL_MCP_TIMEOUT_SECONDS", "2")
    from app.mcp_server.config import MCPSettings

    checker = IntegrationChecker(_fake_container(_clean(mcp_check=True, mcp_check_timeout_s=40)))
    out = asyncio.run(checker.mcp_stdio_check(MCPSettings()))
    assert out["ok"] and out["tools"] == ic.MCP_TOOL_COUNT
    assert not out["backend_ok"] and out["kind"] == "unreachable"


# ── 웹크롤러 ─────────────────────────────────────────────────────
def _write_status(tmp_path, data):
    (tmp_path / "crawler_status.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


RUN_OK = {"ok": True, "mode": "fixtures", "finished_at": "2026-12-04T08:08:01+00:00", "candidates": 22,
          "by_status": {"collected": 16, "duplicate": 3, "excluded": 3},
          "sources": {"attempted": 3, "ok": 3, "blocked": 0, "failed": 0},
          "fetchers": {"static": {"pages": 2, "failed": 0, "error": None},
                       "selenium": {"pages": 1, "failed": 0, "error": None}},
          "mysql": {"requested": False, "saved": None, "error": None}}


def test_crawler_never_run_is_off_with_the_first_command(tmp_path):
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "off" and "crawler.run_crawl --fixtures" in (verdict.hint or "")


def test_crawler_run_record_is_shown(tmp_path):
    _write_status(tmp_path, {"run_crawl": RUN_OK, "verify_sources": {
        "ok": True, "finished_at": "2026-12-04T08:08:03+00:00", "summary": {"verified": 3, "mismatch": 1}}})
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "ok" and "후보 22건" in verdict.summary and "Selenium 1쪽" in verdict.summary
    labels = {c.label.split(" ")[0]: c.status for c in verdict.checks}
    assert labels["Selenium"] == "ok" and labels["BeautifulSoup4"] == "ok" and labels["원문"] == "ok"


def test_crawler_selenium_failure_is_an_error(tmp_path):
    bad = json.loads(json.dumps(RUN_OK))
    bad["fetchers"]["selenium"] = {"pages": 0, "failed": 1, "error": "SessionNotCreatedException: version"}
    _write_status(tmp_path, {"run_crawl": bad})
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "error" and "chromedriver" in (verdict.hint or "")


def test_crawler_mysql_candidates_are_counted(tmp_path):
    rec = json.loads(json.dumps(RUN_OK))
    rec["mysql"] = {"requested": True, "saved": 16, "error": None}
    _write_status(tmp_path, {"run_crawl": rec})
    container = _fake_container(_clean(), store_backend="mysql",
                                candidate_stats={"count": 16, "last_at": "2026-12-04T17:08:01"})
    verdict = asyncio.run(IntegrationChecker(container).check_crawler())
    mysql = next(c for c in verdict.checks if c.label.startswith("MySQL"))
    assert mysql.status == "ok" and mysql.summary.startswith("16건")


def test_run_crawl_cli_writes_the_record_the_tab_reads(tmp_path):
    """오프라인 고정 HTML(정적 소스만)로 실제 CLI 를 돌리고, 탭이 그 기록을 읽는지."""
    from crawler.run_crawl import ROOT, main
    from crawler.status import read_status

    code = main(["--fixtures", str(ROOT / "tests" / "fixtures" / "crawler"), "--out", str(tmp_path / "out"),
                 "--only", "wikisource_yun_dongju", "gutenberg_anne"])
    record = read_status()["run_crawl"]
    assert code == 0 and record["ok"] and record["mode"] == "fixtures" and record["candidates"] > 0
    assert record["fetchers"]["static"]["pages"] == 2 and record["sources"]["ok"] == 2
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "ok"



# ── GCP Cloud Run(2026-12-17): 운영 서버는 .env 를 읽지 않음 → 고치는 방법을 배포 명령으로, 웹크롤러는 수집 Job 기록 ──
NO_CRAWLER = {"bs4": "4.13", "lxml": "6.0", "selenium": "4.38", "bs4_parse_ok": True, "driver": "Selenium Manager 자동 탐색",
              "chrome": None, "crawler_package": False}


@pytest.fixture
def cloud_run(monkeypatch):
    """Cloud Run 처럼: K_SERVICE 있음, 웹 이미지에 수집기 패키지 없음."""
    monkeypatch.setenv("K_SERVICE", "aidul-agent")
    monkeypatch.delenv("CRAWLER_JOB", raising=False)
    monkeypatch.delenv("RUN_CELERY_WORKER", raising=False)
    monkeypatch.setattr(ic.infra_probe, "crawler_environment", lambda: dict(NO_CRAWLER))


def test_cloud_run_missing_key_hint_points_to_deploy_keys(cloud_run):
    """CASE 4~6: .env 에 넣어도 운영은 '키 비어 있음' → 'deploy.sh keys → deploy' 안내(.env·FastAPI 재시작 안내 아님)."""
    keys = {k.env: k for k in asyncio.run(IntegrationChecker(_fake_container(_clean())).check_openapi(True))}
    for env in ("EASYLAW_API_KEY", "NL_CERT_KEY", "ASSEMBLY_API_KEY"):
        hint = keys[env].hint or ""
        assert keys[env].status == "off" and "deploy.sh keys" in hint and "deploy.sh deploy" in hint and env in hint
        assert "FastAPI를 다시 시작" not in hint


def test_local_missing_key_hint_is_unchanged(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    keys = {k.env: k for k in asyncio.run(IntegrationChecker(_fake_container(_clean())).check_openapi(True))}
    assert "backend/.env 에 EASYLAW_API_KEY" in (keys["EASYLAW_API_KEY"].hint or "")


def test_cloud_run_background_runner_hint_is_redeploy(cloud_run):
    """CASE 1: 예전 deploy.sh(JOB_RUNNER=background) → '새 deploy.sh 로 build → deploy'."""
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean(job_runner="background"))).check_celery())
    assert verdict.status == "off" and "deploy.sh build" in (verdict.hint or "") and ".env" in (verdict.hint or "")


def test_cloud_run_worker_still_starting_hint(cloud_run, monkeypatch):
    """새 배포인데 워커가 아직 안 뜸(웹 준비 뒤 몇 초) → 1분 뒤 다시 · logs 확인 안내(로컬 명령 안내 아님)."""
    monkeypatch.setenv("RUN_CELERY_WORKER", "true")
    checker, _ = _celery_checker(monkeypatch, CeleryProbe("redis://10.0.0.3:6379/1", BROKER_OK, []))
    verdict = asyncio.run(checker.check_celery())
    assert verdict.status == "error" and "deploy.sh logs" in (verdict.hint or "") and "celery -A" not in (verdict.hint or "")


def test_cloud_run_mcp_missing_key_hint(cloud_run, monkeypatch):
    """CASE 2: MCP 서비스 키 비어 있음 → 새 deploy.sh 가 API_KEYS 시크릿을 연결한다는 안내."""
    verdict = asyncio.run(_mcp_checker(monkeypatch, mcp_key="").check_mcp())
    assert verdict.status == "error" and "deploy.sh deploy" in (verdict.hint or "") and "Secret" not in verdict.summary


def test_cloud_run_without_crawler_job_is_a_warning_with_the_command(cloud_run):
    """CASE 3: 웹 이미지에 수집기 없음 + 수집 Job 없음 → '사용 안 함'이 아니라 경고 + deploy.sh crawler."""
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "warn" and "deploy.sh crawler" in (verdict.hint or "")
    assert verdict.facts["runner"] == "cloud-run-job" and verdict.checks[0].status == "warn"


def test_cloud_run_crawler_job_record_is_shown(cloud_run, monkeypatch, tmp_path):
    """수집 Job 이 같은 버킷에 남긴 실행 기록(Selenium·BS4·원문 대조) + MySQL 건수를 웹 「연동 상태」에서 봄."""
    monkeypatch.setenv("CRAWLER_JOB", "aidul-crawler")
    _write_status(tmp_path, {"run_crawl": RUN_OK, "verify_sources": {
        "ok": True, "finished_at": "2026-12-04T08:08:03+00:00", "summary": {"verified": 3}}})
    container = _fake_container(_clean(), store_backend="mysql", candidate_stats={"count": 16, "last_at": "2026-12-04T17:08:01"})
    verdict = asyncio.run(IntegrationChecker(container).check_crawler())
    labels = {c.label: c for c in verdict.checks}
    assert verdict.status == "ok" and "aidul-crawler" in verdict.summary
    assert labels["수집 작업(Cloud Run Job aidul-crawler)"].status == "ok"
    assert labels["Selenium(수집 작업의 헤드리스 크롬)"].summary == "1쪽 수집"
    assert "후보 22건" in labels["마지막 수집(수집 작업)"].summary and labels["원문 대조(수집 작업)"].status == "ok"
    assert labels["MySQL quote_candidates"].summary.startswith("16건")


def test_cloud_run_crawler_job_selenium_failure_is_an_error(cloud_run, monkeypatch, tmp_path):
    monkeypatch.setenv("CRAWLER_JOB", "aidul-crawler")
    bad = json.loads(json.dumps(RUN_OK))
    bad["fetchers"]["selenium"] = {"pages": 0, "failed": 1, "error": "WebDriverException: chrome not reachable"}
    _write_status(tmp_path, {"run_crawl": bad})
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "error" and "crawler_job.sh status" in (verdict.hint or "")


def test_cloud_run_crawler_job_without_runs_yet(cloud_run, monkeypatch):
    monkeypatch.setenv("CRAWLER_JOB", "aidul-crawler")
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "ok" and "아직 실행 기록이 없어요" in verdict.summary and "crawler_job.sh run" in (verdict.hint or "")


def test_cloud_run_shows_korean_time_even_though_the_server_is_utc(cloud_run):
    """Cloud Run 컨테이너 시간대는 UTC — 「연동 상태」 시각은 한국 시각(CRAWL_TIMEZONE 기본 Asia/Seoul)으로."""
    assert ic._local_time("2026-12-16T15:10:41+00:00") == "12-17 00:10"


def test_mcp_key_with_trailing_newline_is_named_and_cloud_fix_is_redeploy(cloud_run, monkeypatch):
    """CASE 1(12-17 오후): API_KEYS 시크릿 끝 줄바꿈 → FastAPI 는 지우고 비교, MCP 는 그대로 헤더에 → 두 줄 모두 실패.
    원인을 '끝 줄바꿈'으로 정확히 알려 주고, 운영 고치는 방법은 deploy(시크릿 정리 + 다시 배포). 값은 화면에 없음."""
    stdio = {"ok": True, "tools": 12, "backend_ok": False, "kind": "unreachable",
             "error": "[BACKEND_UNAVAILABLE] 아이들 에이전트 서버에 연결할 수 없어요."}
    verdict = asyncio.run(_mcp_checker(monkeypatch, api_keys="svc-key\n", mcp_key="svc-key\n", stdio=stdio).check_mcp())
    assert verdict.status == "error" and "줄바꿈" in verdict.summary and "BACKEND_UNAVAILABLE" in verdict.summary
    assert "deploy.sh deploy" in (verdict.hint or "") and verdict.facts["key_padded"] is True
    assert "줄바꿈" in verdict.checks[0].summary and "svc-key" not in json.dumps(verdict.facts, ensure_ascii=False)


def test_mcp_key_with_trailing_space_local_fix_mentions_env(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    verdict = asyncio.run(_mcp_checker(monkeypatch, api_keys="svc-key", mcp_key="svc-key ").check_mcp())
    assert verdict.status == "error" and "backend/.env" in (verdict.hint or "") and "공백" in (verdict.hint or "")


def _timeout_registry(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    return OpenApiRegistry(settings, transport=httpx.MockTransport(handler))


def test_cloud_run_timeouts_point_to_static_egress(cloud_run, monkeypatch):
    """CASE 2~5: 운영에서 기관 서버 시간 초과 → 'PC 방화벽'이 아니라 공유 IP 풀 → deploy.sh egress 안내."""
    monkeypatch.delenv("EGRESS_MODE", raising=False)
    settings = _clean(kosis_api_key="kosis-secret", easylaw_api_key=EZ_KEY)
    keys = {k.env: k for k in asyncio.run(IntegrationChecker(_fake_container(settings, registry=_timeout_registry(settings)))
                                          .check_openapi(True))}
    for env in ("KOSIS_API_KEY", "EASYLAW_API_KEY"):
        hint = keys[env].hint or ""
        assert keys[env].status == "error" and "deploy.sh egress" in hint and "공유 IP 풀" in hint and "이 PC" not in hint


def test_cloud_run_timeouts_with_static_ip_suggest_allowlist_request(cloud_run, monkeypatch):
    monkeypatch.setenv("EGRESS_MODE", "static")
    monkeypatch.setenv("EGRESS_IP", "203.0.113.10")
    settings = _clean(kosis_api_key="kosis-secret")
    kosis = next(k for k in asyncio.run(IntegrationChecker(_fake_container(settings, registry=_timeout_registry(settings)))
                                        .check_openapi(True)) if k.env == "KOSIS_API_KEY")
    assert "203.0.113.10" in (kosis.hint or "") and "OPENAPI_IP_ALLOWLIST_REQUEST" in (kosis.hint or "")


def test_local_timeouts_keep_the_pc_network_hint(monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    settings = _clean(kosis_api_key="kosis-secret")
    kosis = next(k for k in asyncio.run(IntegrationChecker(_fake_container(settings, registry=_timeout_registry(settings)))
                                        .check_openapi(True)) if k.env == "KOSIS_API_KEY")
    assert "이 PC" in (kosis.hint or "") and "egress" not in (kosis.hint or "")


# ── 2026-12-18: 웹크롤러 '마지막 자동 확인'(쉼의 이유 · 스케줄러가 깨우는지) ──────────────────
IDLE_TICK = {"at": "2026-12-17T20:50:31+00:00", "trigger": "schedule", "task": "idle", "status": "idle", "exit_code": 0,
             "reason": "할 일 없음(모든 소스가 최신) · 최근 7일 동안 새로 모은 글 57편 — 사람 검토 속도에 맞춰 작품 찾기 쉼(기준 40편)"}


def _job_checker(tmp_path, monkeypatch, tick):
    monkeypatch.setenv("CRAWLER_JOB", "aidul-crawler")
    _write_status(tmp_path, {"run_crawl": RUN_OK, **({"auto_run": tick} if tick else {})})
    return IntegrationChecker(_fake_container(_clean()))


def test_cloud_run_heartbeat_explains_a_quiet_night(cloud_run, monkeypatch, tmp_path):
    """운영 12-18: 00:20 뒤 밤새 '쉼'이었는데 화면엔 아무것도 없었음 → 마지막 확인 시각과 이유를 그대로 보여 줌."""
    checker = _job_checker(tmp_path, monkeypatch, IDLE_TICK)
    row = checker._heartbeat_check(IDLE_TICK, watch=True, now=datetime(2026, 12, 18, 1, 11, tzinfo=timezone.utc))
    assert row.status == "ok" and row.summary.startswith("12-18 05:50 · 쉼 — 할 일 없음")
    assert "최근 7일 동안 새로 모은 글 57편" in row.summary
    verdict = asyncio.run(checker.check_crawler())
    labels = {c.label: c for c in verdict.checks}
    assert "마지막 자동 확인(Cloud Scheduler → Job)" in labels and verdict.facts["last_tick"]["status"] == "idle"


def test_cloud_run_heartbeat_warns_when_the_scheduler_stops_waking_the_job(cloud_run, monkeypatch, tmp_path):
    checker = _job_checker(tmp_path, monkeypatch, IDLE_TICK)
    tick = {**IDLE_TICK, "at": "2026-12-17T15:20:00+00:00"}  # 한국 00:20 뒤로 기록 없음
    during = checker._heartbeat_check(tick, watch=True, now=datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc))  # 02:00
    assert during.status == "warn" and "100분 동안 확인 기록이 없어요" in during.summary and "Cloud Scheduler" in during.summary
    early = checker._heartbeat_check({**IDLE_TICK, "at": "2026-12-16T20:50:00+00:00"}, watch=True,
                                     now=datetime(2026, 12, 17, 15, 10, tzinfo=timezone.utc))  # 00:10 — 아직 이름
    assert early.status == "ok"
    missed = checker._heartbeat_check({**IDLE_TICK, "at": "2026-12-16T20:50:00+00:00"}, watch=True,
                                      now=datetime(2026, 12, 18, 1, 0, tzinfo=timezone.utc))  # 10:00, 지난밤 기록 없음
    assert missed.status == "warn" and "지난 시간대" in missed.summary


def test_cloud_run_heartbeat_hint_and_errors(cloud_run, monkeypatch, tmp_path):
    failed = {"at": "2026-12-17T15:30:05+00:00", "status": "error", "exit_code": 1,
              "message": "자동 수집 실행 실패 — OperationalError: (2003, 'Can't connect')"}
    checker = _job_checker(tmp_path, monkeypatch, failed)
    row = checker._heartbeat_check(failed, watch=True, now=datetime(2026, 12, 17, 15, 31, tzinfo=timezone.utc))
    assert row.status == "error" and "실패" in row.summary and "OperationalError" in row.summary
    now = datetime.now(timezone.utc).isoformat()  # 전체 점검은 실제 시각과 비교하므로 '방금 실패'로(날짜가 지나면 깨지던 시험)
    verdict = asyncio.run(_job_checker(tmp_path, monkeypatch, {**failed, "at": now}).check_crawler())
    # 2026-12-18 오후: 깨우기는 됐고 실행이 실패 → 스케줄러 안내(resume)가 아니라 실행 기록(run.log)을 보는 안내
    assert verdict.status == "error" and "crawler_job.sh logs" in (verdict.hint or "") and "resume" not in (verdict.hint or "")


def test_cloud_run_old_crawler_image_has_no_heartbeat_yet(cloud_run, monkeypatch, tmp_path):
    verdict = asyncio.run(_job_checker(tmp_path, monkeypatch, None).check_crawler())
    row = {c.label: c for c in verdict.checks}["마지막 자동 확인(Cloud Scheduler → Job)"]
    assert row.status == "off" and "deploy.sh crawler" in row.summary and verdict.status == "ok"


def test_local_auto_run_heartbeat_is_shown_without_warnings(monkeypatch, tmp_path):
    """내 PC(Windows 작업 스케줄러로 crawler.auto_run): 이유는 보여 주되 PC 절전·종료로 오래된 기록은 경고하지 않음."""
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("CRAWLER_JOB", raising=False)
    _write_status(tmp_path, {"run_crawl": RUN_OK, "auto_run": {**IDLE_TICK, "at": "2026-01-01T00:00:00+00:00"}})
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    row = {c.label: c for c in verdict.checks}["마지막 자동 확인(crawler.auto_run)"]
    assert row.status == "ok" and "작품 찾기 쉼" in row.summary


def test_local_pc_without_crawler_package_is_unchanged(monkeypatch):
    """내 PC(K_SERVICE 없음·CRAWLER_JOB 없음)는 예전 그대로."""
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.delenv("CRAWLER_JOB", raising=False)
    monkeypatch.setattr(ic.infra_probe, "crawler_environment", lambda: dict(NO_CRAWLER))
    verdict = asyncio.run(IntegrationChecker(_fake_container(_clean())).check_crawler())
    assert verdict.status == "off" and "개발 PC" in verdict.summary

# ── Open API 실제 호출 ───────────────────────────────────────────
GATEWAY_30 = (b"<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
              b"<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg><returnReasonCode>30</returnReasonCode>"
              b"</cmmMsgHeader></OpenAPI_ServiceResponse>")
STD_OK = {"response": {"header": {"resultCode": "00", "resultMsg": "OK"},
                       "body": {"items": {"item": [{"name": "센터"}]}, "totalCount": 1}}}


def _transport(calls: list[str]) -> httpx.MockTransport:
    """youth_mental 은 활용신청 안 됨(30), kcps 는 요청변수 응답(인증 통과), 나머지 성공, 생활법령은 헤더 키 확인."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if "getYouthCnslCohortSttsMtlService" in request.url.path:
            return httpx.Response(200, content=GATEWAY_30)
        if "KorKcpsSurveyResp" in request.url.path:
            return httpx.Response(200, json={"header": {"resultCode": "10", "resultMsg": "INVALID_REQUEST_PARAMETER_ERROR"}})
        if "easylaw" in request.url.host:
            assert request.headers["SERVICE-KEY"] == EZ_KEY
            assert "serviceKey" not in parse_qs(urlparse(str(request.url)).query)
            return httpx.Response(200, json=STD_OK)
        if "odcloud" in request.url.host:
            return httpx.Response(200, json={"data": [{"구분": "1"}], "totalCount": 1})
        if "1170000" in request.url.path:
            return httpx.Response(200, text="<LawSearch><totalCnt>1</totalCnt><resultCode>00</resultCode>"
                                             "<resultMsg>success</resultMsg><law id=\"1\"><법령명한글>청소년 보호법</법령명한글>"
                                             "</law></LawSearch>", headers={"Content-Type": "application/xml"})
        return httpx.Response(200, json=STD_OK)

    return httpx.MockTransport(handler)


def by_source_ok(key, source: str) -> bool:
    """그 소스를 호출해 응답(정상 또는 요청변수 부족 = 인증 통과)을 받았는지."""
    return any(s.source == source and s.status == "ok" for s in key.sources)


def test_probe_groups_results_by_key_and_explains_partial_auth_failures():
    calls: list[str] = []
    settings = _clean(data_go_kr_service_key=DATA_KEY, easylaw_api_key=EZ_KEY)
    registry = OpenApiRegistry(settings, transport=_transport(calls))
    keys = {k.env: k for k in asyncio.run(IntegrationChecker(_fake_container(settings, registry=registry))
                                          .check_openapi(True))}

    data = keys["DATA_GO_KR_SERVICE_KEY"]
    by_source = {s.source: s for s in data.sources}
    assert data.configured and data.status == "warn" and len(data.sources) == 9  # 16. 외교부 연설문 포함
    assert by_source_ok(data, "mofa_speech")
    assert by_source["youth_center"].status == "ok" and by_source["youth_center"].items == 1
    assert by_source["youth_mental"].status == "error" and by_source["youth_mental"].code == "UPSTREAM_AUTH"
    assert by_source["kcps_survey"].status == "ok" and "인증은 통과" in by_source["kcps_survey"].summary
    assert by_source["law_search"].items == 1
    assert data.hint == AUTH_PARTIAL_FIX

    easylaw = keys["EASYLAW_API_KEY"]
    assert easylaw.status == "ok" and {s.source for s in easylaw.sources} == {"easylaw_search", "lifelaw_qna",
                                                                              "lifelaw_info"}
    assert keys["KOSIS_API_KEY"].status == "off" and not keys["KOSIS_API_KEY"].configured
    assert not any("kosis" in path for path in calls)  # 키가 없는 소스는 부르지 않음
    dumped = json.dumps([k.model_dump() for k in keys.values()], ensure_ascii=False)
    assert DATA_KEY not in dumped and EZ_KEY not in dumped  # 비밀값 미노출


def test_empty_easylaw_key_is_off_not_public():
    keys = {k.env: k for k in asyncio.run(IntegrationChecker(_fake_container(_clean())).check_openapi(True))}
    assert keys["EASYLAW_API_KEY"].status == "off" and "EASYLAW_API_KEY" in (keys["EASYLAW_API_KEY"].hint or "")


def test_auth_failure_hint_is_specific_to_the_key():
    def handler(request):
        return httpx.Response(401, text="Unauthorized")

    settings = _clean(easylaw_api_key=EZ_KEY)
    registry = OpenApiRegistry(settings, transport=httpx.MockTransport(handler))
    keys = {k.env: k for k in asyncio.run(IntegrationChecker(_fake_container(settings, registry=registry))
                                          .check_openapi(True))}
    assert keys["EASYLAW_API_KEY"].status == "error" and "open.easylaw.go.kr" in (keys["EASYLAW_API_KEY"].hint or "")


def test_quota_is_a_warning_not_a_key_error():
    def handler(request):
        return httpx.Response(429, text="Too Many Requests")

    settings = _clean(kosis_api_key="kosis-key")
    registry = OpenApiRegistry(settings, transport=httpx.MockTransport(handler))
    kosis = next(k for k in asyncio.run(IntegrationChecker(_fake_container(settings, registry=registry))
                                        .check_openapi(True)) if k.env == "KOSIS_API_KEY")
    assert kosis.status == "warn" and kosis.sources[0].status == "warn"


def test_probe_bypasses_the_cache_so_a_fixed_key_shows_up_immediately():
    calls: list[str] = []
    settings = _clean(data_go_kr_service_key=DATA_KEY)
    registry = OpenApiRegistry(settings, transport=_transport(calls))
    checker = IntegrationChecker(_fake_container(settings, registry=registry))
    asyncio.run(checker.probe_source("youth_center"))
    asyncio.run(checker.probe_source("youth_center"))
    assert sum("teenDscsnSrcnServiceV2" in p for p in calls) == 2
    asyncio.run(registry.fetch("youth_center", {"pageNo": "1", "numOfRows": "1"}))  # 일반 호출은 캐시 사용
    assert sum("teenDscsnSrcnServiceV2" in p for p in calls) == 2


def test_unreachable_open_api_is_reported_per_source():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("blocked", request=request)

    settings = _clean(kosis_api_key="kosis-secret")
    registry = OpenApiRegistry(settings, transport=httpx.MockTransport(handler))
    keys = asyncio.run(IntegrationChecker(_fake_container(settings, registry=registry)).check_openapi(True))
    kosis = next(k for k in keys if k.env == "KOSIS_API_KEY")
    assert kosis.status == "error" and kosis.sources[0].code == "UPSTREAM_FAILED"
    assert "방화벽" in (kosis.hint or "")
    assert "kosis-secret" not in json.dumps(kosis.model_dump(), ensure_ascii=False)


def test_childcare_panel_probes_pass_with_the_official_0000_response():
    """육아정책연구소 2종이 '실패. OK(0000)' 대신 정상으로 나오는지(사용자 화면 재현 → 수정 확인)."""
    from tests.test_openapi_specs import HEIGHT_SAMPLE, KCPS_SAMPLE

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=KCPS_SAMPLE if "KorKcpsSurveyResp" in request.url.path else HEIGHT_SAMPLE)

    settings = _clean(data_go_kr_service_key=DATA_KEY)
    registry = OpenApiRegistry(settings, transport=httpx.MockTransport(handler))
    checker = IntegrationChecker(_fake_container(settings, registry=registry))
    kcps = asyncio.run(checker.probe_source("kcps_survey"))
    kececp = asyncio.run(checker.probe_source("kececp_stats"))
    assert (kcps.status, kcps.items, kcps.code) == ("ok", 2, None)
    assert (kececp.status, kececp.items, kececp.code) == ("ok", 4, None)
    kcps_query = parse_qs(urlparse(str(next(r for r in seen if "KorKcps" in r.url.path).url)).query)
    assert kcps_query["srvyId"] == ["KPS00001"]


def test_mysql_last_collected_time_is_not_shifted_by_nine_hours():
    """MySQL TIMESTAMP 를 UTC 로 오해해 '11:01 수집 → 20:01 표시'가 되던 문제(시간대와 무관한 UNIX 시각으로 받음)."""
    from datetime import datetime, timezone
    from decimal import Decimal

    from app.db.store import MySQLStore

    collected = datetime(2026, 12, 7, 2, 1, tzinfo=timezone.utc)  # = 한국 시각 12-07 11:01
    queries: list[str] = []

    def fetch_one(sql: str, *args):
        queries.append(sql)
        return {"n": 10984, "last_ts": Decimal(int(collected.timestamp()))}

    store = MySQLStore.__new__(MySQLStore)
    store.pool = SimpleNamespace(fetch_one=fetch_one)
    stats = store.candidate_stats()
    assert "UNIX_TIMESTAMP(MAX(collected_at))" in queries[0]
    assert stats == {"count": 10984, "last_at": "2026-12-07T02:01:00+00:00"}
    assert ic._local_time(stats["last_at"]) == collected.astimezone().strftime("%m-%d %H:%M")


def test_mysql_last_collected_time_when_table_is_empty():
    from app.db.store import MySQLStore

    store = MySQLStore.__new__(MySQLStore)
    store.pool = SimpleNamespace(fetch_one=lambda *a: {"n": 0, "last_ts": None})
    assert store.candidate_stats() == {"count": 0, "last_at": None}


def test_cloud_run_failed_discovery_shows_the_cause_not_the_plan(cloud_run, monkeypatch, tmp_path):
    """사용자 화면 12:12: '작품 찾기 실패 — 수집 대기열이 비어 새 작품을 찾아요(…)' 만 보여 원인을 몰랐음(2026-12-18 오후).
    이제 수집기가 남긴 결과(예외 — 고치는 방법)를 보여 주고, 안내는 스케줄러가 아니라 실행 기록(run.log) 보기."""
    failed = {"at": "2026-12-18T03:12:45+00:00", "trigger": "manual", "task": "discover", "status": "failed",
              "exit_code": 0, "reason": "수집 대기열이 비어 새 작품을 찾아요(최근 7일 새 글 7편/기준 500편 · 검토 대기 문장 10205건)",
              "message": "수집기 종료 코드 1: ModuleNotFoundError: No module named 'fastapi' — 수집 이미지에 라이브러리·파일이 "
                         "빠졌어요 → 새 이미지로 ./deploy/gcp/deploy.sh crawler"}
    checker = _job_checker(tmp_path, monkeypatch, failed)
    row = checker._heartbeat_check(failed, watch=True, now=datetime(2026, 12, 18, 4, 5, tzinfo=timezone.utc))
    assert row.status == "error" and "작품 찾기 실패" in row.summary
    assert "ModuleNotFoundError" in row.summary and "deploy.sh crawler" in row.summary
    assert "대기열이 비어" not in row.summary
    now = datetime.now(timezone.utc).isoformat()  # 전체 점검은 실제 시각과 비교하므로 '방금 실패'로(날짜가 지나면 깨지던 시험)
    verdict = asyncio.run(_job_checker(tmp_path, monkeypatch, {**failed, "at": now}).check_crawler())
    assert verdict.status == "error" and "crawler_job.sh logs" in (verdict.hint or "")


def test_cloud_run_idle_tick_still_explains_the_plan(cloud_run, monkeypatch, tmp_path):
    """쉼은 예전처럼 '왜 쉬는지'(계획 이유)를 보여 줌 — 결과 메시지로 바꾼 것은 완료·실패뿐."""
    checker = _job_checker(tmp_path, monkeypatch, IDLE_TICK)
    row = checker._heartbeat_check(IDLE_TICK, watch=False)
    assert row.status == "ok" and IDLE_TICK["reason"][:20] in row.summary


def test_cloud_run_egress_hint_mentions_the_rollback_case(cloud_run, monkeypatch):
    """공유 풀 안내: egress 가 '되돌렸어요'로 끝났다면 새 deploy.sh 로 build → deploy → egress(예약 주소 /healthz)."""
    monkeypatch.delenv("EGRESS_MODE", raising=False)
    hint = IntegrationChecker._egress_fix()
    assert "되돌렸어요" in hint and "/healthz" in hint and "build → deploy → egress" in hint
