"""'무슨 그림일까?' 도메인 Pydantic 스키마.

대화 흐름(상태 이름): guessing → (아니야) awaiting_hint → guessing … → (정답) reflecting → closed.
세 번 모두 틀리면 awaiting_reveal. 결과(outcome)는 correct(AI 가 맞힘) · revealed(아이가 알려 줌) ·
ended(그만하기) · safety(걱정되는 말 → 어른 안내) 중 하나입니다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

GameStatus = Literal["guessing", "awaiting_hint", "awaiting_reveal", "reflecting", "closed"]
Outcome = Literal["correct", "revealed", "ended", "safety"]
Action = Literal["correct", "wrong", "hint", "retry", "reveal", "reflect", "skip", "end"]


class FeedbackRequest(BaseModel):
    """아이의 반응. ``hint`` 일 때만 hint_text 가 필요합니다. ``retry`` = 힌트 없이 다시 맞혀 봐."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    feedback: Literal["correct", "wrong", "hint", "retry"]
    hint_text: str | None = Field(default=None, max_length=100)


class RevealRequest(BaseModel):
    """아이가 알려 주는 정답(대상·장면·상상 이야기 모두 그대로 받아들임)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    answer_text: str = Field(min_length=1, max_length=100)


class ReflectRequest(BaseModel):
    """마무리 질문(마음에 드는 부분 / 그릴 때 기분)에 대한 아이의 대답. ``skip`` 이면 '다음에 말할래'."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    answer_text: str | None = Field(default=None, max_length=100)
    skip: bool = False


class GuessTurn(BaseModel):
    """추측 한 번의 기록."""

    round: int
    guess: str
    subject: str = ""
    clues: list[str] = Field(default_factory=list)
    hint_used: bool = False


class DialogueTurn(BaseModel):
    """화면에 보여 줄 대화 한 줄(이 세션 동안만, 저장 여부와 무관)."""

    speaker: Literal["ai", "child"]
    kind: str
    text: str


class DrawingSessionResponse(BaseModel):
    """그림 놀이 세션 상태."""

    session_id: str
    status: GameStatus
    outcome: Outcome | None = None
    round: int
    max_rounds: int
    message: str = Field(description="AI 가 지금 하는 말(추측·힌트 부탁·정답 연결·마무리)")
    question: str | None = Field(default=None, description="마무리 질문(정답 연결 뒤에만)")
    guesses: list[GuessTurn]
    turns: list[DialogueTurn] = Field(default_factory=list)
    answer: str | None = Field(default=None, description="정답(그림 이름으로 다듬은 것)")
    elements: list[str] = Field(default_factory=list, description="정답과 이어 준 그림 속 단서")
    allowed_actions: list[Action] = Field(default_factory=list, description="지금 할 수 있는 행동(버튼)")
    can_hint: bool
    engine: dict[str, str]
    image_stored: bool = False
    image_deleted: bool = False
    latency_ms: int
    speech_ticket: str | None = Field(
        default=None, description="지금 AI 가 하는 말 전부의 낭독 이용권(POST /api/v1/voice/speech). 음성이 꺼져 있으면 null")


class LLMGuess(BaseModel):
    """비전 LLM 구조화 출력 — 추측."""

    guess: str = Field(min_length=2, max_length=60, description="아이에게 건네는 짧은 추측 질문(보이는 단서 포함)")
    subject: str = Field(default="", max_length=30, description="추측한 대상·장면(명사구) 예: 다리가 많은 동물을 태운 기차")
    clues: list[str] = Field(default_factory=list, max_length=4, description="이번 추측에 쓴, 그림에서 실제로 보이는 단서")
    ack: str = Field(default="", max_length=30, description="힌트를 받았을 때 짧은 반응 예: 아~ 바다 동물이구나!")
    observations: list[str] = Field(default_factory=list, max_length=6,
                                    description="(첫 추측) 그림에서 보이는 것 — 색·모양·위치를 넣은 짧은 말")


class LLMConnection(BaseModel):
    """비전 LLM 구조화 출력 — 정답과 그림 단서 잇기."""

    answer_phrase: str = Field(default="", max_length=40, description="정답을 그림 이름으로 다듬은 말")
    elements: list[str] = Field(default_factory=list, max_length=3, description="정답과 관련해 실제로 보이는 것 2~3개")
    message: str = Field(default="", max_length=130, description="'아~ ○○를 그린 거였구나! … 여기 △△도 있고, □□도 있네!'")


class LLMReflection(BaseModel):
    """LLM 구조화 출력 — 마무리 질문 대답에 대한 반응."""

    message: str = Field(min_length=2, max_length=80, description="아이 말을 되받아 주는 짧은 반응(해석·평가 없이)")
