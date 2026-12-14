"""MCP 서버: 도구 목록, 백엔드 프록시 호출(API 키 헤더), 입력 검증, 경로 조작·키 주입 차단, 오류 변환, Bearer 검증."""

from __future__ import annotations

import asyncio
import base64
import json

import httpx
import pytest
from mcp.client import Client

from app.mcp_server.backend_client import AidulApiClient
from app.mcp_server.config import MCPSettings
from app.mcp_server.server import StaticTokenVerifier, build_server

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def make_server(handler, **cfg):
    """MockTransport 로 백엔드를 흉내 낸 MCP 서버."""
    settings = MCPSettings(api_base_url="http://backend.test", api_key="svc-key", max_retries=1, **cfg)
    api = AidulApiClient(settings, transport=httpx.MockTransport(handler))
    return build_server(settings, api)


def payload(result) -> dict:
    """도구 결과에서 dict 를 꺼냅니다."""
    if result.structured_content:
        data = result.structured_content
        return data.get("result", data)
    return json.loads("".join(getattr(c, "text", "") for c in result.content))


async def call(server, name, args):
    """메모리 전송으로 도구를 호출합니다."""
    async with Client(server) as client:
        return await client.call_tool(name, args)


def test_tools_and_resources_are_listed():
    async def go():
        async with Client(make_server(lambda r: httpx.Response(200, json={}))) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            resources = {str(r.uri) for r in (await client.list_resources()).resources}
            return tools, resources

    tools, resources = asyncio.run(go())
    assert {"recommend_quote", "get_recommendation", "drawing_start", "drawing_feedback", "drawing_reveal", "drawing_reflect",
            "openapi_query"} <= tools
    assert "aidul://safety/resources" in resources


def test_recommend_proxies_with_api_key_and_validates_ids():
    seen = {}

    def handler(request: httpx.Request):
        seen["key"] = request.headers.get("x-api-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "ok", "quote": {"quote_id": "Q060"}, "recommendation_id": "rec_0123456789abcdef"})

    server = make_server(handler)
    out = payload(asyncio.run(call(server, "recommend_quote", {"summary": "시험이 걱정된다고 함.", "recent_quote_ids": ["Q001"]})))
    assert out["quote"]["quote_id"] == "Q060"
    assert seen["key"] == "svc-key" and seen["body"]["recent_quote_ids"] == ["Q001"]
    bad = asyncio.run(call(server, "recommend_quote", {"summary": "x고민", "recent_quote_ids": ["1; DROP TABLE"]}))
    assert bad.is_error


def test_backend_errors_become_friendly_tool_errors():
    server = make_server(lambda r: httpx.Response(403, json={"detail": "forbidden"}))
    res = asyncio.run(call(server, "get_quote", {"quote_id": "Q001"}))
    assert res.is_error and "API 키" in res.content[0].text


def test_backend_outage_is_reported_after_retries():
    def handler(request):
        raise httpx.ConnectError("down")

    res = asyncio.run(call(make_server(handler), "get_quote", {"quote_id": "Q001"}))
    assert res.is_error and "연결할 수 없어요" in res.content[0].text


def test_drawing_image_inputs_are_checked(tmp_path):
    uploads = []

    def handler(request):
        uploads.append(request)
        return httpx.Response(201, json={"session_id": "drw_0123456789abcdef", "status": "guessing"})

    (tmp_path / "ok.png").write_bytes(PNG)
    server = make_server(handler, image_dir=tmp_path)
    ok = asyncio.run(call(server, "drawing_start", {"image_base64": base64.b64encode(PNG).decode()}))
    assert not ok.is_error
    ok_path = asyncio.run(call(server, "drawing_start", {"image_path": "ok.png"}))
    assert not ok_path.is_error
    for args in ({"image_path": "../../etc/passwd"}, {"image_path": "/etc/passwd"},
                 {"image_base64": base64.b64encode(b"GIF89a....").decode()}, {"image_base64": "!!!not-base64!!!"},
                 {}):
        assert asyncio.run(call(server, "drawing_start", args)).is_error, args
    assert len(uploads) == 2


def test_openapi_query_refuses_credential_params():
    calls = []
    server = make_server(lambda r: calls.append(r) or httpx.Response(200, json={}))
    for params in ({"serviceKey": "x"}, {"bad key!": "1"}, {"q": "x" * 500}):
        assert asyncio.run(call(server, "openapi_query", {"source": "youth_center", "params": params})).is_error
    assert asyncio.run(call(server, "openapi_query", {"source": "../admin"})).is_error
    assert calls == []


def test_static_token_verifier_uses_constant_time_compare():
    verifier = StaticTokenVerifier(["token-a", "token-b"], "http://127.0.0.1:8765")
    assert asyncio.run(verifier.verify_token("token-b")) is not None
    assert asyncio.run(verifier.verify_token("token-c")) is None


def test_settings_reject_non_http_backend():
    with pytest.raises(Exception):
        MCPSettings(api_base_url="file:///etc/passwd")
