"""Open API 13종이 각 기관 활용명세대로 호출·해석되는지(사용자 제공 문서 기준).

- 호출 주소·상세기능 경로·필수 파라미터·인증키 위치(쿼리/헤더)
- 결과코드 해석: 같은 '03' 도 기관마다 뜻이 달라 메시지까지 읽어야 함
"""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.core.errors import ServiceError
from app.openapi_clients.registry import OpenApiRegistry
from app.openapi_clients.xml_json import classify_result
from tests.conftest import make_settings

STD_OK = {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                       "body": {"items": {"item": [{"a": "1"}]}, "totalCount": 1}}}


@pytest.fixture(autouse=True)
def _no_operation_override(monkeypatch):
    monkeypatch.delenv("OPENAPI_OPERATIONS", raising=False)


def _capture(body=None, status=200, content_type="application/json"):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(body, (dict, list)):
            return httpx.Response(status, json=body)
        return httpx.Response(status, text=body or "", headers={"Content-Type": content_type})

    return seen, httpx.MockTransport(handler)


def _registry(transport, **keys) -> OpenApiRegistry:
    base = {"data_go_kr_service_key": "DATA+KEY=", "kosis_api_key": "KOSISKEY=", "careernet_api_key": "CNKEY",
            "easylaw_api_key": "EZKEY"}
    return OpenApiRegistry(make_settings(**{**base, **keys}), transport=transport)


def _call(source, params, body=None, **kw):
    seen, transport = _capture(body if body is not None else STD_OK, **kw)
    result = asyncio.run(_registry(transport).fetch(source, params))
    request = seen[0]
    return result, request, {k: v[0] for k, v in parse_qs(urlsplit(str(request.url)).query).items()}


@pytest.mark.parametrize(
    ("source", "params", "path", "expected"),
    [
        # 성평등가족부: 상세기능 경로가 빠지면 호출이 안 됨(type 은 필수)
        ("youth_mental", {}, "/1383000/yhis/getYouthCnslCohortSttsMtlService/getYouthCnslCohortSttsMtlList",
         {"type": "json", "pageNo": "1"}),
        ("youth_goal", {}, "/1383000/yhis/getYouthCnslCohortSttsGoalService/getYouthCnslCohortSttsGoalList",
         {"type": "json"}),
        ("youth_center", {"ctpvNm": "서울"}, "/1383000/gmis/teenDscsnSrcnServiceV2/getTeenDscsnSrcnListV2",
         {"type": "json", "ctpvNm": "서울"}),
        # 육아정책연구소: 결과형식은 _type, srvyId 필수
        ("kcps_survey", {"srvyId": "S01"}, "/B552655/KorKcpsSurveyResp/getKorKcpsSurveyResp",
         {"_type": "json", "srvyId": "S01"}),
        ("kececp_stats", {"stat": "kdst"}, "/B552655/KorKececpStats/kdstStats", {"_type": "json"}),
        ("kececp_stats", {}, "/B552655/KorKececpStats/heightStats", {"_type": "json"}),
        # 저작권위원회: XML 전용(type 없음)
        ("copyright_expired", {"kind": "multimedia"}, "/B552546/ShrWrtgService/getMtmdExpWrtgList", {}),
        # 국가법령정보 GW: target 고정값, query 기본 *
        ("law_search", {}, "/1170000/law/lawSearchList.do", {"target": "law", "query": "*"}),
        ("law_search", {"target": "detc"}, "/1170000/law/detcSearchList.do", {"target": "detc"}),
    ],
)
def test_data_go_kr_requests_match_the_specs(source, params, path, expected):
    _, request, query = _call(source, params)
    assert request.url.host == "apis.data.go.kr" and request.url.path == path
    assert query["serviceKey"] == "DATA+KEY="  # 쿼리 문자열에서 한 번만 인코딩
    for key, value in expected.items():
        assert query[key] == value
    if source in {"copyright_expired", "law_search"}:
        assert "type" not in query and "_type" not in query


def test_kosis_list_sends_all_required_params():
    _, request, query = _call("kosis_list", {}, body=[{"VW_CD": "MT_ZTITLE", "LIST_ID": "A1", "LIST_NM": "인구"}])
    assert str(request.url).startswith("https://kosis.kr/openapi/statisticsList.do")
    assert query == {"method": "getList", "apiKey": "KOSISKEY=", "vwCd": "MT_ZTITLE", "parentListId": "A",
                     "format": "json", "jsonVD": "Y"}


@pytest.mark.parametrize(
    ("body", "code", "items"),
    [
        ({"err": "11", "errMsg": "인증키 기간만료"}, "UPSTREAM_AUTH", None),
        ({"err": "20", "errMsg": "필수요청변수 누락"}, "UPSTREAM_PARAM", None),
        ({"err": "40", "errMsg": "호출가능건수 제한"}, "UPSTREAM_QUOTA", None),
        ({"err": "30", "errMsg": "조회결과 없음"}, None, 0),
        ('<?xml version="1.0" encoding="UTF-8"?><error><err>10</err><errMsg>인증키 누락</errMsg></error>',
         "UPSTREAM_AUTH", None),
    ],
)
def test_kosis_error_table_is_followed(body, code, items):
    _seen, transport = _capture(body, content_type="application/xml")
    reg = _registry(transport)
    if code:
        with pytest.raises(ServiceError) as exc:
            asyncio.run(reg.fetch("kosis_list", {}))
        assert exc.value.code == code
    else:
        assert asyncio.run(reg.fetch("kosis_list", {})).items == []


def test_easylaw_sends_key_in_service_key_header_not_in_url():
    _, request, query = _call("lifelaw_qna", {"txtQuery": "병역법"})
    assert request.url.host == "open.easylaw.go.kr"
    assert request.url.path == "/api/lifelawsearch/getMaskMAnswerLawNameList.do"
    assert request.headers["SERVICE-KEY"] == "EZKEY"
    assert "EZKEY" not in str(request.url) and query["txtQuery"] == "병역법" and query["type"] == "json"


def test_easylaw_requires_its_own_key_and_a_search_word():
    seen, transport = _capture(STD_OK)
    reg = _registry(transport, easylaw_api_key="")
    with pytest.raises(ServiceError) as exc:
        asyncio.run(reg.fetch("easylaw_search", {"kind": "group"}))
    assert exc.value.code == "API_KEY_MISSING"  # 예전처럼 키 없이 '공개 호출'하지 않음
    with pytest.raises(ServiceError) as exc:
        asyncio.run(_registry(transport).fetch("lifelaw_info", {}))
    assert exc.value.code == "PARAM_REQUIRED" and seen == []


def test_easylaw_keyword_result_is_flattened_by_category():
    body = {"response": {"header": {"resultCode": "00", "resultMsg": "OK"}, "body": {"totalCount": 3, "items": {"item": [{
        "SearchLifeAreaListCount": "2",
        "SearchLifeAreaListItems": {"SearchLifeAreaListItem": [{"csmTtl": "청소년"}, {"csmTtl": "학교"}]},
        "SearchAskNoticeListCount": "0", "SearchAskNoticeListItems": "",
        "SearchWebtoonListItems": {"SearchWebtoonListItem": {"webtoonTtl": "웹툰"}}}]}}}}
    result, request, query = _call("easylaw_search", {"txtQuery": "청소년", "chkClsno3": "3"}, body=body)
    assert request.url.path.endswith("getSearchAllKeywordList.do") and query["chkClsno3"] == "3"
    assert [(i["category"], i.get("csmTtl") or i.get("webtoonTtl")) for i in result.items] == [
        ("SearchLifeArea", "청소년"), ("SearchLifeArea", "학교"), ("SearchWebtoon", "웹툰")]


@pytest.mark.parametrize(
    ("params", "path", "expected"),
    [
        ({"kind": "jobs"}, "/cnet/front/openapi/jobs.json", {"apiKey": "CNKEY", "pageIndex": "1"}),
        ({"kind": "junior_jobs"}, "/cnet/front/openapi/juniorjobsinfo.json", {"apiKey": "CNKEY"}),
        ({"kind": "psych_tests"}, "/inspct/openapi/v2/tests", {"apikey": "CNKEY"}),  # inspct 는 소문자
        ({"kind": "edu_material"}, "/cnet/openapi/getOpenApi", {"svcCode": "COSE", "svcType": "api"}),
        ({"kind": "school"}, "/cnet/openapi/getOpenApi", {"svcCode": "SCHOOL", "gubun": "high_list"}),
        ({"kind": "major"}, "/cnet/openapi/getOpenApi", {"svcCode": "MAJOR", "gubun": "univ_list"}),
    ],
)
def test_careernet_requests_match_the_manual(params, path, expected):
    _, request, query = _call("careernet", params, body={"count": 0, "jobs": []})
    assert request.url.host == "www.career.go.kr" and request.url.path == path
    for key, value in expected.items():
        assert query[key] == value


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"SUCC_YN": "N", "ERROR_REASON": "인증키가 올바르지 않습니다."}, "UPSTREAM_AUTH"),
        ({"success": "N", "message": "apikey is invalid"}, "UPSTREAM_AUTH"),
        ({"result": {"content": {"code": "-1", "message": "인증키 오류"}}}, "UPSTREAM_AUTH"),
        ({"result": {"content": {"code": "-9", "message": "시스템 점검"}}}, "UPSTREAM_ERROR"),
    ],
)
def test_careernet_error_shapes_are_reported(body, code):
    _seen, transport = _capture(body)
    with pytest.raises(ServiceError) as exc:
        asyncio.run(_registry(transport).fetch("careernet", {"kind": "school"}))
    assert exc.value.code == code


def test_careernet_v2_nested_result_list_is_flattened():
    body = {"result": [[{"qno": 33, "name": "직업흥미검사(H)"}, {"qno": 34, "name": "직업흥미검사(H)"}]],
            "success": "Y", "message": ""}
    result, _, _ = _call("careernet", {"kind": "psych_tests"}, body=body)
    assert [i["qno"] for i in result.items] == [33, 34]


LAW_OK = ("<LawSearch><target>law</target><키워드>*</키워드><section>lawNm</section><totalCnt>5236</totalCnt>"
          "<page>1</page><numOfRows>1</numOfRows><resultCode>00</resultCode><resultMsg>success</resultMsg>"
          "<law id=\"1\"><법령일련번호>232157</법령일련번호><법령명한글><![CDATA[청소년 보호법]]></법령명한글></law></LawSearch>")


def test_law_root_level_result_is_parsed():
    result, _, _ = _call("law_search", {"query": "청소년보호법"}, body=LAW_OK)
    assert result.total == 5236 and result.items[0]["법령명한글"] == "청소년 보호법" and result.items[0]["kind"] == "law"


@pytest.mark.parametrize("code", ["02", "03"])
def test_law_03_is_an_auth_failure_not_empty_data(code):
    """활용가이드: 03 = '인증실패 : 인증키 파라메터를 확인해 주시기 바랍니다.' — 예전에는 0건 성공으로 숨었음."""
    xml = (f"<LawSearch><resultCode>{code}</resultCode><resultMsg>인증실패 : 인증키 파라메터를 확인해 주시기 바랍니다."
           "</resultMsg></LawSearch>")
    _seen, transport = _capture(xml, content_type="application/xml")
    with pytest.raises(ServiceError) as exc:
        asyncio.run(_registry(transport).fetch("law_search", {}))
    assert exc.value.code == "UPSTREAM_AUTH"


@pytest.mark.parametrize(
    ("code", "message", "kind"),
    [
        ("00", "NORMAL SERVICE.", "ok"),
        ("03", "NODATA_ERROR", "nodata"),
        ("03", "", "nodata"),                                   # 공공데이터포털 표준(메시지 없을 때)
        ("03", "인증키가 올바르지 않은 경우", "auth"),            # GW 개발가이드 예시
        ("02", "인증키가 파라미터에 존재하지 않는 경우", "auth"),
        ("04", "필수 요청변수(파라미터)가 누락된 경우", "param"),
        ("101", "인증실패 - Access Key가 제공되지 않았거나", "auth"),  # 육아정책연구소
        ("100", "", "auth"),
        ("10", "INVALID_REQUEST_PARAMETER_ERROR", "param"),
        ("22", "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR", "quota"),
        ("99", "UNKNOWN_ERROR", "error"),
    ],
)
def test_result_codes_are_read_together_with_messages(code, message, kind):
    assert classify_result(code, message) == kind


def test_kcps_101_in_json_header_is_an_auth_error():
    body = {"header": {"resultCode": "101", "resultMsg": "인증실패"}, "body": None}
    _seen, transport = _capture(body)
    with pytest.raises(ServiceError) as exc:
        asyncio.run(_registry(transport).fetch("kcps_survey", {"srvyId": "S01"}))
    assert exc.value.code == "UPSTREAM_AUTH"


@pytest.mark.parametrize(
    ("status", "text", "code"),
    [
        (401, "Unauthorized", "UPSTREAM_AUTH"),
        (403, "", "UPSTREAM_AUTH"),
        (429, "Too Many Requests", "UPSTREAM_QUOTA"),
        (400, "Bad Request", "UPSTREAM_PARAM"),
        (404, "", "UPSTREAM_HTTP"),
        (302, "", "UPSTREAM_HTTP"),
    ],
)
def test_http_status_codes_are_classified(status, text, code):
    _seen, transport = _capture(text, status=status, content_type="text/plain")
    with pytest.raises(ServiceError) as exc:
        asyncio.run(_registry(transport).fetch("youth_center", {}))
    assert exc.value.code == code and f"HTTP {status}" in exc.value.message


def test_html_page_instead_of_data_is_explained():
    _seen, transport = _capture("<!DOCTYPE html><html><body>서비스 점검 중</body></html>", content_type="text/html")
    with pytest.raises(ServiceError) as exc:
        asyncio.run(_registry(transport).fetch("careernet", {"kind": "jobs"}))
    assert exc.value.code == "UPSTREAM_FORMAT" and "웹페이지" in exc.value.message


def test_quoted_or_encoded_keys_in_env_are_cleaned():
    seen, transport = _capture({"count": 0, "jobs": []})
    asyncio.run(_registry(transport, careernet_api_key='"CN%2BKEY"').fetch("careernet", {"kind": "jobs"}))
    assert parse_qs(urlsplit(str(seen[0].url)).query)["apiKey"] == ["CN+KEY"]


# ── 육아정책연구소(B552655): 정상 응답 코드가 '0000' ─────────────────────
# 데이터 미리보기(공공데이터포털)의 실제 응답 예시 그대로입니다.
KCPS_SAMPLE = {"response": {"header": {"resultCode": "0000", "resultMsg": "OK"}, "body": {"items": {"item": [
    {"aiCrtYn": "N", "cbookSn": "KPS00001_2419", "ctgryCd": "slp", "ctgryNm": "수면", "cyclCd": 1,
     "lclsfCd": 3002, "qitemCd": "DCh08slp001", "qstnCn": "취침 전 수유를 마친 후 금방 잠이 든다",
     "rspdntCnt": 1778, "rspnsCd": 1, "rspnsNm": "전혀 그렇지 않다", "rspvl": 0.45, "srvyId": "KPS00001"},
    {"aiCrtYn": "N", "cbookSn": "KPS00001_2420", "ctgryCd": "slp", "ctgryNm": "수면", "cyclCd": 1,
     "lclsfCd": 3002, "qitemCd": "DCh08slp001", "qstnCn": "취침 전 수유를 마친 후 금방 잠이 든다",
     "rspdntCnt": 40303, "rspnsCd": 2, "rspnsNm": "거의 그렇지 않다", "rspvl": 10.25, "srvyId": "KPS00001"}]},
    "numOfRows": 10, "pageNo": 1, "totalCount": 30}}}
HEIGHT_SAMPLE = {"response": {"header": {"resultCode": "0000", "resultMsg": "OK"}, "body": {"items": {"item": [
    {"rspnscd": 1, "rspnsnm": "남", "rspvl": 68.67, "srvytpccd": 7002, "srvyyr": 2022},
    {"rspnscd": 2, "rspnsnm": "여", "rspvl": 67.54, "srvytpccd": 7003, "srvyyr": 2022},
    {"rspnscd": 1, "rspnsnm": "남", "rspvl": 83.35, "srvytpccd": 7002, "srvyyr": 2023},
    {"rspnscd": 2, "rspnsnm": "여", "rspvl": 82.22, "srvytpccd": 7003, "srvyyr": 2023}]},
    "numOfRows": 10, "pageNo": 1, "totalCount": 4}}}


@pytest.mark.parametrize("code", ["0000", "0", "00", "000", "00000"])
def test_all_zero_result_codes_are_success(code):
    """육아정책연구소 정상 코드 '0000'(resultMsg 'OK') — 예전에는 '기관 서버 오류'로 잘못 판정했음."""
    assert classify_result(code, "OK") == "ok"


def test_kcps_official_sample_response_is_data_not_an_error():
    result, _request, query = _call("kcps_survey", {"srvyId": "KPS00001", "lclsfCd": "3002", "ctgryCd": "slp"},
                                   body=KCPS_SAMPLE)
    assert result.total == 30 and len(result.items) == 2 and result.items[0]["srvyId"] == "KPS00001"
    assert query["srvyId"] == "KPS00001" and query["_type"] == "json"


def test_kececp_official_sample_response_is_data_not_an_error():
    result, request, _ = _call("kececp_stats", {"stat": "height"}, body=HEIGHT_SAMPLE)
    assert request.url.path.endswith("/heightStats")
    assert result.total == 4 and [i["rspnsnm"] for i in result.items] == ["남", "여", "남", "여"]
