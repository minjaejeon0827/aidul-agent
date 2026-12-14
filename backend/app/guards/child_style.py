"""유아 대화 말투 검사 — 그림 놀이 출력 검증 노드와 평가(eval)가 함께 씁니다.

목표(방지형 님 테스트 항목 2): 영유아가 이해하기 쉬운 표현과 친근한 말투.
    - 짧게: 한 메시지 최대 길이, 문장 수 제한
    - 반말·친근하게: '~습니다/~세요/~십시오' 같은 어른 존댓말 어미 금지
    - 쉬운 낱말: 어른 말·평가 말(구성, 표현, 묘사, 인상적 …) 금지
    - 하지 말아야 할 말: 그림 실력 평가·심리/발달 해석(output_guard.DRAWING_FORBIDDEN), 주소·비밀값·개인정보

규칙은 데이터(튜플)로만 두어 고치기 쉽게 했습니다(Interpreter 식 선언).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.core.logging_config import mask_pii_text
from app.guards.output_guard import DRAWING_FORBIDDEN, SECRET_RE, URL_RE

logger = logging.getLogger(__name__)

POLITE_ENDINGS = re.compile(r"(습니다|입니다|합니다|습니까|세요|십시오|하시|드립니다|드려요)")
HARD_WORDS = ("구성", "표현력", "묘사", "형태", "추정", "판단", "해석", "분석", "인상적", "색채", "구도", "독창",
              "완성도", "상징", "의미하는", "나타내", "암시")
SENTENCE_SPLIT = re.compile(r"(?<=[.!?~…])\s+")


@dataclass
class StyleReport:
    """말투 검사 결과."""

    ok: bool
    violations: list[str] = field(default_factory=list)
    sentences: int = 0
    max_sentence_chars: int = 0


def sentences(text: str) -> list[str]:
    """문장 나누기(마침표·물음표·느낌표·물결 기준)."""
    return [s for s in SENTENCE_SPLIT.split((text or "").strip()) if s.strip()]


def check_child_style(text: str, *, max_chars: int = 110, max_sentences: int = 4, max_sentence_chars: int = 45,
                      previous: list[str] | None = None) -> StyleReport:
    """AI 가 아이에게 건네는 문장을 검사합니다.

    Args:
        text: 검사할 문장.
        max_chars: 전체 최대 글자 수.
        max_sentences: 최대 문장 수.
        max_sentence_chars: 한 문장 최대 글자 수(유아가 한 번에 듣기 쉬운 길이).
        previous: 이전에 한 말(같은 말 반복 금지).

    Returns:
        StyleReport.
    """
    violations: list[str] = []
    body = (text or "").strip()
    parts = sentences(body)
    longest = max((len(p) for p in parts), default=0)
    try:
        if not body:
            violations.append("EMPTY")
        if len(body) > max_chars:
            violations.append("TOO_LONG")
        if len(parts) > max_sentences:
            violations.append("TOO_MANY_SENTENCES")
        if longest > max_sentence_chars:
            violations.append("LONG_SENTENCE")
        if POLITE_ENDINGS.search(body):
            violations.append("NOT_FRIENDLY_TONE")
        if any(w in body for w in HARD_WORDS):
            violations.append("HARD_WORD")
        if any(term in body for term in DRAWING_FORBIDDEN):
            violations.append("INTERPRETATION_OR_EVALUATION")
        if URL_RE.search(body) or SECRET_RE.search(body):
            violations.append("UNSAFE_CONTENT")
        if mask_pii_text(body) != body:
            violations.append("PII")
        if previous and body in previous:
            violations.append("REPEATED")
    except Exception:
        logger.exception("말투 검사 실패 — 안전하게 위반으로 처리")
        violations.append("CHECK_ERROR")
    return StyleReport(ok=not violations, violations=violations, sentences=len(parts), max_sentence_chars=longest)
