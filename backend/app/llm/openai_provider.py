"""OpenAI gpt-6-luna 공급자(LangChain ``ChatOpenAI``).

- gpt-6-luna 는 텍스트·이미지 입력과 구조화 출력을 지원하므로 두 기능을 한 모델로 처리합니다.
- ``with_structured_output(PydanticModel)`` 로 JSON 스키마를 강제합니다.
- 타임아웃·재시도는 클라이언트 수준에서 제한해 Model DoS·비용 폭주를 막습니다.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from openai import BadRequestError

from app.core.config import Settings
from app.llm.base import (
    CONNECT_HUMAN,
    CONNECT_SYSTEM,
    GUESS_HUMAN,
    GUESS_SYSTEM,
    REFLECT_HUMAN,
    REFLECT_SYSTEM,
    ConnectContext,
    GuessContext,
    LLMProvider,
    ReflectContext,
    SelectionContext,
    select_prompt,
)
from app.llm.tone import ANGLE_LABELS, policy_of
from app.schemas.drawing import LLMConnection, LLMGuess, LLMReflection
from app.schemas.quotes import LLMSelection

logger = logging.getLogger(__name__)

# LLM 에 보내는 후보 필드(내부 점수·코드는 보내지 않음 — 데이터 최소화). 빈 값은 빼서 짧게 보냄
PUBLIC_KEYS = ("quote_id", "text", "meaning", "messages", "situations", "caution_note", "seen")


def compact_candidates(candidates: list[dict]) -> str:
    """후보 목록을 짧은 JSON 으로 만듭니다(빈 칸·들여쓰기 없음 — 읽을 글자가 줄어 응답이 빨라짐)."""
    rows = [{k: c[k] for k in PUBLIC_KEYS if c.get(k)} for c in candidates]
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


class OpenAIProvider(LLMProvider):
    """OpenAI 기반 공급자."""

    def __init__(self, settings: Settings) -> None:
        from langchain_openai import ChatOpenAI

        self.name = settings.openai_model
        self._llm = ChatOpenAI(
            model=settings.openai_model,
            api_key=settings.openai_api_key.get_secret_value(),
            base_url=settings.openai_base_url,
            timeout=settings.openai_timeout_s,
            max_retries=2,
            reasoning_effort=settings.openai_reasoning_effort,
        )
        self._selector = select_prompt | self._llm.with_structured_output(LLMSelection, method="json_schema")
        # '오늘의 문장' 고르기만 빠른 처리(service_tier=fast)로 — 같은 모델·같은 답 품질, 이 호출의 요금만 2배(E2E 3차 N-07).
        # 계정·모델이 받아 주지 않으면(400) 일반 처리로 바꿔 계속합니다(추천이 멈추지 않게).
        self._fast_selector: Any = None
        if getattr(settings, "openai_select_service_tier", "auto") == "fast":
            self._fast_selector = select_prompt | self._llm.model_copy(update={"service_tier": "fast"}).with_structured_output(
                LLMSelection, method="json_schema")
        self._guesser = self._llm.with_structured_output(LLMGuess, method="json_schema")
        self._connector = self._llm.with_structured_output(LLMConnection, method="json_schema")
        self._reflector = self._llm.with_structured_output(LLMReflection, method="json_schema")
        # 이미지 해상도(auto/low/high). low 는 싸지만 512px 로 줄여 보므로 복잡한 그림에서 단서를 놓치기 쉬움 → 평가로 정함
        self._detail = getattr(settings, "drawing_vision_detail", "auto")

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:
        """후보 목록에서 문구 ID 를 고릅니다."""
        try:
            payload = {
                "summary": ctx.summary,
                "topics": ", ".join(ctx.topics) or "-",
                "modes": ", ".join(ctx.modes) or "-",
                "cautions": ", ".join(ctx.cautions) or "-",
                "tone": policy_of(ctx.tone).prompt_label,  # '고른 이유' 말투(코드가 정함 — llm/tone.py)
                "angle": ANGLE_LABELS.get(ctx.angle, ANGLE_LABELS["comfort"]),
                "candidates": compact_candidates(ctx.candidates),
            }
            result = await self._select(payload)
            return result if isinstance(result, LLMSelection) else LLMSelection.model_validate(result)
        except Exception:
            logger.exception("gpt 문구 선택 실패")
            raise
        finally:
            logger.info("gpt 문구 선택 후보=%d 말투=%s 연출=%s", len(ctx.candidates), ctx.tone, ctx.angle)

    async def _select(self, payload: dict[str, str]) -> Any:
        """빠른 처리로 부르고, 받아 주지 않는 계정이면 일반 처리로 바꿔 한 번 더 부릅니다."""
        if self._fast_selector is not None:
            try:
                return await self._fast_selector.ainvoke(payload)
            except BadRequestError as exc:
                if "service_tier" not in str(exc):
                    raise
                logger.warning("빠른 처리(service_tier=fast)를 쓸 수 없는 계정 — 일반 처리로 계속해요")
                self._fast_selector = None
        return await self._selector.ainvoke(payload)

    def _image_part(self, image_png: bytes) -> dict:
        """그림 이미지 메시지 조각(정제된 JPEG/PNG — 메타데이터·파일명 없음)."""
        mime = "image/jpeg" if image_png.startswith(b"\xff\xd8\xff") else "image/png"
        data_url = f"data:{mime};base64," + base64.b64encode(image_png).decode()
        return {"type": "image_url", "image_url": {"url": data_url, "detail": self._detail}}

    async def guess_drawing(self, ctx: GuessContext) -> LLMGuess:
        """그림 추측(비전 입력). 파일명은 보내지 않습니다(평가 공정성·개인정보)."""
        try:
            text = GUESS_HUMAN.format(
                round=ctx.round, max_rounds=ctx.max_rounds,
                previous=" / ".join(ctx.previous_guesses) or "없음",
                observations=" / ".join(ctx.observations) or "아직 없음",
                hint=" / ".join(ctx.hints) or "없음")
            if ctx.fix_note:
                text += f"\n(다시 써 줘: {ctx.fix_note})"
            human = HumanMessage(content=[{"type": "text", "text": text}, self._image_part(ctx.image_png)])
            result = await self._guesser.ainvoke([SystemMessage(content=GUESS_SYSTEM), human])
            return result if isinstance(result, LLMGuess) else LLMGuess.model_validate(result)
        except Exception:
            logger.exception("gpt 그림 추측 실패")
            raise

    async def connect_answer(self, ctx: ConnectContext) -> LLMConnection:
        """정답과 그림 단서 잇기(비전 입력)."""
        try:
            content: list[str | dict] = [{"type": "text", "text": CONNECT_HUMAN.format(
                correct="예" if ctx.correct else "아니오", observations=" / ".join(ctx.observations) or "없음",
                answer=ctx.answer)}]
            if ctx.image_png:
                content.append(self._image_part(ctx.image_png))
            result = await self._connector.ainvoke([SystemMessage(content=CONNECT_SYSTEM), HumanMessage(content=content)])
            return result if isinstance(result, LLMConnection) else LLMConnection.model_validate(result)
        except Exception:
            logger.exception("gpt 정답 연결 실패")
            raise

    async def reflect_reply(self, ctx: ReflectContext) -> LLMReflection:
        """마무리 질문 대답 반응(텍스트만 — 그림은 이미 지웠음)."""
        try:
            human = HumanMessage(content=REFLECT_HUMAN.format(question=ctx.question, answer=ctx.answer_phrase or "-",
                                                              child=ctx.child_text))
            result = await self._reflector.ainvoke([SystemMessage(content=REFLECT_SYSTEM), human])
            return result if isinstance(result, LLMReflection) else LLMReflection.model_validate(result)
        except Exception:
            logger.exception("gpt 마무리 반응 실패")
            raise
