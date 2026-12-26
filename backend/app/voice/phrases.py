"""그림 놀이에서 글자가 늘 똑같은 AI 말 — 한 번 만든 소리를 다시 쓰기 위한 목록(2026-12-26).

왜 나누나:
    "아니라구? 음~ 그럼 힌트를 좀 줄래?" 같은 말은 누구에게나 글자까지 같은데, 매번 음성 모델에게 새로 읽히면 아이가
    2초쯤 기다리고 요금도 매번 듭니다. 이런 말만 떼어 소리를 다시 쓰고, 그림마다 달라지는 말은 지금처럼 새로 읽습니다.
개인정보:
    **아래 목록에 있는 말만** 보관합니다. 아이 말이 섞일 수 있는 문장(추측·정답 연결·되받기)은 목록에 없으므로
    소리로도 남지 않습니다.
고칠 때:
    문장은 원래 자리(drawing_phrases·drawing_state·drawing_graph)에서만 고칩니다. 여기는 그 상수를 모을 뿐이라 따로 고칠 것이
    없습니다. 짧은 말("야호, 맞혔다!")은 넣지 않습니다 — 한 글자만 다르게 적혀도 일치 검사에 걸리기 때문입니다.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from app.graphs.drawing_graph import SAFE_FALLBACK_GUESSES
from app.services import drawing_phrases as say
from app.services import drawing_state as state
from app.voice.text import letters, speakable

MIN_LETTERS = 8

# 낭독 이용권의 글은 speakable() 을 거친 글(물결표 없음·전화번호는 한글)이므로 목록도 같은 모양으로 맞춥니다
FIXED_LINES: tuple[str, ...] = tuple(line for line in map(speakable, (
    say.FIRST_OPENER, *say.QUESTIONS.values(), say.CLOSING, say.SKIP_REPLY, say.END_REPLY, say.BLOCKED_REPLY, say.SAFETY_REPLY,
    *state.ASK_HINT, state.ASK_REVEAL, state.STILL_HINT, state.STILL_REVEAL, *SAFE_FALLBACK_GUESSES)) if len(letters(line)) >= MIN_LETTERS)
# 긴 말부터 찾아야 짧은 말이 긴 말의 일부를 먼저 가져가지 않음. 앞뒤가 띄어쓰기·글의 끝일 때만(문장 가운데는 자르지 않음)
_FIXED_RE = re.compile(r"(?<!\S)(" + "|".join(re.escape(s) for s in sorted(FIXED_LINES, key=len, reverse=True)) + r")(?!\S)")


class Line(NamedTuple):
    """읽을 글 한 토막."""

    text: str
    fixed: bool


def split_lines(text: str) -> list[Line]:
    """읽을 글을 '늘 같은 말'과 '이번에만 나온 말'로 나눕니다(순서·글자는 그대로).

    Args:
        text: 낭독 이용권의 글.

    Returns:
        차례대로 읽을 토막. 늘 같은 말이 없으면 원래 글 하나.
    """
    parts = [(part.strip(), i % 2 == 1) for i, part in enumerate(_FIXED_RE.split(text))]
    lines = [Line(part, fixed) for part, fixed in parts if letters(part)]
    return lines or [Line(text, False)]
