"""저작권 보호기간 판정 — 대한민국 저작권법 기준(라벨 기준서 §2).

규칙(개발팀 1차 분류 기준이며 법률 자문이 아닙니다. 상업 출시 전 법무 검토로 확정):
- 저작자가 1962년 이전에 사망: 2013-07-01 보호기간 연장(사후 70년) 전에 이미 사후 50년이 끝나 보호기간 만료.
- 1963년 이후 사망: 사망 다음 해부터 70년(사망 연도 + 70 년 12월 31일)까지 보호.
- 외국 작가 원문도 국내 기준으로 판단합니다(라벨 기준서 §2 '외국 작가 원문').
- 사망 연도는 LLM 답을 쓰지 않고 Gutendex·Wikidata 에서 확인한 값만 씁니다(LLM 은 그럴듯하게 틀릴 수 있음).
- 번역문은 번역자 권리가 따로 있으므로 원문만 수집합니다(영어권 작품은 영어 원문).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

KOREA_OLD_RULE_LAST_DEATH_YEAR = 1962  # 이 해까지 사망한 저작자의 작품은 2012년 말까지 보호기간 만료
TERM_YEARS = 70


@dataclass(frozen=True)
class RightsDecision:
    """판정 결과."""

    expired: bool
    reason_code: str | None  # 만료가 아니면 rights_unverified | rights_protected
    basis: str  # 사람이 읽는 한 줄 근거(sources.yaml 의 rights 에 그대로 들어감)


def korean_copyright_decision(death_year: int | None, today: date | None = None) -> RightsDecision:
    """대한민국 저작권법 기준으로 보호기간이 끝났는지 판정합니다.

    Args:
        death_year: Gutendex·Wikidata 로 확인한 저작자 사망 연도(모르면 None).
        today: 기준일(테스트용).
    """
    today = today or datetime.now(UTC).date()
    if death_year is None:
        return RightsDecision(False, "rights_unverified", "저작자 사망 연도를 확인하지 못함 — 사람 확인 필요")
    if death_year <= KOREA_OLD_RULE_LAST_DEATH_YEAR:
        return RightsDecision(True, None, f"저작자 {death_year}년 사망 — 2013년 보호기간 연장 전에 만료(국내 기준)")
    last_protected_year = death_year + TERM_YEARS
    if today.year > last_protected_year:
        return RightsDecision(True, None, f"저작자 {death_year}년 사망 — 사후 70년({last_protected_year}년 말) 경과")
    return RightsDecision(False, "rights_protected",
                          f"저작자 {death_year}년 사망 — {last_protected_year}년 12월 31일까지 보호")


# ── 이용 확인 상태(출처형 자동 발견) ──────────────────────────────────────────
# LLM 은 '권리 근거 후보'만 적고, 최종 이용 확인 상태는 아래 규칙(코드)과 사람이 정합니다.
#   public_domain    퍼블릭 도메인: 확인한 사망 연도로 국내 보호기간 만료, 또는 공유(만료)저작물 목록에 있음
#   political_speech 공개 정치 연설: 저작권법 제24조(공개적으로 한 정치적 연설, 국회·법정·지방의회 진술) —
#                    공식 기관 기록(국회 회의록·정부 연설문 게시판·Open API)에서 확인한 것만
#   licensed         이용허락 표시 있음: 페이지에 공공누리 제1유형·CC BY·CC BY-SA·CC0 표시를 코드가 찾은 경우
#   needs_review     확인 필요: 그 밖의 모든 것(출판사 소개·인터뷰·기관 기록 대부분). 수집·검토까지만, 서비스 사용 금지
USAGE_STATUSES = ("public_domain", "licensed", "political_speech", "needs_review")
USAGE_PREFIX = {"public_domain": "퍼블릭 도메인", "licensed": "이용허락 표시 있음",
                "political_speech": "공개 정치 연설", "needs_review": "확인 필요"}
_PREFIX_TO_STATUS = {label: code for code, label in USAGE_PREFIX.items()}
_PREFIX_RE = re.compile(r"^\[(퍼블릭 도메인|이용허락 표시 있음|공개 정치 연설|확인 필요)(?:·([^\]]*))?\]\s*")
# 권리가 살아 있을 수 있는 출처는 전체를 보관하지 않고 후보 문장과 짧은 앞뒤 맥락만 남깁니다(최소 수집).
FULL_COLLECT_USAGE = frozenset({"public_domain", "political_speech", "licensed"})


def rights_text(usage_status: str, basis: str, minimal: bool = False) -> str:
    """sources.yaml 의 rights 칸: '[이용 확인 상태(·최소 수집)] 근거'.

    sources.yaml 은 사용자가 정한 9개 칸(id·name·url·language·author·work·rights·mode·selector)만 쓰므로,
    이용 확인 상태와 수집 방식은 사람이 읽을 수 있는 머리말로 rights 칸 앞에 붙이고 수집기가 다시 읽습니다.
    """
    label = USAGE_PREFIX.get(usage_status, USAGE_PREFIX["needs_review"])
    head = f"[{label}·최소 수집]" if minimal else f"[{label}]"
    return f"{head} {basis}".strip()


def parse_rights(rights: str | None) -> tuple[str, bool, str]:
    """rights 칸 → (이용 확인 상태, 최소 수집 여부, 근거 문장).

    머리말이 없는 예전 항목(기본 수집처·문학 작품)은 퍼블릭 도메인·전체 수집으로 봅니다(기존 동작 유지).
    """
    text = (rights or "").strip()
    match = _PREFIX_RE.match(text)
    if not match:
        return "public_domain", False, text
    status = _PREFIX_TO_STATUS[match.group(1)]
    minimal = "최소" in (match.group(2) or "") or status not in FULL_COLLECT_USAGE
    return status, minimal, text[match.end():]
