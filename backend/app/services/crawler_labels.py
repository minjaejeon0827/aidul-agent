"""웹크롤러 대시보드·자동 발견이 함께 쓰는 이름표(API 종류·실패 사유 코드·출처 유형·이용 확인 상태 → 화면 이름).

웹 이미지(Cloud Run)에는 crawler 폴더가 없으므로 이름표는 app 쪽 한 곳에 두고,
수집기(crawler/discovery/http.py)와 대시보드(app/services/crawler_dashboard.py)가 같은 사전을 가져다 씁니다.
"""

from __future__ import annotations

# API 종류 → 화면 이름. crawl_* 는 검색 API 가 아니라 '페이지 수집'(4단계) 결과입니다.
API_LABELS: dict[str, str] = {
    "openai": "OpenAI(작품 추천)",
    "openai_search": "OpenAI 웹 검색(출처 후보)",
    "openai_judge": "OpenAI(후보 문장 선별)",
    "mediawiki": "MediaWiki Action API(위키문헌)",
    "wikidata": "Wikidata API(사망 연도·공식 사이트)",
    "wikiquote": "Wikiquote API(원출처·오인용 확인)",
    "gutendex": "Gutendex 검색 API",
    "nl_isbn": "국립중앙도서관 ISBN 서지정보",
    "copyright_expired": "한국저작권위원회 공유(만료)저작물",
    "assembly_policy": "국회 대통령시정연설 포함 회의록",
    "assembly_inaugural": "국회 대통령취임연설 포함 회의록",
    "assembly_guest": "국회 외빈연설 포함 회의록",
    "mofa_speech": "외교부 연설문",
    "page_check": "출처 페이지 확인(robots·라이선스 표시)",
    "crawl_static": "페이지 수집(httpx·BS4)",
    "crawl_selenium": "페이지 수집(Selenium)",
    "crawl_pdf": "페이지 수집(PDF 회의록)",
    "crawl_openapi": "페이지 수집(Open API 본문)",
}
# 원문 대조(crawler/verify_sources.py) 판정 → 화면 이름
SOURCE_CHECK_LABELS: dict[str, str] = {"verified": "일치", "mismatch": "불일치", "unreachable": "확인 못 함",
                                       "no_source": "판본 지정 전"}
# 순서 = 화면 순서. 14~18 은 사용자 Open API 목록 번호 순(14 국립중앙도서관 · 15 외빈 · 16 외교부 · 17 취임 · 18 시정)
SEARCH_APIS: tuple[str, ...] = (
    "openai", "openai_search", "openai_judge", "mediawiki", "wikidata", "wikiquote", "gutendex", "nl_isbn", "copyright_expired",
    "assembly_guest", "mofa_speech", "assembly_inaugural", "assembly_policy", "page_check",
)
COLLECT_APIS: tuple[str, ...] = ("crawl_static", "crawl_selenium", "crawl_pdf", "crawl_openapi")

# 검색 API 묶음(원그래프 조각). 조각이 13개면 색으로 구분할 수 없어(색각 이상·인접색 구분 기준 초과)
# 검증된 4색 팔레트를 그대로 쓰고, 묶음 안의 API 별 건수는 범례 아래 줄과 '표로 보기'에 모두 보입니다.
API_GROUPS: dict[str, tuple[str, ...]] = {
    "llm": ("openai", "openai_search", "openai_judge"),
    "wiki": ("mediawiki", "wikidata", "wikiquote"),
    "catalog": ("gutendex", "nl_isbn", "copyright_expired"),
    "public": ("assembly_guest", "mofa_speech", "assembly_inaugural", "assembly_policy", "page_check"),
}
API_GROUP_LABELS: dict[str, str] = {
    "llm": "OpenAI(추천·웹 검색·문장 선별)",
    "wiki": "위키미디어(MediaWiki·Wikidata·Wikiquote)",
    "catalog": "도서·저작권 목록(Gutendex·국립중앙도서관·공유저작물)",
    "public": "공공 연설 Open API·출처 페이지 확인",
}
API_GROUP_OF: dict[str, str] = {api: group for group, apis in API_GROUPS.items() for api in apis}

# 실패·제외 사유 코드 → 화면 이름(대시보드 '실패 사유')
REASON_LABELS: dict[str, str] = {
    "timeout": "시간 초과",
    "network": "네트워크 오류",
    "rate_limited": "요청 제한(429)",
    "server_busy": "서버 혼잡(maxlag)",
    "http_4xx": "요청 거부(4xx)",
    "http_5xx": "서버 오류(5xx)",
    "parse_error": "응답 형식 오류",
    "auth_failed": "인증키 오류",
    "key_missing": "인증키 없음(건너뜀)",
    "circuit_open": "연속 실패로 이번 실행 건너뜀",
    "verify_unavailable": "확인 API 일시 장애(곧 다시 확인)",
    "not_found": "검색 결과 없음",
    "no_text": "본문 없음·너무 짧음",
    "url_unverified": "검색으로 확인되지 않은 URL",
    "rights_unverified": "사망 연도 확인 불가",
    "rights_protected": "저작권 보호 중",
    "not_public_domain_us": "미국 퍼블릭 도메인 아님",
    "llm_unavailable": "LLM 키 없음(기본 목록 사용)",
    "llm_refusal": "LLM 응답 거절",
    "llm_invalid": "LLM 응답 형식 오류",
    "robots_blocked": "robots.txt·허용 밖 주소",
    "domain_pending": "승인 대기 도메인",
    "domain_blocked": "차단 도메인(커뮤니티·명언 모음 등)",
    "pii_detected": "개인정보·상담글 의심",
    "not_original": "원출처 아님(2차 출처)",
    "misattributed": "잘못 알려진 인용(Wikiquote)",
    "stopped": "서버 종료로 중단",
    "duplicate": "이미 수집·대기 중",
    "error": "기타 오류",
}
# 일시 장애(잠깐 뒤 다시 하면 될 수 있음) — 작품을 30일 묶지 않고 곧 다시 확인합니다.
TRANSIENT_REASONS: frozenset[str] = frozenset(
    {"timeout", "network", "rate_limited", "server_busy", "http_5xx", "circuit_open", "verify_unavailable"})

# 출처 유형(1단계 LLM 이 '후보'로 적고, 2단계 확인기가 유형별로 확인)
SOURCE_TYPE_LABELS: dict[str, str] = {
    "literature": "문학 작품",
    "speech": "연설",
    "interview": "인터뷰",
    "publisher_intro": "출판사·작가 공식 소개",
    "institution_record": "기관 기록",
}
# 이용 확인 상태(제안서 '문구별 이용 확인 상태'). '확인 필요'는 수집·검토까지만 하고 서비스에는 내보내지 않습니다.
USAGE_LABELS: dict[str, str] = {
    "public_domain": "퍼블릭 도메인",
    "licensed": "이용허락 표시 있음",
    "political_speech": "공개 정치 연설",
    "needs_review": "확인 필요",
}
SERVABLE_USAGE: tuple[str, ...] = ("public_domain", "licensed", "political_speech")
