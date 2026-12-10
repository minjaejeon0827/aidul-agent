"""개인 상담글·개인정보 차단 — 웹 서버의 개인정보 가드(app/guards/pii.py)와 같은 정규식을 씁니다.

app/guards/pii.py 는 Presidio 를 불러오느라 시작이 느리고(수십 초) 수집기 이미지에는 Presidio 가 없으므로,
같은 한국형 패턴(주민번호·전화번호·이메일·학교·학급)을 여기 옮겨 두고 '상담글 표지' 문구를 더합니다.
두 곳의 정규식을 바꿀 때는 함께 바꾸세요(tests/test_discovery_sources.py 가 같은 예시로 확인합니다).
"""

from __future__ import annotations

import re

PII_PATTERNS: dict[str, re.Pattern[str]] = {
    "KR_RRN": re.compile(r"(?<!\d)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\s*-\s*[1-8]\d{6}(?!\d)"),
    "KR_PHONE": re.compile(r"(?<!\d)01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)"),
    "EMAIL": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+"),
    "KR_SCHOOL_CLASS": re.compile(r"[가-힣]{2,10}(초등학교|중학교|고등학교|초|중|고)\s*\d\s*학년\s*\d{1,2}\s*반"),
}
# 상담·고민 게시글에서 자주 보이는 표지(기관 안내문 한두 번은 괜찮고, 여러 번 나오면 상담글로 봄)
COUNSELING_MARKERS = re.compile(
    r"고민\s*상담|상담\s*사례|상담\s*신청|사연(을|이)?\s*(보내|올려|남겨)|익명으로\s*(올|남)|비밀\s*상담|저\s*좀\s*도와|"
    r"(중|고)[1-3]\s*(여|남)(학생|자)|댓글\s*\d+|조회수\s*\d+|작성자\s*[:：]|질문자|답변\s*채택", re.IGNORECASE)


def pii_hits(text: str) -> dict[str, int]:
    """종류별 개인정보 패턴 수."""
    return {name: len(p.findall(text)) for name, p in PII_PATTERNS.items() if p.search(text)}


def looks_like_counseling(text: str) -> bool:
    """개인 상담글·개인정보가 섞인 페이지로 보이는지(이러면 수집하지 않음).

    - 주민번호가 하나라도 있거나, 전화·이메일·학교학급이 합쳐 3번 이상
    - 상담글 표지가 3번 이상(게시판 형식: 작성자·조회수·댓글·답변 채택 …)
    """
    hits = pii_hits(text)
    if hits.get("KR_RRN"):
        return True
    if sum(hits.values()) >= 3:
        return True
    return len(COUNSELING_MARKERS.findall(text)) >= 3


def scrub(text: str) -> str:
    """문단 속 개인정보를 가립니다(수집 단계에서 남은 한두 개 — 페이지 전체가 상담글이면 이미 빠짐)."""
    for name, pattern in PII_PATTERNS.items():
        text = pattern.sub(f"<{name}>", text)
    return text
