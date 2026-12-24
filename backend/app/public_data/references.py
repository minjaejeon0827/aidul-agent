"""'참고' 규칙 — 오늘의 문장·무슨 그림일까? 화면에 공공 데이터를 어떻게 붙일지(데이터처럼 선언).

원칙(제안서·PLG 기준):
    1. 추천 결과는 바꾸지 않습니다. '참고'는 추천 카드 아래에 따로 붙는 정보이고, 실패해도 추천은 그대로입니다.
    2. 학생·아이가 쓴 글은 외부 Open API 로 보내지 않습니다. 외부로 나가는 값은 고정 검색어(예: '학교폭력'),
       고른 지역 이름, 문장의 작가·작품명(DB 원문)뿐입니다. 그림 놀이 정답 단어는 서버 안에 저장된 목록과만 비교합니다.
    3. 통계(1~5·7번)는 학생 화면에 보여 주지 않습니다(진단·낙인처럼 보일 수 있음) — 「공공 데이터」 탭에서만 봅니다.
    4. 그림 놀이에서 그림 실력·심리·발달 해석에 공공 데이터를 쓰지 않습니다(아동 패널 통계 미사용).
    5. 카드마다 '참고'와 Open API 서비스 이름·기관·기준 시각·이용 조건을 반드시 보여 줍니다.

디자인 패턴:
    - 인터프리터(Interpreter)식 규칙 표: ``RULES`` 가 (조건 → 카드) 를 데이터로 선언합니다(rag/context.py 의 Rule 과 같은 방식).
    - 전략(Strategy): 카드마다 고르는 함수(selector)가 응답 항목에서 보여 줄 것을 고릅니다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from app.public_data import catalog

# 17개 시·도(짧은 이름 → 정식 이름). API 가 어느 쪽을 받든 되도록 짧은 이름 → 정식 이름 순으로 시도합니다.
REGIONS: dict[str, str] = {
    "서울": "서울특별시", "부산": "부산광역시", "대구": "대구광역시", "인천": "인천광역시", "광주": "광주광역시",
    "대전": "대전광역시", "울산": "울산광역시", "세종": "세종특별자치시", "경기": "경기도", "강원": "강원특별자치도",
    "충북": "충청북도", "충남": "충청남도", "전북": "전북특별자치도", "전남": "전라남도", "경북": "경상북도",
    "경남": "경상남도", "제주": "제주특별자치도",
}
BULLYING_QUERY = "학교폭력"  # 고정 검색어(학생 글을 보내지 않음)
PROVENANCE_TYPES = {"시", "소설", "동화", "그림책", "에세이", "일기", "편지", "수필", "희곡"}


@dataclass
class RefPlan:
    """카드 한 장의 계획(무엇을 어디서 어떻게 고를지)."""

    key: str
    title: str
    description: str
    source: str
    params: dict[str, str] = field(default_factory=dict)
    query_ttl: timedelta = timedelta(hours=24)
    select: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] = lambda items: items[:3]
    local_only: bool = False  # True 면 외부 호출 없이 저장된 항목만(원문 기록·그림 놀이 맞추기)
    match_url: str | None = None  # 원문 기록: 문장 출처 주소
    tokens: tuple[str, ...] = ()  # 그림 놀이: 서버 안에서만 비교할 단어
    finder: bool = False  # 지역을 골라야 하는 카드(청소년상담복지센터)


def norm(text: Any) -> str:
    """비교용: NFKC·공백 제거·소문자."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).lower()


def clean_title(title: str) -> str:
    """작품명에서 『』「」<> 와 '일부' 같은 꼬리를 뗍니다(ISBN 검색어)."""
    text = re.sub(r"[『』「」《》〈〉<>\"']", " ", title or "")
    text = re.sub(r"\(.*?\)|일부|중에서|발췌", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:60]


def _by_author(author: str) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    """저자 이름이 들어 있는 항목만(같은 제목의 다른 책 제외)."""
    want = norm(author)

    def pick(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [i for i in items if want and any(want in norm(v) for v in i.values() if isinstance(v, str))][:2]

    return pick


def _guidance_first(source: str, limit: int = 3) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    """제목이 있는 항목 중 안내 글을 먼저, 판례·결정문은 안내 글이 하나도 없을 때만 보여 줍니다."""

    def pick(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        titled = [i for i in items if catalog.has_title(source, i)]
        guides = [i for i in titled if not catalog.COURT_CASE.search(catalog.describe(source, i)[0])]
        return (guides or titled)[:limit]

    return pick


def _unique(source: str, limit: int = 3) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    """제목이 같은 항목은 하나만(E2E 2차 F-12 — 같은 검사가 두 번 보였음)."""

    def pick(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            title = norm(catalog.describe(source, item)[0])
            if title and title not in seen:
                seen.add(title)
                out.append(item)
            if len(out) >= limit:
                break
        return out

    return pick


def match_tokens(items: list[dict[str, Any]], tokens: tuple[str, ...], source: str, limit: int = 3) -> list[dict[str, Any]]:
    """그림 놀이: 정답·추측 단어와 이름이 맞는 항목(같은 이름 → 포함 순). 서버 안에서만 비교합니다."""
    exact, partial = [], []
    wanted = [norm(t) for t in tokens if len(norm(t)) >= 2]
    seen: set[str] = set()
    for item in items:
        title = norm(catalog.describe(source, item)[0])
        if not title or title == "(제목없음)" or title in seen:
            continue
        seen.add(title)
        if any(title == w for w in wanted):
            exact.append(item)
        elif any(w in title or (len(title) >= 2 and title in w) for w in wanted):
            partial.append(item)
    return (exact + partial)[:limit]


def plans_for_recommendation(record: dict[str, Any], quote: Any, signals: Any) -> list[RefPlan]:
    """오늘의 문장 '참고' 계획.

    Args:
        record: 저장된 추천(status·matched_topics·matched_messages).
        quote: 추천된 문구(Quote) — status ok 일 때만.
        signals: 저장된 마스킹 요약을 다시 읽은 맥락 신호(rag.context.ContextSignals).
    """
    plans: list[RefPlan] = []
    if record.get("status") == "blocked":
        return plans
    topics = set(record.get("matched_topics") or [])
    messages = set(record.get("matched_messages") or [])
    cautions = set(getattr(signals, "caution_flags", []) or [])
    crisis = set(getattr(signals, "crisis", []) or [])
    modes = set(getattr(signals, "modes", []) or [])
    # 1) 도움 연결: 위기 신호·도움 요청·외로움 → 가까운 청소년상담복지센터(지역은 화면에서 고름)
    if crisis or "HELP" in modes or "HELP" in messages or "LONELY" in modes:
        # E2E 2차 F-10: '위 전화(1388 등)'라고 했지만 위기 화면이 아니면 위에 전화번호가 없었음 → 번호를 문장 안에 직접
        plans.append(RefPlan("youth_center", "가까운 청소년상담복지센터",
                             "지역을 고르면 그 지역 센터와 전화번호를 보여 드려요. 청소년상담 1388(휴대전화는 지역번호+1388)은 "
                             "24시간 전화·문자로 이야기를 들어 줘요.",
                             "youth_center", finder=True, local_only=True))
    # 2) 괴롭힘·학교폭력 맥락 → 생활법령(고정 검색어)
    if "BULLYING" in cautions or "SCHOOL_VIOLENCE" in crisis:
        # E2E 2차 F-03: 키워드통합검색 결과 중 '백문백답 법령명' 묶음은 제목 칸이 없어 분류 이름(MaskMAnswerLawName)이
        # 제목으로 보였음 → 사람이 읽을 제목이 있는 항목만(생활법령 분야·묻고 답하기·웹툰 등)
        # E2E 3차 참고 관찰: 첫 항목이 헌법재판소 결정문이었음 → 안내 글 먼저
        plans.append(RefPlan("bullying_law", "학교폭력을 겪을 때 알아 두면 좋은 정보",
                             "법제처 생활법령에 정리된 학교폭력 관련 안내예요.", "easylaw_search",
                             {"txtQuery": BULLYING_QUERY, "kind": "keyword", "pageNo": "1", "numOfRows": "5"},
                             timedelta(days=7), select=_guidance_first("easylaw_search")))
    # 3) 진로 고민 → 커리어넷 진로심리검사 목록
    if "CAREER" in topics:
        plans.append(RefPlan("career_tests", "직접 해 볼 수 있는 진로심리검사",
                             "커리어넷(www.career.go.kr)에서 무료로 해 볼 수 있는 검사예요. 결과는 정답이 아니라 참고예요.",
                             "careernet", {"kind": "psych_tests"}, timedelta(days=7), select=_unique("careernet")))
    if quote is None or record.get("status") != "ok":
        return plans
    # 4) 문장 출처: 연설 원문 기록(국회 회의록·외교부 연설) — 저장된 항목과 주소가 같을 때만
    source_url = getattr(quote, "source_url", None)
    if source_url and catalog.safe_url(source_url):
        plans.append(RefPlan("speech_record", "이 문장의 원문 기록", "공식 기록에서 확인한 연설 정보예요.",
                             "assembly_policy", local_only=True, match_url=source_url))
    # 5) 문장 출처: 책 서지정보(국립중앙도서관)
    title = clean_title(getattr(quote, "work_title", "") or "")
    author = str(getattr(quote, "author", "") or "")
    if title and author and getattr(quote, "source_type", "") in PROVENANCE_TYPES:
        plans.append(RefPlan("book_info", "이 문장이 나온 책", "국립중앙도서관에 등록된 같은 작가의 책 정보예요.",
                             "nl_isbn", {"title": title, "page_no": "1", "page_size": "10"}, timedelta(days=30),
                             select=_by_author(author)))
    # 6) 문장 작가: 저작권 만료 목록(국내 작가)
    if author and getattr(quote, "original_language", "ko") == "ko" and getattr(quote, "author_death_year", None):
        plans.append(RefPlan("expired_works", "저작권 만료 확인",
                             f"한국저작권위원회 공유(만료)저작물 목록에서 '{author[:20]}' 작가의 저작물을 찾았어요.",
                             "copyright_expired", {"authorNameKor": author[:60], "pageNo": "1", "numOfRows": "20"},
                             timedelta(days=30), select=_by_author(author)))
    return plans


def plans_for_drawing(tokens: tuple[str, ...]) -> list[RefPlan]:
    """무슨 그림일까? '참고' 계획: 직업 그림이면 커리어넷 주니어 직업정보(서버에 저장된 목록과만 비교)."""
    if not tokens:
        return []
    return [RefPlan("junior_jobs", "이런 일을 하는 사람이 있어요", "커리어넷 주니어 직업정보에서 같은 이름의 직업을 찾았어요.",
                    "careernet", {"kind": "junior_jobs"}, timedelta(days=7), tokens=tokens)]
