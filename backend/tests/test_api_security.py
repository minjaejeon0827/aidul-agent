"""웹 보안: 인증(401/403), 속도 제한(429), 보안 헤더, CORS, 신뢰 호스트, 본문 크기, 오류 정보 노출."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import make_settings


def test_health_is_public_and_reports_components(client):
    res = client.get("/healthz")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    # E2E 2차(2026-12-22): 로그인 없이 보이는 정보는 상태값 + 배포 확인용 저장소 종류만(모델 이름·문구 수 빼기)
    assert set(body) == {"status", "version", "components"}
    assert set(body["components"]) == {"store", "session_store"}
    assert "gpt" not in res.text and "offline-rules" not in res.text and "quotes_servable" not in res.text


def test_health_alias_for_cloud_run_answers_the_same(client):
    """/health(2026-12-18 오후): Cloud Run 은 'z 로 끝나는 주소'를 예약해 /healthz 가 컨테이너에 닿지 않음 → 같은 응답의 별칭."""
    a, b = client.get("/health"), client.get("/healthz")
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert set(a.json()["components"]) >= {"store", "session_store"} and "password" not in a.text.lower()


def test_protected_endpoint_requires_credentials(client):
    res = client.post("/api/v1/quotes/recommend", json={"summary": "시험이 걱정된다고 함.", "recent_quote_ids": []})
    assert res.status_code == 401


def test_wrong_api_key_is_403(client):
    res = client.get("/api/v1/quotes/Q001", headers={"X-API-Key": "wrong-key"})
    assert res.status_code == 403


def test_service_api_key_allows_access(client, api_headers):
    res = client.get("/api/v1/quotes/Q001", headers=api_headers)
    assert res.status_code == 200
    assert res.json()["quote_id"] == "Q001"


def test_login_issues_jwt_and_rejects_bad_password(client):
    ok = client.post("/api/v1/auth/token", data={"username": "demo", "password": "demo-pass-1234"})
    assert ok.status_code == 200
    token = ok.json()["access_token"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    bad = client.post("/api/v1/auth/token", data={"username": "demo", "password": "nope"})
    assert bad.status_code == 401


def test_tampered_jwt_is_rejected(client):
    ok = client.post("/api/v1/auth/token", data={"username": "demo", "password": "demo-pass-1234"})
    token = ok.json()["access_token"]
    tampered = token[:-3] + ("aaa" if not token.endswith("aaa") else "bbb")
    res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tampered}"})
    assert res.status_code == 401


def test_login_rate_limit_returns_429(client):
    codes = [client.post("/api/v1/auth/token", data={"username": "demo", "password": "x"}).status_code for _ in range(7)]
    assert 429 in codes, codes


def test_security_headers_present(client):
    res = client.get("/healthz")
    h = res.headers
    assert "default-src 'self'" in h["content-security-policy"]
    assert "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert "x-request-id" in h


def test_untrusted_host_is_rejected(client):
    res = client.get("/healthz", headers={"Host": "evil.example.com"})
    assert res.status_code == 400


def test_cors_allows_only_configured_origin(client):
    allowed = client.options("/api/v1/quotes/Q001", headers={"Origin": "http://localhost:5173",
                                                             "Access-Control-Request-Method": "GET"})
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    denied = client.options("/api/v1/quotes/Q001", headers={"Origin": "https://evil.example",
                                                            "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in denied.headers


def test_body_size_limit_returns_413(client, api_headers):
    big = "가" * (7 * 1024 * 1024 // 3)
    res = client.post("/api/v1/quotes/recommend", headers={**api_headers, "Content-Type": "application/json"},
                      content=('{"summary": "' + big + '"}').encode())
    assert res.status_code == 413


def test_validation_error_does_not_echo_input(client, api_headers):
    payload = {"summary": "<script>alert(1)</script>" * 100, "recent_quote_ids": ["DROP TABLE"]}
    res = client.post("/api/v1/quotes/recommend", headers=api_headers, json=payload)
    assert res.status_code == 422
    assert "<script>" not in res.text and "DROP TABLE" not in res.text


def test_path_parameters_are_pattern_checked(client, api_headers):
    assert client.get("/api/v1/quotes/Q001'%20OR%201=1", headers=api_headers).status_code == 422
    assert client.get("/api/v1/recommendations/../../etc/passwd", headers=api_headers).status_code in (404, 422)


def test_docs_disabled_in_production():
    prod = make_settings(env="production", api_keys="prod-key-0123456789", mysql_password="x", use_mysql=False,
                         jwt_secret="prod-secret-0123456789abcdef0123456789abcdef", cors_origins="https://aidul.example")
    app = create_app(prod)
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.get("/docs", headers={"Host": "localhost"}).status_code == 404
        assert c.get("/openapi.json", headers={"Host": "localhost"}).status_code == 404
        assert "strict-transport-security" in c.get("/healthz", headers={"Host": "localhost"}).headers


def test_production_rejects_wildcard_cors():
    import pytest

    with pytest.raises(Exception):
        make_settings(env="production", api_keys="k", mysql_password="x", cors_origins="*",
                      jwt_secret="prod-secret-0123456789abcdef0123456789abcdef")
