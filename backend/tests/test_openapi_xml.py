"""Open API 연동: XML→JSON 변환, XXE·엔티티 폭탄 차단, 파라미터 화이트리스트, 키 미노출, 업스트림 오류 처리."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.core.errors import ServiceError
from app.openapi_clients.registry import OpenApiRegistry
from app.openapi_clients.xml_json import XmlConversionError, extract_items, xml_to_json
from tests.conftest import make_settings

XML_OK = """<?xml version="1.0" encoding="UTF-8"?>
<response><header><resultCode>00</resultCode><resultMsg>NORMAL SERVICE.</resultMsg></header>
<body><items><item><cnterNm>서울시청소년상담복지센터</cnterNm><telno>02-2285-1318</telno></item>
<item><cnterNm>부산시청소년상담복지센터</cnterNm><telno>051-804-5001</telno></item></items>
<numOfRows>10</numOfRows><pageNo>1</pageNo><totalCount>2</totalCount></body></response>"""

XXE = """<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r>&x;</r>"""
BILLION_LAUGHS = """<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><l>&b;</l>"""


def test_xml_is_converted_to_json_with_repeated_items_as_list():
    data = xml_to_json(XML_OK)
    items, total, code = extract_items(data)
    assert code == "00" and total == 2
    assert [i["cnterNm"] for i in items] == ["서울시청소년상담복지센터", "부산시청소년상담복지센터"]
    json.dumps(data, ensure_ascii=False)  # JSON 직렬화 가능


@pytest.mark.parametrize("payload", [XXE, BILLION_LAUGHS])
def test_dangerous_xml_is_rejected(payload):
    with pytest.raises(XmlConversionError):
        xml_to_json(payload)


def test_malformed_xml_is_rejected():
    with pytest.raises(XmlConversionError):
        xml_to_json("<a><b></a>")


@pytest.fixture(autouse=True)
def _no_operation_override(monkeypatch):
    """다른 테스트가 남긴 OPENAPI_OPERATIONS 가 섞이지 않게(기본값 = 활용명세 경로)."""
    monkeypatch.delenv("OPENAPI_OPERATIONS", raising=False)


def _registry(handler) -> OpenApiRegistry:
    settings = make_settings(data_go_kr_service_key="SECRET-SERVICE-KEY")
    return OpenApiRegistry(settings, transport=httpx.MockTransport(handler))


def test_xml_upstream_response_is_returned_as_json_and_key_is_not_leaked():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(200, text=XML_OK, headers={"Content-Type": "application/xml;charset=UTF-8"})

    result = asyncio.run(_registry(handler).fetch("youth_center", {"pageNo": "1", "ctpvNm": "서울"})).to_dict()
    assert result["source"] == "youth_center"
    assert result["items"][0]["cnterNm"] == "서울시청소년상담복지센터"
    assert "SECRET-SERVICE-KEY" in seen["url"]  # 업스트림에는 키를 붙이되
    assert "SECRET-SERVICE-KEY" not in json.dumps(result, ensure_ascii=False)  # 응답에는 노출하지 않음
    assert seen["url"].startswith("https://apis.data.go.kr/")


def test_unknown_or_malicious_params_are_rejected_before_any_call():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, text=XML_OK)

    reg = _registry(handler)
    with pytest.raises(ServiceError) as e1:
        asyncio.run(reg.fetch("youth_center", {"serviceKey": "attacker"}))
    assert e1.value.status_code == 422
    with pytest.raises(ServiceError):
        asyncio.run(reg.fetch("youth_center", {"ctpvNm": "서울' OR '1'='1"}))
    assert calls == []


def test_upstream_errors_become_502_not_500():
    reg = _registry(lambda request: httpx.Response(500, text="Internal Error with stack trace"))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("youth_center", {"pageNo": "1"}))
    assert exc.value.status_code == 502
    assert "stack trace" not in exc.value.message


def test_operation_removed_by_override_is_a_clear_503(monkeypatch):
    monkeypatch.setenv("OPENAPI_OPERATIONS", json.dumps({"kcps_survey": None}))
    reg = _registry(lambda request: httpx.Response(200, text=XML_OK))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("kcps_survey", {"pageNo": "1"}))
    assert exc.value.status_code == 503 and exc.value.code == "OP_NOT_CONFIGURED"


def test_all_thirteen_sources_are_registered():
    reg = _registry(lambda request: httpx.Response(200, text=XML_OK))
    assert len(reg.list_sources()) == 18  # 1~13 + 14~18(국립중앙도서관·국회 3종·외교부)


# ── 인증키 연동 오류가 '0건 성공'으로 숨지 않는지 ─────────────────────────
GATEWAY_30 = ("<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
              "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>"
              "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")


def test_gateway_key_error_is_reported_not_hidden_as_empty_success():
    reg = _registry(lambda request: httpx.Response(200, text=GATEWAY_30))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("youth_center", {"pageNo": "1"}))
    assert exc.value.status_code == 502 and exc.value.code == "UPSTREAM_AUTH"
    assert "SERVICE_KEY_IS_NOT_REGISTERED_ERROR(30)" in exc.value.message and "활용신청" in exc.value.message


def test_gateway_error_inside_http_error_is_explained():
    gw20 = GATEWAY_30.replace("SERVICE_KEY_IS_NOT_REGISTERED_ERROR", "SERVICE_ACCESS_DENIED_ERROR").replace(">30<", ">20<")
    reg = _registry(lambda request: httpx.Response(403, text=gw20))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("youth_center", {"pageNo": "1"}))
    assert "HTTP 403" in exc.value.message and "SERVICE_ACCESS_DENIED_ERROR(20)" in exc.value.message


def test_nodata_result_code_is_zero_items_not_error():
    xml = "<response><header><resultCode>03</resultCode><resultMsg>NODATA_ERROR</resultMsg></header><body><items/></body></response>"
    result = asyncio.run(_registry(lambda request: httpx.Response(200, text=xml)).fetch("youth_center", {"pageNo": "1"}))
    assert result.items == [] and result.total == 0


def test_odcloud_401_reason_is_shown_without_leaking_key():
    body = '{"code": -4, "msg": "등록되지 않은 인증키 입니다. SECRET-SERVICE-KEY"}'
    reg = _registry(lambda request: httpx.Response(401, text=body, headers={"Content-Type": "application/json"}))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("youth1388", {"page": "1"}))
    assert "HTTP 401" in exc.value.message and "등록되지 않은 인증키" in exc.value.message
    assert "SECRET-SERVICE-KEY" not in exc.value.message


def test_encoding_key_is_decoded_once_so_it_is_not_double_encoded():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["raw_query"] = request.url.query.decode()
        return httpx.Response(200, text=XML_OK)

    decoded = "abc+def/ghi=="
    encoded = "abc%2Bdef%2Fghi%3D%3D"   # 공공데이터포털의 'Encoding' 키 형태
    for key in (decoded, encoded):
        reg = OpenApiRegistry(make_settings(data_go_kr_service_key=key), transport=httpx.MockTransport(handler))
        asyncio.run(reg.fetch("youth_center", {"pageNo": "1"}))
        assert "serviceKey=abc%2Bdef%2Fghi%3D%3D" in seen["raw_query"], (key, seen["raw_query"])   # 정확히 한 번만 인코딩


def test_kosis_error_message_includes_reason():
    reg = OpenApiRegistry(make_settings(kosis_api_key="K" * 20),
                          transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"err": "10", "errMsg": "인증KEY 오류"})))
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("kosis_list", {"vwCd": "MT_ZTITLE"}))
    assert exc.value.code == "UPSTREAM_AUTH"  # 개발가이드 1.4.2: 10 = 인증키 누락
    assert "인증KEY 오류(10)" in exc.value.message


@pytest.mark.parametrize(
    ("exc", "phrase"),
    [
        (httpx.ProxyError("403 Forbidden"), "프록시"),
        (httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"), "TLS 인증서"),
        (httpx.ConnectError("All connection attempts failed"), "연결하지 못했어요"),
    ],
)
def test_network_failures_say_why_without_leaking_the_url(exc, phrase):
    def handler(request: httpx.Request) -> httpx.Response:
        raise type(exc)(f"{exc} url={request.url}", request=request)

    registry = OpenApiRegistry(make_settings(kosis_api_key="kosis-secret-key"), transport=httpx.MockTransport(handler))
    with pytest.raises(ServiceError) as err:
        asyncio.run(registry.fetch("kosis_list", {"vwCd": "MT_ZTITLE"}))
    assert err.value.code == "UPSTREAM_FAILED" and phrase in err.value.message
    assert "kosis-secret-key" not in err.value.message
