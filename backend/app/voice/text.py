"""음성과 글 사이의 순수 함수 모음(외부 호출 없음 — 시험하기 쉬움).

- ``speakable``       : 화면 글 → 읽기 좋은 글(이모지·장식 제거, 전화번호를 한 글자씩).
- ``clean_transcript``: 받아쓴 글 정리(제어문자·프롬프트 되뇜 제거, 길이 제한).
- ``TranscriptGate``  : 음성 모델이 정해 준 글을 그대로 읽는지 실시간으로 확인.

왜 일치 검사가 필요한가:
    gpt-realtime-2.1-mini 는 '글자를 그대로 읽는 TTS'가 아니라 '대화하는 음성 모델'이라 지시를 어기고
    인사말을 붙이거나 말을 바꿀 수 있습니다(SDK 문서도 instructions 는 "not guaranteed" 라고 적음).
    화면 글은 LangGraph 검증 노드를 통과한 글이므로, 소리가 그 글과 달라지면 검증을 우회하는 셈입니다.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from difflib import SequenceMatcher

logger = logging.getLogger(__name__)

EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
DIGIT_NAMES = dict(zip("0123456789", "공일이삼사오육칠팔구", strict=True))
# 한 글자씩 읽어야 하는 번호: 도움 전화(3~4자리 중 정해진 것)와 하이픈이 있는 전화번호
PHONE_RE = re.compile(r"(?<![\d.])(?:\d{2,4}-\d{3,4}(?:-\d{4})?|1388|112|117|119|109|1577|1366)(?!\d|\.\d)")
CONTROL_RE = re.compile(r"[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
MAX_SPEECH_CHARS = 400  # 그림 놀이 정답 연결(130자) + 마무리 질문 + 여유
MAX_TRANSCRIPT_CHARS = 1000


def speakable(text: str) -> str:
    """화면 글을 소리 내어 읽기 좋은 글로 바꿉니다(뜻은 그대로).

    Args:
        text: 화면에 나간 AI 글.

    Returns:
        이모지·물결표를 뺀 글. 도움 전화번호는 한 글자씩(1388 → 일삼팔팔).
    """
    out = EMOJI_RE.sub("", unicodedata.normalize("NFC", text or ""))
    out = PHONE_RE.sub(lambda m: "".join(DIGIT_NAMES.get(ch, " ") for ch in m.group(0)), out)
    out = CONTROL_RE.sub(" ", out.replace("~", "").replace("·", ", ").replace("—", ", "))
    return re.sub(r"\s+", " ", out).strip()[:MAX_SPEECH_CHARS]


def letters(text: str) -> str:
    """비교용: 글자·숫자만(띄어쓰기·문장부호 무시, 숫자는 한 글자씩 한글로)."""
    norm = unicodedata.normalize("NFKC", text or "").lower()
    return "".join(DIGIT_NAMES.get(ch, ch) for ch in norm if unicodedata.category(ch)[0] in ("L", "N"))


def clean_transcript(text: str, prompt: str = "") -> str:
    """받아쓴 글을 정리합니다.

    전사 모델은 잡음만 들어오면 안내 문장(prompt)을 그대로 뱉는 일이 있어(커뮤니티 보고) 같은 글이면 버립니다.

    Args:
        text: 전사 결과.
        prompt: 세션에 준 안내 문장.

    Returns:
        제어문자를 뺀 한 줄 글(되뇜이면 빈 문자열).
    """
    out = re.sub(r"\s+", " ", CONTROL_RE.sub(" ", unicodedata.normalize("NFC", text or ""))).strip()
    got, hint = letters(out), letters(prompt)
    if hint and len(got) >= 8 and got in hint:
        logger.info("받아쓰기 결과가 안내 문장과 같아 버림 글자=%d", len(got))
        return ""
    return out[:MAX_TRANSCRIPT_CHARS]


class TranscriptGate:
    """낭독 일치 검사 — 모델이 말하는 내용(전사 조각)이 정해 준 글의 앞부분과 같은지 봅니다.

    소리 조각은 ``ready`` 가 될 때까지 잡아 두었다가 한꺼번에 내보냅니다. 전사 조각은 소리보다 먼저(또는 함께)
    오므로 기다리는 시간은 거의 없습니다.

    Attributes:
        expected: 읽어야 할 글(글자만).
        heard: 지금까지 들은 글(글자만).
    """

    OPEN_AFTER = 6  # 이만큼(또는 전체) 맞으면 소리를 내보내기 시작
    MIN_PREFIX = 0.75  # 앞부분 일치율이 이보다 낮으면 다른 말
    MIN_FINAL = 0.85  # 끝까지 들은 뒤 전체 일치율 기준

    def __init__(self, text: str) -> None:
        self.expected = letters(text)
        self.heard = ""

    def feed(self, delta: str) -> None:
        """전사 조각을 더합니다."""
        self.heard += letters(delta)

    @property
    def ready(self) -> bool:
        """소리를 내보내도 되는지(앞부분을 확인했는지)."""
        return len(self.heard) >= min(self.OPEN_AFTER, len(self.expected)) and not self.diverged

    @property
    def diverged(self) -> bool:
        """정해 준 글과 다른 말을 하고 있는지."""
        n = len(self.heard)
        if n < min(self.OPEN_AFTER, len(self.expected)):
            return False
        if n > len(self.expected) * 1.3 + 6:  # 글을 다 읽고 덧붙이는 중
            return True
        return SequenceMatcher(None, self.heard, self.expected[: n + 2], autojunk=False).ratio() < self.MIN_PREFIX

    def score(self) -> float:
        """전체 일치율(0~1)."""
        if not self.expected:
            return 0.0
        return SequenceMatcher(None, self.heard, self.expected, autojunk=False).ratio()

    @property
    def passed(self) -> bool:
        """끝까지 들은 뒤 합격인지."""
        return self.score() >= self.MIN_FINAL
