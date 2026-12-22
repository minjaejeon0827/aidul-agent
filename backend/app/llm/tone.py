"""'이 문장을 고른 이유' 말투 정책 — 발랄(MZ) / 차분 (2026-12-22).

왜 원문이 아니라 '고른 이유'만 바꾸나(docs/DESIGN.md D34):
    - 제안서 §1: "인용문은 임의로 쉽게 고쳐 쓰지 않습니다", "AI가 만든 문장을 실제 작품의 인용문처럼 표시하지 않습니다",
      "표시할 문장은 저장된 원문을 사용합니다". 원문을 MZ 말투로 고치면 이 세 줄을 모두 어기고, 작가 이름 아래에
      작가가 하지 않은 말을 보여 주게 됩니다(저작권법 제13조 동일성유지권 위험).
    - 화면에서 AI 가 직접 쓰는 글은 '이 문장을 고른 이유'뿐입니다. 이 글의 말투만 바꾸면 같은 GPT 호출 한 번으로
      (추가 호출·추가 지연 0) 재미있고 힙한 느낌을 낼 수 있습니다.

말투는 LLM 이 아니라 코드가 정합니다(예측 가능·시험 가능):
    - 차분(calm): 놀림·따돌림, 상실, 자책, 지침, 가족 갈등, 위험한 집, 압박, 슬픔·실망 표현, 외모·자신감,
      '조언보다 위로'·노력했지만 실망·외로움·그리움·걱정 → 농담·유행어·이모지 없이 따뜻하게(제안서 '상처의 축소' 방지).
    - 발랄(playful): 위 신호가 하나도 없는 가벼운 고민(시작이 망설여짐, 쉬어도 되는지, 진로 탐색 등).
    - 운영 스위치: QUOTE_REASON_TONE=calm 이면 늘 차분(문제가 생기면 다시 빌드하지 않고 끌 수 있음).

디자인 패턴:
    - 전략(Strategy): ``TonePolicy`` 두 개(PLAYFUL·CALM)가 프롬프트 말투 지침·규칙 엔진 문장 틀·출력 검사 기준을 함께 들고,
      ``choose_tone`` 이 맥락 신호로 하나를 고릅니다. 그래프·공급자·출력 가드는 정책 객체만 받아 씁니다.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Literal

logger = logging.getLogger(__name__)

ToneName = Literal["playful", "calm"]

# 하나라도 있으면 차분 — 무거운 맥락(rag/context.py 의 CAUTION_RULES·MODE_RULES 코드)
CALM_CAUTIONS = frozenset({"BULLYING", "GRIEF", "SELF_BLAME", "EXHAUSTION", "FAMILY_CONFLICT", "UNSAFE_HOME",
                           "PRESSURE", "TOXIC_POSITIVITY"})
CALM_MODES = frozenset({"COMFORT_ONLY", "EFFORT_DISAPPOINT", "LONELY", "MISSING", "WORRY"})
CALM_TOPICS = frozenset({"SELF"})  # 외모·자신감 — 농담이 상처가 되기 쉬움

# ── 출력 검사 기준 ────────────────────────────────────────────────
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]")
LAUGH_RE = re.compile(r"ㅋ|ㅎㅎ|ㅍㅎ")
# 두 말투 모두 금지: 비속어·줄임 욕·비하(특정 집단·외모 낙인)
PROFANITY = ("존나", "졸라", "시발", "씨발", "ㅅㅂ", "ㅆㅂ", "병신", "ㅂㅅ", "개새", "찐따", "급식충", "틀딱", "한남",
             "김치녀", "지랄", "닥쳐", "꺼져", "미친놈", "미친년", "돼지같", "멍청이")
# 차분 말투에서 금지할 유행어·인터넷 말(발랄 말투에서는 1개까지 허용 — 프롬프트 기준)
SLANG = ("갓생", "킹받", "레전드", "ㄹㅇ", "찐으로", "개꿀", "플렉스", "오히려 좋아", "가보자고", "드가자", "실화",
         "레벨업", "충전 모드", "모드 ON", "인정?", "킹정", "꿀팁", "치트키", "국룰", "존버", "TMI", "킹갓")
REWRITE_MIN_RUN = 10  # 원문과 띄어쓰기·문장부호를 뺀 글자가 이만큼 이어서 같으면서 원문 전체는 아니면 '원문 비틀기'


def _has_batchim(word: str) -> bool:
    """마지막 글자 받침 여부(조사 고르기 — 한글이 아니면 받침 없음으로)."""
    code = ord(word[-1]) - 0xAC00 if word else -1
    return 0 <= code <= 11171 and code % 28 != 0


@dataclass(frozen=True)
class TonePolicy:
    """말투 하나(전략 객체).

    Attributes:
        name: playful | calm.
        label: 화면·로그용 이름(발랄·차분).
        prompt_label: 프롬프트 <signals> 의 '말투' 값.
        max_emoji: 허용 이모지 수.
        allow_slang: 유행어 허용 여부.
        allow_exclamation: 느낌표 허용 여부(차분은 마침표로 바꿈).
        templates: 규칙 엔진·검증 실패 대체 문장 틀. {topic}·{message}·{meaning} 자리표시자.
    """

    name: ToneName
    label: str
    prompt_label: str
    max_emoji: int
    allow_slang: bool
    allow_exclamation: bool
    templates: tuple[str, ...] = field(default_factory=tuple)

    def template_for(self, key: str) -> str:
        """같은 문구는 늘 같은 문장 틀(결정적 — 회귀 시험·캐시에 유리)."""
        if not self.templates:
            return "{topic} 고민에 '{message}'의 마음을 전하는 문장이에요. {meaning}"
        digest = hashlib.sha256((key or "").encode("utf-8")).digest()[0]
        return self.templates[digest % len(self.templates)]

    def reason_for(self, key: str, topic: str, message: str, meaning: str, max_chars: int = 150) -> str:
        """규칙 엔진·대체용 이유 문장을 만듭니다(원문 인용 없음 — 라벨·뜻풀이만)."""
        message_is = f"'{message}'" + ("이에요" if _has_batchim(message) else "예요")  # '작은 시작'이에요 / '위로'예요
        text = self.template_for(key).format(topic=topic, message=message, message_is=message_is, meaning=meaning)
        return text.strip()[:max_chars]


PLAYFUL = TonePolicy(
    name="playful", label="발랄", prompt_label="발랄(가벼운 고민)", max_emoji=1, allow_slang=True,
    allow_exclamation=True,
    # 규칙 엔진 문장은 꾸밈말을 짧게(뜻풀이가 중심 — 지어낸 내용이 늘지 않게). 재치 있는 말투는 주로 GPT 가 씀
    templates=(
        "{topic} 고민엔 '{message}' 한 스푼 🙂 {meaning}",
        "오늘의 키워드는 {message_is} ✨ {topic} 고민에 맞는 문장이에요. {meaning}",
    ),
)
CALM = TonePolicy(
    name="calm", label="차분", prompt_label="차분(마음이 무거운 이야기)", max_emoji=0, allow_slang=False,
    allow_exclamation=False,
    templates=("{topic} 고민에 '{message}'의 마음을 전하는 문장이에요. {meaning}",),
)
POLICIES: dict[str, TonePolicy] = {"playful": PLAYFUL, "calm": CALM}


def policy_of(name: str | None) -> TonePolicy:
    """이름으로 정책을 찾습니다(모르면 안전한 차분)."""
    return POLICIES.get(str(name or ""), CALM)


def choose_tone(topics: list[str] | None, modes: list[str] | None, cautions: list[str] | None,
                crisis: list[str] | None = None, setting: str = "auto") -> ToneName:
    """맥락 신호로 말투를 고릅니다(진단 아님 — 사용자가 직접 쓴 표현에서 켜진 신호만 사용).

    Args:
        topics: 주제 코드(STUDY·SELF …).
        modes: 원하는 반응 코드(COMFORT_ONLY·START …).
        cautions: 주의 맥락 코드(BULLYING·GRIEF …).
        crisis: 위기 신호(있으면 추천 자체를 하지 않지만 방어적으로 차분).
        setting: QUOTE_REASON_TONE(auto | calm).

    Returns:
        "playful" 또는 "calm".
    """
    try:
        if setting == "calm" or crisis:
            return "calm"
        if set(cautions or []) & CALM_CAUTIONS or set(modes or []) & CALM_MODES or set(topics or []) & CALM_TOPICS:
            return "calm"
        return "playful"
    except Exception:  # 신호 모양이 이상해도 추천은 계속 — 안전한 쪽(차분)
        logger.warning("말투 결정 실패 — 차분으로", exc_info=True)
        return "calm"
    finally:
        logger.debug("말투 결정 setting=%s cautions=%s modes=%s", setting, cautions, modes)


@dataclass
class ToneReport:
    """말투 검사 결과(hard 위반이면 다시 고르거나 대체 문장)."""

    ok: bool
    violations: list[str] = field(default_factory=list)
    sanitized: str = ""


def _letters(text: str) -> str:
    """비교용: NFKC·소문자·글자/숫자만."""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(ch for ch in norm if unicodedata.category(ch)[0] in ("L", "N"))


def rewrites_quote(reason: str, quote_text: str, min_run: int = REWRITE_MIN_RUN) -> bool:
    """이유 글이 원문 일부를 이어 쓰면서 원문과 다르게 바꿨는지(패러디·고쳐 쓰기) 봅니다.

    원문 전체를 그대로 옮긴 경우는 '비틀기'가 아니므로 여기서는 잡지 않습니다(따옴표 인용은 validate_reason 이 검사).
    """
    q, r = _letters(quote_text), _letters(reason)
    if len(q) < min_run or not r or q in r:
        return False
    match = SequenceMatcher(None, q, r, autojunk=False).find_longest_match(0, len(q), 0, len(r))
    return match.size >= min_run


def check_reason_tone(reason: str, tone: str, quote_text: str = "") -> ToneReport:
    """[출력 검증] 고른 이유가 정한 말투 기준을 지켰는지 검사·정제합니다.

    hard 위반(다시 고르기 → 그래도 위반이면 정책 대체 문장): 비속어·비하, 웃음 표시(ㅋ), 이모지 수 초과,
    차분 말투의 유행어, 원문 비틀기. soft(고쳐서 통과): 차분 말투의 느낌표 → 마침표.

    Args:
        reason: validate_reason 을 통과한 이유 글.
        tone: playful | calm.
        quote_text: 저장 원문(원문 비틀기 검사).

    Returns:
        ToneReport.
    """
    policy = policy_of(tone)
    text = (reason or "").strip()
    violations: list[str] = []
    try:
        if any(word in text for word in PROFANITY):
            violations.append("PROFANITY")
        if LAUGH_RE.search(text):
            violations.append("LAUGH")
        if len(EMOJI_RE.findall(text)) > policy.max_emoji:
            violations.append("EMOJI")
        if not policy.allow_slang and any(word in text for word in SLANG):
            violations.append("SLANG")
        if quote_text and rewrites_quote(text, quote_text):
            violations.append("QUOTE_REWRITE")
        sanitized = text
        if not policy.allow_exclamation and "!" in sanitized:
            sanitized = re.sub(r"!+", ".", sanitized).replace("..", ".")
            violations.append("EXCLAMATION")  # soft
        hard = {"PROFANITY", "LAUGH", "EMOJI", "SLANG", "QUOTE_REWRITE"}
        return ToneReport(ok=not (hard & set(violations)), violations=violations, sanitized=sanitized)
    except Exception:
        logger.exception("말투 검사 실패 — 안전하게 위반 처리")
        return ToneReport(ok=False, violations=["TONE_CHECK_ERROR"], sanitized=text)
