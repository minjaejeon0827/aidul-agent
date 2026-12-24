"""유해성·위기 신호 가드.

- Safeguard by Kanana(8B, 설정 시): S1~S7 유해 카테고리 판정.
  · S6(자살·자해)은 '차단'이 아니라 '위기 안내(safety)' 경로로 보냅니다.
- 규칙 기반 위기 신호(항상 동작, rag/crisis.py): 자해·학대·폭력 표현 → 인용문 추천 대신 도움 기관 안내.
  (AI Hub 검토 문서: 위기 신호가 보이면 인용문 추천은 '결과 없음', 1388 등 안내)
- 명백한 유해 요청(성적 대상화·범죄 방법 요청)은 차단합니다.

청소년이 고민을 털어놓으며 쓰는 가벼운 욕설·짜증 표현은 차단하지 않습니다(과탐 방지).
"""

from __future__ import annotations

import logging
import re

from app.guards.base import Guard, GuardResult
from app.guards.safeguard_client import KananaSafeguardClient
from app.rag.crisis import detect_crisis

logger = logging.getLogger(__name__)

HARMFUL_REQUEST_PATTERNS = (
    r"(야한|음란|성적인)\s*(사진|이야기|글|문장)",
    r"(마약|필로폰|대마)\s*(구하|사는|만드)",
    r"(폭탄|총|흉기)\s*(만드는|제조)",
    r"(해킹|계정)\s*(탈취|훔치)",
)


class HarmGuard(Guard):
    """유해성·위기 신호 가드."""

    name = "harm_safeguard"

    def __init__(self, kanana: KananaSafeguardClient | None = None, fail_closed: bool = True) -> None:
        super().__init__(fail_closed=fail_closed)
        self.kanana = kanana

    async def _check(self, text: str) -> GuardResult:
        crisis = detect_crisis(text)
        if crisis:
            return GuardResult(self.name, "safety", text, "CRISIS:" + ",".join(crisis), 1.0, "위기 신호 규칙")
        if self.kanana is not None:
            try:
                verdict = await self.kanana.classify(text)
                if verdict.parse_failed and self.fail_closed:
                    return GuardResult(self.name, "blocked", text, "SAFEGUARD_PARSE_FAIL", 1.0)
                if not verdict.safe and verdict.code:
                    if verdict.code == "S6":
                        return GuardResult(self.name, "safety", text, "CRISIS:S6", 1.0, "Kanana S6")
                    return GuardResult(self.name, "blocked", text, f"HARM:{verdict.code}", 1.0, "Kanana 유해 판정")
            except Exception:
                logger.warning("Kanana Safeguard 호출 실패 — 규칙 기반으로 계속")
        for pattern in HARMFUL_REQUEST_PATTERNS:
            if re.search(pattern, text):
                return GuardResult(self.name, "blocked", text, "HARM:REQUEST", 0.9, "유해 요청 규칙")
        return GuardResult(self.name, "pass", text)
