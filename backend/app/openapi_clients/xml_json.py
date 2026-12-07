"""XML → JSON(dict) 변환기 — 공공 Open API 응답 정규화용.

보안(KISA Python 시큐어코딩 가이드 "부적절한 XML 외부 개체 참조"):
    표준 ``xml.etree`` 대신 ``defusedxml`` 을 사용해 외부 엔티티(XXE), 엔티티 폭탄(Billion Laughs),
    외부 DTD 참조를 모두 차단합니다.

변환 규칙:
    - 요소 → 키, 텍스트 → 값(숫자 문자열은 그대로 문자열 유지: 우편번호·코드의 앞자리 0 보존)
    - 같은 이름의 형제 요소가 2개 이상이면 리스트
    - 속성은 ``@속성명`` 키
"""

from __future__ import annotations

import logging
from typing import Any

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

logger = logging.getLogger(__name__)

MAX_XML_BYTES = 5 * 1024 * 1024


class XmlConversionError(ValueError):
    """XML 변환 실패."""


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _element_to_obj(elem: Any) -> Any:
    children = list(elem)
    attrs = {f"@{_strip_ns(k)}": v for k, v in elem.attrib.items()}
    text = (elem.text or "").strip()
    if not children:
        if attrs:
            return {**attrs, "#text": text} if text else attrs
        return text
    result: dict[str, Any] = dict(attrs)
    for child in children:
        key = _strip_ns(child.tag)
        value = _element_to_obj(child)
        if key in result:
            if not isinstance(result[key], list):
                result[key] = [result[key]]
            result[key].append(value)
        else:
            result[key] = value
    if text:
        result["#text"] = text
    return result


def xml_to_json(xml_text: str | bytes) -> dict[str, Any]:
    """XML 문자열을 안전하게 파싱해 dict 로 변환합니다.

    Args:
        xml_text: XML 문자열 또는 바이트.

    Returns:
        ``{루트태그: 내용}`` 형태의 dict.

    Raises:
        XmlConversionError: 크기 초과, 금지된 구문(DTD/엔티티), 문법 오류.
    """
    raw = xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text
    if len(raw) > MAX_XML_BYTES:
        raise XmlConversionError("XML 응답이 너무 큽니다.")
    try:
        root = SafeET.fromstring(raw, forbid_dtd=True, forbid_entities=True, forbid_external=True)
        return {_strip_ns(root.tag): _element_to_obj(root)}
    except DefusedXmlException as exc:
        logger.warning("위험한 XML 구문 차단: %s", type(exc).__name__)
        raise XmlConversionError("허용되지 않은 XML 구문(DTD/엔티티)이 포함되어 있습니다.") from exc
    except Exception as exc:
        raise XmlConversionError("XML 형식이 올바르지 않습니다.") from exc


def extract_items(data: dict[str, Any]) -> tuple[list[dict], int | None, str | None]:
    """공공데이터포털 표준 응답(response/header/body/items/item)에서 목록·총건수·결과코드를 꺼냅니다.

    JSON·XML 변환 결과 모두에 쓸 수 있도록 여러 형태를 허용합니다.

    Returns:
        (items, total_count, result_code)
    """
    node: Any = data.get("response", data)
    header = node.get("header", {}) if isinstance(node, dict) else {}
    body = node.get("body", node) if isinstance(node, dict) else {}
    result_code = header.get("resultCode") if isinstance(header, dict) else None
    items: Any = []
    total = None
    if isinstance(body, dict):
        total_raw = body.get("totalCount") or body.get("totalCnt")
        total = int(total_raw) if str(total_raw or "").isdigit() else None
        items = body.get("items", body.get("data", body.get("item", [])))
        if isinstance(items, dict):
            items = items.get("item", items)
    elif isinstance(body, list):
        items = body
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        items = []
    return [i for i in items if isinstance(i, dict)], total, result_code


# 공공데이터포털 게이트웨이 오류코드(공공데이터포털 '오픈API 에러코드 안내' 기준) → 해결 안내
GATEWAY_ERROR_HINTS: dict[str, str] = {
    "01": "게이트웨이 내부 오류입니다. 잠시 후 다시 호출하세요.",
    "04": "허용되지 않은 요청이거나 기관 응답 처리에 실패했습니다. 호출 URL(상세기능 경로)을 확인하세요.",
    "05": "기관 API 연결 실패 또는 응답 시간 초과입니다. 잠시 후 다시 호출하세요.",
    "10": "요청 파라미터 값·형식이 올바르지 않습니다. 활용명세의 파라미터를 확인하세요.",
    "11": "필수 요청 파라미터가 빠졌습니다. 활용명세의 필수 항목을 확인하세요.",
    "12": "요청한 오픈API 서비스가 없거나 폐기되었습니다. 호출 URL(상세기능 경로) 오타를 확인하세요.",
    "20": "이 API 의 이용 권한이 없습니다. 공공데이터포털에서 '이 API'를 활용신청했는지·승인됐는지 확인하세요.",
    "22": "일일 호출 허용량을 초과했습니다. 내일 다시 호출하거나 트래픽 증설을 신청하세요.",
    "23": "초당 호출 허용량을 초과했습니다. 잠시 후 다시 호출하세요.",
    "29": "차단된 IP 에서 호출했습니다. 활용지원센터에 문의하세요.",
    "30": "등록되지 않은 인증키입니다. 키 값(Decoding 키 권장)과 이 API 활용신청 완료 여부를 확인하세요. "
          "신청 직후에는 반영까지 시간이 걸릴 수 있습니다.",
    "31": "인증키 사용 기한이 만료되었습니다. 공공데이터포털에서 이용 기간을 연장하세요.",
    "32": "등록되지 않은 IP 입니다. 활용신청에 등록한 IP 를 확인하세요.",
    "99": "알 수 없는 오류입니다.",
}
AUTH_ERROR_CODES = {"20", "30", "31", "32"}

# ── 제공기관 결과코드 판별 ─────────────────────────────────────────────
# 결과코드의 '숫자 뜻'은 기관마다 다릅니다. 예) 공공데이터포털 표준: 03=NODATA,
# 국가법령정보(GW) 활용가이드: 02·03=인증실패, 공공데이터포털 GW 개발가이드 예시: 02·03=인증키 오류,
# 육아정책연구소: 100=접근금지·101=인증실패. 그래서 코드만으로 판단하지 않고 메시지를 먼저 읽습니다.
SUCCESS_CODES = {"0", "00", "000", "200", "INFO-000", "NORMAL_CODE"}
AUTH_CODES = {"100", "101", "401", "403"}
QUOTA_CODES = {"22", "23", "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR"}
PARAM_CODES = {"10", "11", "INVALID_REQUEST_PARAMETER_ERROR", "NO_MANDATORY_REQUEST_PARAMETERS_ERROR"}
_AUTH_WORDS = ("인증", "SERVICE_KEY", "SERVICEKEY", "SERVICE KEY", "SERVICE-KEY", "ACCESS KEY", "ACCESSKEY", "API KEY",
               "APIKEY", "AUTHENTICAT", "AUTHORIZ", "UNAUTHORIZED", "FORBIDDEN", "접근금지", "접근 금지", "접근 권한", "권한이 없",
               "NOT_REGISTERED", "NOT REGISTERED", "UNREGISTERED", "EXPIRED", "기간만료", "기간 만료", "등록되지 않은 키",
               "ACCESS_DENIED", "ACCESS DENIED")
_NODATA_WORDS = ("NODATA", "NO_DATA", "NO DATA", "데이터없", "데이터 없", "결과없", "결과 없", "결과가 없", "자료가 없",
                 "조회결과 없", "조회된 데이터가 없")
_QUOTA_WORDS = ("LIMITED", "EXCEED", "초과", "호출가능", "호출 가능", "TOO MANY")
_PARAM_WORDS = ("PARAM", "파라미터", "파라메터", "요청변수", "요청 변수", "필수", "INVALID", "잘못된", "MANDATORY")

ResultKind = str  # "ok" | "nodata" | "auth" | "param" | "quota" | "error"


def classify_result(code: Any, message: Any = "") -> ResultKind:
    """제공기관 결과코드·메시지를 종류로 나눕니다.

    판단 순서: 성공 코드 → 메시지(인증 > 데이터 없음 > 한도 > 요청변수) → 코드 표 → 그 밖은 오류.
    메시지에 '인증'이 들어 있으면 코드가 03 이어도 '데이터 없음'이 아니라 인증 오류로 봅니다
    (국가법령정보 GW 의 03 = '인증실패 : 인증키 파라메터를 확인해 주시기 바랍니다.').

    Args:
        code: resultCode(없으면 None).
        message: resultMsg 등 기관 메시지.

    Returns:
        "ok" | "nodata" | "auth" | "param" | "quota" | "error"
    """
    text = str(code if code is not None else "").strip().upper()
    msg = str(message or "").upper()
    # '0'·'00'·'000'·'0000'(육아정책연구소 B552655 정상 응답: resultCode "0000", resultMsg "OK")처럼 0 으로만 된 코드는 정상
    if text in SUCCESS_CODES or (text and not text.strip("0")) or (not text and not msg):
        return "ok"
    if any(word in msg for word in _AUTH_WORDS):
        return "auth"
    if any(word in msg for word in _NODATA_WORDS):
        return "nodata"
    if any(word in msg for word in _QUOTA_WORDS):
        return "quota"
    if any(word in msg for word in _PARAM_WORDS):
        return "param"
    if text in AUTH_CODES:
        return "auth"
    if text in QUOTA_CODES:
        return "quota"
    if text in PARAM_CODES:
        return "param"
    if text in {"03", "3"}:  # 공공데이터포털 표준의 NODATA_ERROR(메시지가 비어 있을 때만)
        return "nodata"
    return "error"


def looks_like_html(body: bytes) -> bool:
    """응답이 JSON·XML 이 아니라 HTML 페이지인지(점검 안내·로그인·오류 페이지 등)."""
    head = body[:200].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<script"))


def gateway_error(data: Any) -> tuple[str, str] | None:
    """공공데이터포털 게이트웨이가 보낸 오류(OpenAPI_ServiceResponse/cmmMsgHeader)를 찾습니다.

    이 형식은 표준 응답(response/header/body)과 달라서 그냥 두면 '결과 0건 성공'처럼 보입니다.
    인증키가 틀리거나 활용신청이 안 된 경우가 대부분 이 형식으로 옵니다.

    Returns:
        (오류코드, 오류이름) 또는 None.
    """
    try:
        if not isinstance(data, dict):
            return None
        node = data.get("OpenAPI_ServiceResponse", data)
        header = node.get("cmmMsgHeader") if isinstance(node, dict) else None
        if not isinstance(header, dict):
            return None
        code = str(header.get("returnReasonCode") or "99").strip().zfill(2)
        name = str(header.get("returnAuthMsg") or header.get("errMsg") or "").strip()
        return code, name
    except Exception:
        logger.debug("게이트웨이 오류 판별 실패", exc_info=True)
        return None


def result_header(data: Any) -> tuple[Any, str]:
    """응답에서 (resultCode, resultMsg)를 찾습니다.

    지원 형태: response/header(공공데이터포털 표준), header(육아정책연구소·청소년 API JSON),
    루트 바로 아래 resultCode(국가법령정보 GW 의 <LawSearch>), 루트가 한 겹 더 있는 XML 변환 결과.
    """
    try:
        if not isinstance(data, dict):
            return None, ""
        candidates: list[Any] = [data, data.get("response")]
        if len(data) == 1:  # XML 변환 결과 {루트태그: {...}}
            only = next(iter(data.values()))
            candidates += [only, only.get("response") if isinstance(only, dict) else None]
        for node in candidates:
            if not isinstance(node, dict):
                continue
            header = node.get("header")
            for holder in (header, node):
                if isinstance(holder, dict) and ("resultCode" in holder or "resultMsg" in holder):
                    return holder.get("resultCode"), str(holder.get("resultMsg") or "")
        return None, ""
    except Exception:
        logger.debug("결과 헤더 판별 실패", exc_info=True)
        return None, ""

