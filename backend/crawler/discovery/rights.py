"""저작권 보호기간 판정 — 대한민국 저작권법 기준(라벨 기준서 §2).

규칙(개발팀 1차 분류 기준이며 법률 자문이 아닙니다. 상업 출시 전 법무 검토로 확정):
- 저작자가 1962년 이전에 사망: 2013-07-01 보호기간 연장(사후 70년) 전에 이미 사후 50년이 끝나 보호기간 만료.
- 1963년 이후 사망: 사망 다음 해부터 70년(사망 연도 + 70 년 12월 31일)까지 보호.
- 외국 작가 원문도 국내 기준으로 판단합니다(라벨 기준서 §2 '외국 작가 원문').
- 사망 연도는 LLM 답을 쓰지 않고 Gutendex·Wikidata 에서 확인한 값만 씁니다(LLM 은 그럴듯하게 틀릴 수 있음).
- 번역문은 번역자 권리가 따로 있으므로 원문만 수집합니다(영어권 작품은 영어 원문).
"""

from __future__ import annotations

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
