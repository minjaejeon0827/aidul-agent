"""공공 Open API 18종 카탈로그 — 서비스 이름·기관·묶음·쓰는 곳·중복 키·저장 정책·하루 상한.

화면의 '참고' 카드와 「공공 데이터」 탭은 여기 적힌 **Open API 서비스 이름**을 그대로 출처로 보여 줍니다.
번호(number)는 사용자 Open API 목록 번호와 같습니다(12·13 은 data.go.kr 게이트웨이 서비스가 끝나
생활법령 공동활용센터 같은 기능 엔드포인트로 대신 부릅니다 — clients.py 참고).

설계:
    - 코드 대신 데이터(표)로 정책을 둡니다. 새 Open API 를 붙일 때 이 표에 한 줄을 더하고
      ``docs/templates/PUBLIC_DATA_SOURCE_REVIEW_TEMPLATE.md`` 로 이용 조건·저장 정책을 기록합니다.
    - 저장 정책(Strategy): ``store_policy()`` 가 호출자·소스·종류(kind)를 보고 저장 여부를 정합니다.
      연동 점검(시험값)은 저장하지 않고, 개인 상담글이 들어 있는 커리어넷 '진로 상담 사례'도 저장하지 않습니다
      (제안서: 개인 상담글을 수집하지 않음).
    - 중복 키(Strategy): ``item_key()`` 가 기관 고유 키(CONF_ID·EA_ISBN 등)를 쓰고, 없으면 내용 해시를 씁니다.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal

logger = logging.getLogger(__name__)

Caller = Literal["integration", "proxy", "agent", "reference", "crawler", "warmup"]
CALLERS: dict[str, str] = {
    "integration": "연동 점검",
    "proxy": "Open API 프록시(로그인 사용자)",
    "agent": "AI 에이전트·도구(MCP, 서비스 키)",
    "reference": "화면 '참고'(오늘의 문장·그림 놀이)",
    "crawler": "웹크롤러 자동 발견",
    "warmup": "예열 명령(python -m app.public_data.warmup)",
}

# 파이 차트 조각 = 4개 묶음(검증된 4색을 그대로 씀 — 18개 색은 서로 구분되지 않음)
GROUPS: dict[str, str] = {
    "youth": "청소년·아동 통계·상담",
    "life": "진로·생활법령",
    "books": "저작권·도서",
    "speech": "국회·외교부 연설",
}

MAX_FIELD_CHARS = 20_000  # 항목 한 칸(외교부 연설 본문 등) 최대 글자
MAX_PAYLOAD_BYTES = 60_000  # 항목 하나 JSON 최대 크기(넘으면 긴 칸부터 줄임)


@dataclass(frozen=True)
class SourceInfo:
    """Open API 한 개의 정보.

    Attributes:
        source: 내부 이름(app/openapi_clients 의 source).
        number: 사용자 목록 번호(1~18).
        service: Open API 서비스 이름(화면 '출처'에 그대로 표시).
        provider: 제공 기관.
        group: 파이 차트 묶음(GROUPS).
        usage: 어디에 쓰는지(화면·문서 한 줄).
        key_fields: 기관 고유 키 후보(앞에서부터, 여러 개면 이어 붙임 — '+' 로 묶은 것은 함께 씀).
        title_fields: 제목으로 보여 줄 칸 후보.
        url_fields: 원문 링크 칸 후보(https 만 씀).
        query_ttl_hours: 같은 요청을 DB 에 저장된 결과로 대신하는 시간('참고'·예열만).
        daily_limit: 하루 호출 상한(기관 한도보다 낮은 보호선, PUBLIC_DATA_DAILY_LIMITS 로 바꿈).
        no_store_kinds: 저장하지 않는 종류(kind 파라미터).
    """

    source: str
    number: int
    service: str
    provider: str
    group: str
    usage: str
    key_fields: tuple[str, ...] = ()
    title_fields: tuple[str, ...] = ()
    url_fields: tuple[str, ...] = ()
    query_ttl_hours: int = 24
    daily_limit: int = 1000
    no_store_kinds: frozenset[str] = field(default_factory=frozenset)


# 제목 후보(소스별 후보가 없을 때 공통으로 찾는 순서)
COMMON_TITLE_FIELDS = ("TITLE", "title", "name", "csmTtl", "job_nm", "jobNm", "job", "cnterNm", "법령명한글", "TBL_NM",
                       "LIST_NM", "writingName", "workName", "titleKor", "webtoonTtl", "qstnTtl", "speechTitle")
URL_HINT = re.compile(r"(url|link|hmpg|homepage|file)", re.IGNORECASE)

SOURCES: dict[str, SourceInfo] = {s.source: s for s in (
    SourceInfo("kosis_list", 1, "KOSIS 공유서비스", "통계청", "youth",
               "통계 목록 — 「공공 데이터」 탭에서만 봄(학생 화면에 통계를 진단처럼 보이지 않게)",
               ("LIST_ID", "TBL_ID"), ("LIST_NM", "TBL_NM"), daily_limit=1000),
    SourceInfo("kcps_survey", 2, "육아정책연구소_한국 아동 패널 설문 응답 데이터 제공", "육아정책연구소", "youth",
               "연구용 설문 응답 — 「공공 데이터」 탭에서만 봄(아이 그림 해석에 쓰지 않음)"),
    SourceInfo("kececp_stats", 3, "육아정책연구소_한국영유아교육·보육패널조사 주요 통계", "육아정책연구소", "youth",
               "영유아 패널 통계 — 「공공 데이터」 탭에서만 봄(발달 평가에 쓰지 않음)"),
    SourceInfo("youth_mental", 4, "성평등가족부_청소년 상담 청소년상태별 정신건강 문제 현황 정보 서비스", "성평등가족부",
               "youth", "상담 현황 통계 — 「공공 데이터」 탭에서만 봄(학생 화면에 진단처럼 보이지 않게)"),
    SourceInfo("youth_goal", 5, "성평등가족부_청소년 상담 청소년상태별 학업 및 진로 문제 현황 정보 서비스", "성평등가족부",
               "youth", "상담 현황 통계 — 「공공 데이터」 탭에서만 봄"),
    SourceInfo("youth_center", 6, "성평등가족부_청소년상담복지센터", "성평등가족부", "youth",
               "오늘의 문장 — 위기·도움 요청일 때 '참고: 가까운 청소년상담복지센터'(지역을 고르면 보여 줌)",
               ("cnterNm+ctpvNm+sggNm",), ("cnterNm", "instNm", "fcltyNm"), query_ttl_hours=24 * 7),
    SourceInfo("youth1388", 7, "한국청소년상담복지개발원_청소년1388 게시판 및 댓글상담 이용자 문제상태 현황",
               "한국청소년상담복지개발원", "youth", "상담 이용 통계 — 「공공 데이터」 탭에서만 봄"),
    SourceInfo("copyright_expired", 8, "한국저작권위원회_공유(만료)저작물 서비스_GW", "한국저작권위원회", "books",
               "오늘의 문장 — 문장 작가가 저작권 만료 목록에 있는지 '참고' · 웹크롤러 — 국내 저작권 만료 판정 근거",
               ("icnNo", "wrtgNo", "regNo"), ("writingName", "workName", "titleKor", "title"), query_ttl_hours=24 * 30),
    SourceInfo("careernet", 9, "한국직업능력연구원_커리어넷 직업정보", "한국직업능력연구원", "life",
               "오늘의 문장 — 진로 고민이면 '참고: 진로심리검사' · 무슨 그림일까? — 직업 그림이면 '참고: 주니어 직업정보'",
               ("qno", "job_cd", "jobCd", "seq", "SEQ"), ("name", "job_nm", "jobNm", "job", "title", "TITLE"),
               query_ttl_hours=24 * 7, no_store_kinds=frozenset({"counsel"})),
    SourceInfo("law_search", 10, "법제처 국가법령정보 공유서비스", "법제처", "life",
               "법령 목록 — 프록시·AI 에이전트용, 「공공 데이터」 탭에서 봄", ("법령일련번호", "법령ID", "id"),
               ("법령명한글", "법령명")),
    SourceInfo("easylaw_search", 11, "법제처_생활법령검색조회 서비스", "법제처", "life",
               "오늘의 문장 — 괴롭힘·학교폭력 맥락이면 '참고: 생활법령 정보'", (), ("csmTtl", "qstnTtl", "webtoonTtl"),
               query_ttl_hours=24 * 7),
    SourceInfo("lifelaw_qna", 12, "법제처_생활법령검색조회 서비스(백문백답 법령명 검색)", "법제처", "life",
               "백문백답 — 프록시·AI 에이전트용(옛 생활법령 백문백답 GW 는 서비스 종료)"),
    SourceInfo("lifelaw_info", 13, "법제처_생활법령검색조회 서비스(분류검색 목록)", "법제처", "life",
               "분류검색 — 프록시·AI 에이전트용(옛 생활법령 정보조회 GW 는 서비스 종료)"),
    SourceInfo("nl_isbn", 14, "국립중앙도서관 ISBN 서지정보 API", "국립중앙도서관", "books",
               "오늘의 문장 — 문장이 나온 책의 서지정보 '참고' · 웹크롤러 — 출판사 소개 원출처 확인",
               ("EA_ISBN", "SET_ISBN"), ("TITLE",), ("PUBLISHER_URL",), query_ttl_hours=24 * 30),
    SourceInfo("assembly_guest", 15, "국회 국회사무처_외빈연설 포함 회의록", "국회사무처", "speech",
               "웹크롤러 — 공개 연설 문장 후보(회의록 PDF) · 오늘의 문장 — 연설 출처 원문 기록 '참고'",
               ("CONF_ID",), (), ("DOWN_URL",), daily_limit=10000),
    SourceInfo("mofa_speech", 16, "외교부_연설문", "외교부", "speech",
               "웹크롤러 — 공개 연설 문장 후보(본문) · 오늘의 문장 — 연설 출처 원문 기록 '참고'",
               ("title+updt_date",), ("title",), ("file_url",)),
    SourceInfo("assembly_inaugural", 17, "국회 국회사무처_대통령취임연설 포함 회의록", "국회사무처", "speech",
               "웹크롤러 — 공개 연설 문장 후보(회의록 PDF) · 오늘의 문장 — 연설 출처 원문 기록 '참고'",
               ("CONF_ID",), (), ("DOWN_URL",), daily_limit=10000),
    SourceInfo("assembly_policy", 18, "국회 국회사무처_대통령시정연설 포함 회의록", "국회사무처", "speech",
               "웹크롤러 — 공개 연설 문장 후보(회의록 PDF) · 오늘의 문장 — 연설 출처 원문 기록 '참고'",
               ("CONF_ID",), (), ("DOWN_URL",), daily_limit=10000),
)}

SOURCE_ORDER: tuple[str, ...] = tuple(sorted(SOURCES, key=lambda s: SOURCES[s].number))
SAFE_URL = re.compile(r"^https://[A-Za-z0-9.-]+(/[^\s<>\"']*)?$")
TAG = re.compile(r"<[^>]{0,200}>")


def info(source: str) -> SourceInfo:
    """소스 정보(모르는 소스는 이름만 채운 기본값)."""
    return SOURCES.get(source) or SourceInfo(source, 0, source, "", "youth", "")


def dataset_of(source: str, params: dict[str, Any] | None) -> str:
    """같은 소스라도 종류(kind)가 다르면 모양이 달라 다른 데이터셋으로 셉니다(예: careernet:junior_jobs)."""
    kind = str((params or {}).get("kind") or "").strip()
    return f"{source}:{kind}"[:48] if kind else source


def store_policy(source: str, params: dict[str, Any] | None, caller: str) -> bool:
    """이 응답 항목을 저장할지(전략).

    - 연동 점검(integration): 시험값 응답이라 저장하지 않음(호출 기록만).
    - no_store_kinds: 개인 상담글이 든 종류(커리어넷 진로 상담 사례)는 저장하지 않음.
    """
    if caller == "integration":
        return False
    kind = str((params or {}).get("kind") or "")
    return kind not in info(source).no_store_kinds


def daily_limits(override_json: str = "") -> dict[str, int]:
    """소스별 하루 상한(기본표 + PUBLIC_DATA_DAILY_LIMITS JSON 덮어쓰기). 0 이하는 상한 없음."""
    limits = {s: i.daily_limit for s, i in SOURCES.items()}
    if override_json.strip():
        try:
            data = json.loads(override_json)
            if isinstance(data, dict):
                limits.update({str(k): int(v) for k, v in data.items() if str(v).lstrip("-").isdigit()})
        except (ValueError, TypeError):
            logger.error("PUBLIC_DATA_DAILY_LIMITS JSON 형식 오류 — 기본표를 씁니다.")
    return limits


# ── 항목 다루기 ────────────────────────────────────────────────
def canonical_json(item: dict[str, Any]) -> str:
    """키 정렬·공백 정리한 JSON(내용 해시의 기준)."""
    return json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def content_hash(item: dict[str, Any]) -> str:
    """내용 해시(SHA1 40자) — 같은 키에 내용이 같으면 '중복', 다르면 '바뀜'."""
    return hashlib.sha1(canonical_json(item).encode("utf-8"), usedforsecurity=False).hexdigest()


def _text(value: Any) -> str:
    """칸 값 → 한 줄 글자(태그·공백 정리)."""
    if value is None or isinstance(value, (dict, list)):
        return ""
    return re.sub(r"\s+", " ", TAG.sub(" ", str(value))).strip()


def item_key(source: str, item: dict[str, Any]) -> str:
    """기관 고유 키(있으면) 또는 'h:' + 내용 해시. 최대 191자(UNIQUE 인덱스 길이)."""
    for spec in info(source).key_fields:
        parts = [_text(item.get(name)) for name in spec.split("+")]
        if parts[0]:  # 첫 칸(고유 키·제목)이 있어야 키로 씀. 나머지 칸은 있으면 덧붙임
            key = "|".join(p for p in parts if p)
            return key if len(key) <= 180 else "k:" + hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()
    return "h:" + content_hash(item)


def safe_url(value: Any) -> str | None:
    """https 주소만(javascript:·http: 차단)."""
    text = _text(value)
    return text if SAFE_URL.match(text) else None


# 정규화 단계가 덧붙인 칸(사람이 읽을 값이 아님) — 제목·부제 후보에서 뺍니다(E2E 2차 F-03).
INTERNAL_FIELDS = frozenset({"category"})
# 생활법령 키워드통합검색 묶음 이름 → 사람이 읽는 이름(제목 칸이 없는 묶음의 제목 앞머리)
EASYLAW_GROUPS = {"SearchLifeArea": "생활법령 분야", "SearchAskNotice": "묻고 답하기", "SearchWebtoon": "생활법령 웹툰",
                  "SearchCardNews": "생활법령 카드뉴스", "MaskMAnswerLawName": "백문백답 관련 법령",
                  "SearchHundredQna": "백문백답", "SearchLaw": "관련 법령"}
# 법원·헌법재판소 판례 제목(학생에게는 신고·상담 안내가 먼저 — E2E 3차 참고 관찰)
COURT_CASE = re.compile(r"전원재판부|재판관|대법원|고등법원|지방법원|(판결|결정)(문|$)|\d{2,4}\s?(헌[가-힣]|[다도두누나가]합?|구합|고[단합])\s?\d+")
PHONE_HINT = re.compile(r"tel|phone|전화", re.IGNORECASE)
ADDRESS_HINT = re.compile(r"addr|주소", re.IGNORECASE)


def needs_new_title(title: Any, subtitle: Any) -> bool:
    """예전에 저장한 제목·부제에 생활법령 내부 묶음 이름(MaskMAnswerLawName 등)이 남아 있는지(E2E 3차 F-03)."""
    return any(name in f"{_text(title)} {_text(subtitle)}" for name in EASYLAW_GROUPS)


def has_title(source: str, item: dict[str, Any]) -> bool:
    """소스별 제목 칸·공통 제목 칸 중 하나에 글자가 있는지(참고 카드에 보여 줄 만한 항목인지)."""
    meta = info(source)
    return any(_text(item.get(name)) for name in (*meta.title_fields, *COMMON_TITLE_FIELDS))


def describe(source: str, item: dict[str, Any]) -> tuple[str, str, str | None]:
    """(제목, 부제, 원문 링크) — 게시판·참고 카드에 쓰는 사람이 읽는 요약.

    소스별 칸 이름을 알면 그 칸을, 모르면 공통 후보·첫 번째 짧은 글자 칸을 씁니다(응답 칸 이름이 바뀌어도 깨지지 않게).
    정규화가 덧붙인 내부 칸(category)은 제목·부제로 쓰지 않고, 생활법령 묶음 이름은 사람이 읽는 이름으로 바꿉니다.
    """
    meta = info(source)
    title = ""
    if source.startswith("assembly_"):
        title = " ".join(p for p in (_text(item.get("ERACO")), _text(item.get("SESS")), _text(item.get("DGR")),
                                     _text(item.get("CMIT_NM")) or _text(item.get("CONF_KND"))) if p)
    for name in (*meta.title_fields, *COMMON_TITLE_FIELDS):
        if title:
            break
        title = _text(item.get(name))
    group_label = EASYLAW_GROUPS.get(_text(item.get("category")), "") if source == "easylaw_search" else ""
    if not title:
        first = next((t for k, t in ((k, _text(v)) for k, v in item.items() if k not in INTERNAL_FIELDS)
                      if 1 < len(t) <= 80), "")
        title = (f"{group_label} · {first}" if group_label and first else group_label or first) or "(제목 없음)"
    sub_parts: list[str] = []
    if source == "youth_center":
        # E2E 2차 F-12: 센터 목록에 전화번호가 없었음(짧은 칸 3개만 골라 시·도·시군구가 자리를 차지) → 주소·전화 먼저
        phone = next((_text(v) for k, v in item.items() if PHONE_HINT.search(str(k)) and _text(v)), "")
        address = next((_text(v) for k, v in item.items() if ADDRESS_HINT.search(str(k)) and _text(v)), "")
        sub_parts = [address or " ".join(p for p in (_text(item.get("ctpvNm")), _text(item.get("sggNm"))) if p),
                     f"전화 {phone}" if phone else ""]
    elif source == "nl_isbn":
        sub_parts = [_text(item.get("AUTHOR")), _text(item.get("PUBLISHER")),
                     f"ISBN {_text(item.get('EA_ISBN'))}" if _text(item.get("EA_ISBN")) else ""]
    elif source.startswith("assembly_"):
        sub_parts = [_text(item.get("CONF_DT")), _text(item.get("CONF_KND"))]
    elif source == "mofa_speech":
        sub_parts = [_text(item.get("speecher")), _text(item.get("updt_date"))]
    else:
        # 기관 키(일련번호 등)와 숫자뿐인 칸은 사람이 읽을 요약이 아니라서 뺌
        key_names = {name for spec in meta.key_fields for name in spec.split("+") if "+" not in spec}
        for key, value in item.items():
            text = _text(value)
            if (text and text != title and len(text) <= 60 and not URL_HINT.search(key) and key not in key_names
                    and key not in INTERNAL_FIELDS and not text.isdigit() and len(sub_parts) < 3):
                sub_parts.append(text)
    url = None
    for name in meta.url_fields:
        url = safe_url(item.get(name))
        if url:
            break
    if url is None:
        url = next((u for k, v in item.items() if URL_HINT.search(k) and (u := safe_url(v))), None)
    return title[:300], " · ".join(p for p in sub_parts if p)[:300], url


def trim_payload(item: dict[str, Any], api_key: str = "") -> tuple[dict[str, Any], bool]:
    """저장용 항목: 인증키 가림 · 칸 길이 제한 · 전체 크기 제한. (항목, 줄였는지)."""
    truncated = False
    out: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, str):
            if api_key and len(api_key) >= 6 and api_key in value:
                value = value.replace(api_key, "***")
            if len(value) > MAX_FIELD_CHARS:
                value, truncated = value[:MAX_FIELD_CHARS], True
        out[str(key)[:64]] = value
    size = len(canonical_json(out).encode("utf-8"))
    if size > MAX_PAYLOAD_BYTES:
        # 가장 긴 글자 칸부터 줄임
        for key in sorted((k for k, v in out.items() if isinstance(v, str)), key=lambda k: -len(out[k])):
            over = len(canonical_json(out).encode("utf-8")) - MAX_PAYLOAD_BYTES
            if over <= 0:
                break
            keep = max(0, len(out[key]) - over // 2 - 100)
            out[key], truncated = out[key][:keep], True
    return out, truncated


def catalog_rows(configured: dict[str, bool] | None = None) -> list[dict[str, Any]]:
    """화면·API 용 목록(번호 순)."""
    rows = []
    for source in SOURCE_ORDER:
        s = SOURCES[source]
        rows.append({"source": source, "number": s.number, "service": s.service, "provider": s.provider,
                     "group": s.group, "group_label": GROUPS[s.group], "usage": s.usage,
                     "daily_limit": s.daily_limit, "configured": (configured or {}).get(source)})
    return rows
