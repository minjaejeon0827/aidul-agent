"""'이 문장을 고른 이유' 말투 정책 — 또래 친구 반말: 발랄(텐션 업) / 차분(텐션만 낮춤) (2026-12-22, 2026-12-23 개정).

왜 원문이 아니라 '고른 이유'만 바꾸나(docs/DESIGN.md D34·D38):
    - 제안서 §1: "인용문은 임의로 쉽게 고쳐 쓰지 않습니다", "AI가 만든 문장을 실제 작품의 인용문처럼 표시하지 않습니다",
      "표시할 문장은 저장된 원문을 사용합니다". 원문을 MZ 말투로 고치면 이 세 줄을 모두 어기고, 작가 이름 아래에
      작가가 하지 않은 말을 보여 주게 됩니다(저작권법 제13조 동일성유지권 위험).
    - 화면에서 AI 가 직접 쓰는 글은 '이 문장을 고른 이유'뿐입니다. 이 글의 말투만 바꾸면 같은 GPT 호출 한 번으로
      (추가 호출·추가 지연 0) 재미있고 힙한 느낌을 낼 수 있습니다.

2026-12-23 개정(after_prompt_tuning.png — '발랄'인데도 "…재미도 있겠어요"처럼 밋밋했음):
    - 두 말투 모두 **또래 친구 반말**. 존댓말(~요·~습니다)은 출력 가드가 막습니다.
    - 기본은 발랄(텐션 높은 응원). 시험 실망·진로 걱정·기죽음처럼 응원이 어울리는 고민도 발랄로 옮겼습니다(예전에는 차분).
    - 차분은 정말 무거운 이야기(놀림·따돌림, 상실, 위험한 집, 가족 갈등, 지침, 위로만 원함, 외로움, 외모 놀림)에만 남겼습니다.
      여기서 텐션을 올리면 '상처의 축소'(제안서)가 됩니다 — 말투는 같은 친구 반말이고 텐션만 낮춥니다.
    - 발랄 안에서도 상황에 맞는 **연출** 4가지(기 살리기·고민 순삭·내 편·찰떡 픽)를 코드가 골라 LLM 에 알려 줍니다
      (사용자 제공 '멘트 예시' 4분류 → 매번 같은 말투로 굳는 것을 막음).

말투는 LLM 이 아니라 코드가 정합니다(예측 가능·시험 가능). 운영 스위치 QUOTE_REASON_TONE=calm 이면 늘 차분.

디자인 패턴:
    - 전략(Strategy): ``TonePolicy`` 두 개(PLAYFUL·CALM)가 프롬프트 말투 지침·규칙 엔진 문장 틀·출력 검사 기준을 함께 들고,
      ``choose_tone``·``choose_angle`` 이 맥락 신호로 고릅니다. 그래프·공급자·출력 가드는 정책 객체만 받아 씁니다.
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

Angle = Literal["pump", "clear", "ally", "pick", "comfort"]

# ── 말투를 정하는 신호(rag/context.py 의 CAUTION_RULES·MODE_RULES·TOPIC_RULES 코드) ─────────
# 하나라도 있으면 늘 차분 — 텐션을 올리면 상처를 가볍게 만드는 이야기
CALM_CAUTIONS = frozenset({"BULLYING", "GRIEF", "FAMILY_CONFLICT", "UNSAFE_HOME", "EXHAUSTION"})
CALM_MODES = frozenset({"COMFORT_ONLY", "LONELY", "REJECTED"})
# 몸·생김새 이야기 — 농담 섞인 응원이 외모 평가로 들리기 쉬움
BODY_RE = re.compile(r"못생|뚱뚱|외모|얼굴|몸매|살(이)? ?(쪘|찐|쪄)|몸무게|체중|키(가)? ?작|생김새")
# 응원이 어울리는 주제(공부·진로·친구·자신감)나 가벼운 요구(시작·휴식·나다움)가 함께 있을 때만 발랄, 아니면 차분
SOFT_CAUTIONS = frozenset({"PRESSURE", "TOXIC_POSITIVITY"})
SOFT_MODES = frozenset({"EFFORT_DISAPPOINT", "WORRY", "HOPE"})
UPBEAT_TOPICS = frozenset({"STUDY", "CAREER", "FRIEND", "SELF"})
LIGHT_MODES = frozenset({"START", "REST", "BE_YOURSELF", "EFFORT_DISAPPOINT"})
# 공부·진로 이야기일 때만 발랄(자책·그리움은 사람 사이 일이면 무거움)
STUDY_ONLY = frozenset({"SELF_BLAME", "MISSING"})
STUDY_TOPICS = frozenset({"STUDY", "CAREER"})

# 연출(발랄 4가지 + 차분 1가지): 프롬프트 <signals> 의 '연출' 값
ANGLE_LABELS: dict[str, str] = {
    "pump": "기 살리기 — 기죽은 친구 어깨를 펴 주는 응원",
    "clear": "고민 순삭 — 복잡한 머리를 가볍게 환기",
    "ally": "내 편 — 무조건 네 편인 든든한 친구",
    "pick": "찰떡 픽 — 이야기에 딱 맞는 걸 신나게 건네기",
    "comfort": "다독임 — 텐션을 낮추고 마음부터 알아주기",
}
# 규칙 엔진이 이야기 속 낱말을 콕 집을 때 쓰는 허용 목록(학생 글을 그대로 옮기지 않음 — 상처가 되는 낱말은 넣지 않음)
HOOK_WORDS = ("기말고사", "중간고사", "모의고사", "수행평가", "수능", "수학여행", "체험학습", "체육대회", "동아리", "축제",
              "발표", "시험", "숙제", "과제", "학원", "성적", "점수", "내신", "단톡방", "인스타", "SNS", "진로", "전공",
              "대학", "강아지", "고양이", "할머니", "할아버지", "친구", "공부")
TOPIC_HOOK = {"STUDY": "공부", "CAREER": "진로", "FRIEND": "친구", "FAMILY": "가족", "SELF": "자신감"}

# ── 출력 검사 기준 ────────────────────────────────────────────────
EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF]")
LAUGH_RE = re.compile(r"ㅋ|ㅎㅎ|ㅍㅎ")
DECOR_RE = re.compile("[~∼～♥♡❤\ufe0f]")  # 물결표·하트(남발 금지 — 지우고 통과)
# 두 말투 모두 금지: 비속어·줄임 욕·비하(특정 집단·외모 낙인)
PROFANITY = ("존나", "졸라", "시발", "씨발", "ㅅㅂ", "ㅆㅂ", "병신", "ㅂㅅ", "개새", "찐따", "급식충", "틀딱", "한남",
             "김치녀", "지랄", "닥쳐", "꺼져", "미친놈", "미친년", "돼지같", "멍청이")
# 차분에서는 금지, 발랄에서는 이유 글 하나에 2개까지(프롬프트는 1개를 권함)
SLANG = ("갓생", "킹받", "레전드", "ㄹㅇ", "찐으로", "개꿀", "플렉스", "오히려 좋아", "가보자고", "드가자", "실화",
         "레벨업", "충전 모드", "모드 ON", "인정?", "킹정", "꿀팁", "치트키", "국룰", "존버", "TMI", "킹갓",
         "풀충전", "순삭", "바이브", "텐션", "찰떡", "떡상", "리셋")
SLANG_WORD_RE = re.compile(r"(?<![가-힣])(픽(했|한|이|!|$)|폼(이|은| ))")  # '올림픽·토픽·플랫폼'은 잡지 않음
MAX_PLAYFUL_SLANG = 2
STALE_SLANG = ("어쩔티비", "저쩔티비", "레게노", "킹왕짱", "방가방가", "안습")  # 철 지난 유행어
# 또래 친구 말투가 깨지는 말: 문장 끝 존댓말(필요·중요처럼 '요'로 끝나는 명사는 제외), 분석·훈계 투
POLITE_RE = re.compile(r"(?:(?<![필중수주])요|니다|세요|십시오|시죠|(?<=[가-힣])죠)(?=\s*[.!?…,)]|\s*$|\s+[\U0001F000-\U0001FAFF\u2600-\u27BF])")
PREACHY = ("분석 결과", "추천 사유", "때문입니다", "조언하자면", "명심해", "정신 차려", "팩트 폭", "팩폭", "해야만 해")
# 결과 장담(지킬 수 없는 약속)
PROMISE_RE = re.compile(r"(무조건|반드시|틀림없이|100%)\s*(다\s*)?(잘\s*(될|돼|풀)|성공|합격|1등|오를|이길)")
REWRITE_MIN_RUN = 10  # 원문과 띄어쓰기·문장부호를 뺀 글자가 이만큼 이어서 같으면서 원문 전체는 아니면 '원문 비틀기'


def hook_of(summary: str, topics: list[str] | None) -> str:
    """이야기에서 콕 집을 낱말(허용 목록) → 없으면 주제 이름 → 없으면 빈 문자열."""
    text = re.sub(r"\s+", "", summary or "")  # '수학 여행'처럼 띄어 써도
    found = next((w for w in HOOK_WORDS if w in text), "")
    return found or next((TOPIC_HOOK[t] for t in topics or [] if t in TOPIC_HOOK), "")


@dataclass(frozen=True)
class TonePolicy:
    """말투 하나(전략 객체).

    Attributes:
        name: playful | calm.
        label: 화면·로그용 이름(발랄·차분).
        prompt_label: 프롬프트 <signals> 의 '말투' 값.
        max_emoji: 허용 이모지 수.
        max_slang: 허용 유행어 수(차분은 0).
        allow_exclamation: 느낌표 허용 여부(차분은 마침표로 바꿈).
        templates: 연출별 문장 틀(규칙 엔진·검증 실패 대체). {talk}=“기말고사 얘기”, {cause}=“기말고사 때문에”, {meaning}=뜻풀이.
        short: 뜻풀이가 길어 글자 수를 넘을 때 쓰는 짧은 틀.
    """

    name: ToneName
    label: str
    prompt_label: str
    max_emoji: int
    max_slang: int
    allow_exclamation: bool
    templates: dict[str, tuple[str, ...]] = field(default_factory=dict)
    short: str = "{meaning} 이거 전해 주고 싶었어."

    def template_for(self, key: str, angle: str) -> str:
        """같은 문구·같은 연출은 늘 같은 문장 틀(결정적 — 회귀 시험·캐시에 유리)."""
        options = self.templates.get(angle) or next(iter(self.templates.values()), (self.short,))
        digest = hashlib.sha256((key or "").encode("utf-8")).digest()[0]
        return options[digest % len(options)]

    def reason_for(self, key: str, meaning: str, *, hook: str = "", angle: str = "", max_chars: int = 120) -> str:
        """규칙 엔진·대체용 이유 문장을 만듭니다(원문 인용 없음 — 이야기 속 낱말·뜻풀이만).

        Args:
            key: 문장 틀을 고르는 키(문구 ID).
            meaning: 문구 뜻풀이(라벨 데이터).
            hook: 이야기에서 콕 집은 낱말(:func:`hook_of`).
            angle: 연출(:func:`choose_angle`).
            max_chars: 최대 글자 수(출력 가드와 같은 120자).

        Returns:
            반말 한두 문장.
        """
        body = (meaning or "").strip().rstrip(".")
        body += "." if re.search(r"(다|요|까|자|라|해|어)$", body) else ","  # '…라는 말, 딱 이거' / '…한다. 딱 이거'
        slots = {"talk": f"{hook} 얘기" if hook else "네 얘기", "cause": f"{hook} 때문에" if hook else "요즘",
                 "meaning": body}
        for template in (self.template_for(key, angle), self.short):
            text = template.format(**slots).strip()
            if len(text) <= max_chars:
                return text
        return text[: max_chars - 1].rstrip(" ,") + "…"


PLAYFUL = TonePolicy(
    name="playful", label="발랄", prompt_label="발랄(텐션 높은 또래 친구 반말)", max_emoji=1,
    max_slang=MAX_PLAYFUL_SLANG, allow_exclamation=True,
    templates={
        "pump": ("{cause} 기죽지 말자! {meaning} 딱 이거 전해 주려고 골라왔어 🔥",
                 "{talk} 듣는데 내가 다 응원하고 싶더라! {meaning} 이걸로 텐션 풀충전하자!"),
        "clear": ("{cause} 머릿속 탭 백 개 켜진 느낌이지? {meaning} 일단 이거 하나만 챙겨 가자!",
                  "{cause} 머리 복잡했지? 리셋 버튼부터 누르자! {meaning} 딱 이거더라 ✨"),
        "ally": ("{talk} 듣고 계속 마음이 쓰이더라. 난 네 편이니까! {meaning} 이거 꼭 보여 주고 싶었어.",
                 "{cause} 신경 많이 쓰였겠다. 네 편 1호가 골라왔어! {meaning} 딱 이거야."),
        "pick": ("{talk} 듣자마자 이거다 싶었어! {meaning} 지금 너랑 찰떡이라 바로 데려왔지 ✨",
                 "딴 말 필요 없고 오늘 너한텐 이 문장이 딱이더라! {meaning} 너도 읽으면 끄덕할걸?"),
    },
    short="{meaning} 지금 너한테 딱이라 데려왔어!",
)
CALM = TonePolicy(
    name="calm", label="차분", prompt_label="차분(같은 친구 반말, 텐션만 낮춤)", max_emoji=0, max_slang=0,
    allow_exclamation=False,
    templates={"comfort": ("{talk} 들으니까 마음이 쓰이더라. {meaning} 지금 너한테 꼭 보여 주고 싶었어.",
                           "{talk}, 혼자 속앓이 많이 했을 것 같아. {meaning} 이 마음이 너한테 닿았으면 해.")},
    short="{meaning} 지금 너한테 보여 주고 싶었어.",
)
POLICIES: dict[str, TonePolicy] = {"playful": PLAYFUL, "calm": CALM}


def policy_of(name: str | None) -> TonePolicy:
    """이름으로 정책을 찾습니다(모르면 안전한 차분)."""
    return POLICIES.get(str(name or ""), CALM)


def choose_tone(topics: list[str] | None, modes: list[str] | None, cautions: list[str] | None,
                crisis: list[str] | None = None, setting: str = "auto", text: str = "") -> ToneName:
    """맥락 신호로 말투를 고릅니다(진단 아님 — 사용자가 직접 쓴 표현에서 켜진 신호만 사용).

    기본은 발랄(텐션 높은 응원)이고, 텐션을 올리면 상처가 되는 이야기만 차분입니다.

    Args:
        topics: 주제 코드(STUDY·SELF …).
        modes: 원하는 반응 코드(COMFORT_ONLY·START …).
        cautions: 주의 맥락 코드(BULLYING·GRIEF …).
        crisis: 위기 신호(있으면 추천 자체를 하지 않지만 방어적으로 차분).
        setting: QUOTE_REASON_TONE(auto | calm).
        text: 마스킹된 요약(몸·생김새 낱말 확인용).

    Returns:
        "playful" 또는 "calm".
    """
    try:
        t, m, c = set(topics or []), set(modes or []), set(cautions or [])
        if setting == "calm" or crisis or c & CALM_CAUTIONS or m & CALM_MODES or BODY_RE.search(text or ""):
            return "calm"
        if (c | m) & STUDY_ONLY and not t & STUDY_TOPICS:
            return "calm"
        # 걱정·실망·속상함: 응원이 어울리는 이야기인지 확인(가족이 얽히면 차분)
        soft = c & SOFT_CAUTIONS or m & SOFT_MODES or (c | m) & STUDY_ONLY
        cheerful = "FAMILY" not in t and (t & UPBEAT_TOPICS or m & LIGHT_MODES)
        return "calm" if soft and not cheerful else "playful"
    except Exception:  # 신호 모양이 이상해도 추천은 계속 — 안전한 쪽(차분)
        logger.warning("말투 결정 실패 — 차분으로", exc_info=True)
        return "calm"
    finally:
        logger.debug("말투 결정 setting=%s cautions=%s modes=%s", setting, cautions, modes)


def choose_angle(tone: str, topics: list[str] | None, modes: list[str] | None, cautions: list[str] | None) -> Angle:
    """발랄 안에서 상황에 맞는 연출을 고릅니다(차분은 늘 다독임).

    순서: 기죽음·실망 → 기 살리기 / 시작·걱정·막막 → 고민 순삭 / 사람 사이 → 내 편 / 공부 → 기 살리기 / 진로 → 고민 순삭 /
    그 밖(수학여행처럼 들뜬 이야기) → 찰떡 픽.
    """
    t, m, c = set(topics or []), set(modes or []), set(cautions or [])
    if tone != "playful":
        return "comfort"
    if m & {"EFFORT_DISAPPOINT"} or c & {"SELF_BLAME", "PRESSURE"} or "SELF" in t:
        return "pump"
    if m & {"START", "WORRY", "HOPE", "REST"}:
        return "clear"
    if t & {"FRIEND", "FAMILY"} or m & {"HELP", "BE_YOURSELF"}:
        return "ally"
    if t & STUDY_TOPICS:
        return "pump" if "STUDY" in t else "clear"
    return "pick"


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

    hard 위반(다시 고르기 → 그래도 위반이면 정책 대체 문장): 비속어·비하, 웃음 표시(ㅋ), 이모지 수 초과, 유행어 수 초과
    (차분은 0개), 철 지난 유행어, 존댓말(친구 반말이 깨짐), 분석·훈계 투, 결과 장담, 원문 비틀기.
    soft(고쳐서 통과): 차분 말투의 느낌표 → 마침표, 물결표(~)·하트 지우기, 느낌표 여러 개 → 하나.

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
        slang = sum(text.count(word) for word in SLANG) + len(SLANG_WORD_RE.findall(text))
        if slang > policy.max_slang:
            violations.append("SLANG" if policy.max_slang == 0 else "SLANG_MANY")
        if any(word in text for word in STALE_SLANG):
            violations.append("STALE_SLANG")
        if POLITE_RE.search(text):
            violations.append("POLITE")
        if any(word in text for word in PREACHY):
            violations.append("PREACHY")
        if PROMISE_RE.search(text):
            violations.append("PROMISE")
        if quote_text and rewrites_quote(text, quote_text):
            violations.append("QUOTE_REWRITE")
        sanitized = re.sub(r"!{2,}", "!", DECOR_RE.sub("", text)).strip()
        if sanitized != text:
            violations.append("DECOR")  # soft
        if not policy.allow_exclamation and "!" in sanitized:
            sanitized = sanitized.replace("!", ".")
            violations.append("EXCLAMATION")  # soft
        hard = {"PROFANITY", "LAUGH", "EMOJI", "SLANG", "SLANG_MANY", "STALE_SLANG", "POLITE", "PREACHY", "PROMISE",
                "QUOTE_REWRITE"}
        return ToneReport(ok=not (hard & set(violations)), violations=violations, sanitized=sanitized)
    except Exception:
        logger.exception("말투 검사 실패 — 안전하게 위반 처리")
        return ToneReport(ok=False, violations=["TONE_CHECK_ERROR"], sanitized=text)
