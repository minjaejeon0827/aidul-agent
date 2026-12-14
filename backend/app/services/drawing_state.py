"""그림 놀이 대화 진행 상태 — 상태(State) 패턴.

놀이의 목적은 '정확히 맞히기'가 아니라 **아이가 자기 그림을 설명하고 힌트를 주고받는 말놀이**입니다.
그래서 틀리면 바로 다시 찍지 않고 먼저 힌트를 부탁하고, 정답을 들으면 그림 속 단서와 이어 주고,
마지막에 아이에게 한 번 더 말할 기회(마음에 드는 부분·그릴 때 기분)를 준 뒤 마무리합니다.

상태 전이(최대 추측 3번, 맞았는지는 아이가 정함):

    guessing ──맞았어──────────────▶ [정답 연결] ─▶ reflecting
       │ ──아니야(3번 미만)────────▶ awaiting_hint   "아니라구? 음~ 그럼 힌트를 좀 줄래?"
       │ ──아니야(3번째)───────────▶ awaiting_reveal "무엇을 그렸는지 알려 줄래?"
       │ ──힌트(바로 줌)───────────▶ [다시 추측] ─▶ guessing (3번째 뒤면 awaiting_reveal)
       │ ──정답 알려 주기──────────▶ [정답 연결] ─▶ reflecting
    awaiting_hint ──힌트/힌트 없이 다시──▶ [다시 추측] ─▶ guessing
       │ ──정답 알려 주기 / 맞았어(앞 추측)──▶ [정답 연결] ─▶ reflecting
    awaiting_reveal ──정답 알려 주기──▶ [정답 연결] ─▶ reflecting
    reflecting ──대답 / 다음에 말할래──▶ [마무리 말] ─▶ closed
    (어디서든) ──그만하기──▶ [마무리 말] ─▶ closed

상태 객체는 '무엇을 해야 하는지(Intent)'만 정하고, 실제 문장 만들기는 LangGraph 대화 그래프가 합니다
(상태 = 규칙, 그래프 = 실행 — 단일 책임). 허용 행동 목록(``allowed``)을 응답에 실어 화면·MCP 가 같은 규칙을 씁니다.
"""

from __future__ import annotations

import logging
from abc import ABC
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)

ACTIONS = ("correct", "wrong", "hint", "retry", "reveal", "reflect", "skip", "end")


class Intent(str, Enum):
    """상태 전이 뒤 대화 그래프가 할 일."""

    NONE = "none"  # 문장만 바꿈(템플릿)
    GUESS = "guess"  # 그림(+힌트)으로 다시 추측
    CONNECT = "connect"  # 정답과 그림 단서를 이어 주기
    REFLECT = "reflect"  # 아이의 마무리 대답에 반응 + 마무리 말
    CLOSE = "close"  # 마무리 말만


@dataclass
class GameContext:
    """세션 컨텍스트(상태 객체가 다루는 데이터). Redis/메모리에 JSON 으로 TTL 동안만 보관합니다."""

    session_id: str
    owner: str = ""
    status: str = "guessing"
    round: int = 1
    max_rounds: int = 3
    guesses: list[dict] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    observations: list[str] = field(default_factory=list)
    answer: str | None = None
    answer_phrase: str | None = None
    elements: list[str] = field(default_factory=list)
    outcome: str | None = None
    question: str | None = None
    question_type: str = "favorite"
    message: str = ""
    consent: bool = False
    turn_no: int = 0
    transcript: list[dict] = field(default_factory=list)
    image_deleted: bool = False

    def to_dict(self) -> dict[str, Any]:
        """직렬화(JSON 저장용)."""
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GameContext:
        """역직렬화. 모르는 키는 버려 옛 세션도 읽습니다(배포 중 진행 중인 놀이 보호)."""
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @property
    def guesses_used(self) -> int:
        """지금까지 한 추측 수."""
        return len(self.guesses)

    @property
    def last_subject(self) -> str | None:
        """마지막 추측의 대상(맞았어 → 정답으로 씀)."""
        if not self.guesses:
            return None
        last = self.guesses[-1]
        return str(last.get("subject") or last.get("guess") or "") or None


@dataclass(frozen=True)
class Transition:
    """상태 전이 결과."""

    intent: Intent = Intent.NONE
    finished: bool = False


class InvalidAction(ValueError):
    """지금 상태에서 할 수 없는 행동(409 로 안내)."""


ASK_HINT = ("아니라구? 음~ 그럼 힌트를 좀 줄래?", "또 아니라구? 히잉~ 힌트 하나만 더 줄래?")
ASK_REVEAL = "우와, 세 번 다 못 맞혔네! 너무 궁금해~ 무엇을 그렸는지 알려 줄래?"
STILL_HINT = "힌트를 알려 주면 다시 맞혀 볼게! 힌트 없이 다시 맞혀 봐도 좋아."
STILL_REVEAL = "무엇을 그렸는지 알려 줄래? 그만하고 싶으면 '그만하기'를 눌러도 괜찮아."


class GameState(ABC):
    """상태 인터페이스. 하위 상태는 ``allowed`` 와 필요한 처리기만 바꿉니다."""

    name: str = "base"
    allowed: tuple[str, ...] = ("end",)
    finished: bool = False

    def handle(self, ctx: GameContext, action: str) -> Transition:
        """행동을 처리합니다(템플릿 메서드: 허용 검사 → 처리기).

        Raises:
            InvalidAction: 지금 상태에서 허용되지 않는 행동.
        """
        if action not in self.allowed:
            raise InvalidAction(f"{self.name} 상태에서는 '{action}' 을(를) 할 수 없어요.")
        handler = getattr(self, f"on_{action}")
        transition: Transition = handler(ctx)
        logger.debug("그림 놀이 상태 %s --%s--> %s (%s)", self.name, action, ctx.status, transition.intent.value)
        return transition

    # 기본 처리기(하위 상태가 필요한 것만 덮어씀)
    def on_end(self, ctx: GameContext) -> Transition:
        """그만하기: 마무리 말로 닫습니다(정답이 없으면 outcome=ended)."""
        ctx.outcome = ctx.outcome or "ended"
        ctx.status = ClosedState.name
        return Transition(Intent.CLOSE, finished=True)

    def _to_connect(self, ctx: GameContext, outcome: str) -> Transition:
        ctx.outcome = outcome
        ctx.status = ReflectingState.name
        return Transition(Intent.CONNECT)


class GuessingState(GameState):
    """AI 가 추측을 말하고 아이의 반응을 기다림."""

    name = "guessing"
    allowed = ("correct", "wrong", "hint", "reveal", "end")

    def on_correct(self, ctx: GameContext) -> Transition:
        ctx.answer = ctx.last_subject
        return self._to_connect(ctx, "correct")

    def on_wrong(self, ctx: GameContext) -> Transition:
        if ctx.guesses_used >= ctx.max_rounds:
            ctx.status = AwaitingRevealState.name
            ctx.message = ASK_REVEAL
            return Transition()
        ctx.status = AwaitingHintState.name
        ctx.message = ASK_HINT[min(ctx.guesses_used, len(ASK_HINT)) - 1]
        return Transition()

    def on_hint(self, ctx: GameContext) -> Transition:
        """'틀렸어' 없이 바로 힌트를 준 경우: 힌트로 다시 추측(기회가 남았을 때)."""
        if ctx.guesses_used >= ctx.max_rounds:
            ctx.status = AwaitingRevealState.name
            ctx.message = ASK_REVEAL
            return Transition()
        ctx.round += 1
        return Transition(Intent.GUESS)

    def on_reveal(self, ctx: GameContext) -> Transition:
        return self._to_connect(ctx, "revealed")


class AwaitingHintState(GameState):
    """틀렸다고 들은 뒤 힌트를 기다림(다시 찍지 않고 아이가 말하게 함)."""

    name = "awaiting_hint"
    allowed = ("hint", "retry", "reveal", "correct", "wrong", "end")

    def on_hint(self, ctx: GameContext) -> Transition:
        ctx.status = GuessingState.name
        ctx.round += 1
        return Transition(Intent.GUESS)

    def on_retry(self, ctx: GameContext) -> Transition:
        """힌트 없이 다시 맞혀 봐."""
        return self.on_hint(ctx)

    def on_wrong(self, ctx: GameContext) -> Transition:
        ctx.message = STILL_HINT
        return Transition()

    def on_correct(self, ctx: GameContext) -> Transition:
        """앞 추측이 사실 맞았다고 늦게 알려 준 경우."""
        ctx.answer = ctx.last_subject
        return self._to_connect(ctx, "correct")

    def on_reveal(self, ctx: GameContext) -> Transition:
        return self._to_connect(ctx, "revealed")


class AwaitingRevealState(GameState):
    """세 번 모두 틀린 뒤 정답을 기다림."""

    name = "awaiting_reveal"
    allowed = ("reveal", "wrong", "hint", "end")

    def on_reveal(self, ctx: GameContext) -> Transition:
        return self._to_connect(ctx, "revealed")

    def on_wrong(self, ctx: GameContext) -> Transition:
        ctx.message = STILL_REVEAL
        return Transition()

    def on_hint(self, ctx: GameContext) -> Transition:
        return self.on_wrong(ctx)


class ReflectingState(GameState):
    """정답과 그림을 이어 준 뒤 마무리 질문(마음에 드는 부분 / 그릴 때 기분)의 대답을 기다림."""

    name = "reflecting"
    allowed = ("reflect", "skip", "end")

    def on_reflect(self, ctx: GameContext) -> Transition:
        ctx.status = ClosedState.name
        return Transition(Intent.REFLECT, finished=True)

    def on_skip(self, ctx: GameContext) -> Transition:
        ctx.status = ClosedState.name
        return Transition(Intent.CLOSE, finished=True)


class ClosedState(GameState):
    """마무리됨(세션은 곧 지워짐)."""

    name = "closed"
    allowed = ()
    finished = True


STATES: dict[str, GameState] = {s.name: s for s in (GuessingState(), AwaitingHintState(), AwaitingRevealState(),
                                                    ReflectingState(), ClosedState())}
# 옛 이름(배포 전 세션) → 새 상태
LEGACY = {"correct": "closed", "revealed": "closed", "ended": "closed"}


def state_of(ctx: GameContext) -> GameState:
    """컨텍스트의 현재 상태 객체."""
    return STATES[LEGACY.get(ctx.status, ctx.status)]


def allowed_actions(ctx: GameContext) -> list[str]:
    """지금 할 수 있는 행동(화면 버튼·MCP 안내용). 추측 기회가 없으면 힌트는 빼고 보여 줍니다."""
    actions = list(state_of(ctx).allowed)
    if ctx.status == GuessingState.name and ctx.guesses_used >= ctx.max_rounds:
        actions = [a for a in actions if a != "hint"]
    if ctx.status == AwaitingRevealState.name:
        actions = [a for a in actions if a in ("reveal", "end")]
    if ctx.status == AwaitingHintState.name:
        actions = [a for a in actions if a != "wrong"]
    return actions
