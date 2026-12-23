"""OpenAI gpt-6-luna 공급자(LangChain ``ChatOpenAI``).

- gpt-6-luna 는 텍스트·이미지 입력과 구조화 출력을 지원하므로 두 기능을 한 모델로 처리합니다.
- ``with_structured_output(PydanticModel)`` 로 JSON 스키마를 강제합니다.
- 타임아웃·재시도는 클라이언트 수준에서 제한해 Model DoS·비용 폭주를 막습니다.
"""

from __future__ import annotations

import base64
import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage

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

# LLM 에 보내는 후보 필드(내부 점수·코드는 보내지 않음 — 데이터 최소화)
PUBLIC_KEYS = ("quote_id", "text", "meaning", "messages", "situations", "caution_note")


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
                "candidates": json.dumps([{k: c.get(k) for k in PUBLIC_KEYS} for c in ctx.candidates],
                                         ensure_ascii=False, indent=1),
            }
            result = await self._selector.ainvoke(payload)
            return result if isinstance(result, LLMSelection) else LLMSelection.model_validate(result)
        except Exception:
            logger.exception("gpt 문구 선택 실패")
            raise
        finally:
            logger.info("gpt 문구 선택 후보=%d 말투=%s 연출=%s", len(ctx.candidates), ctx.tone, ctx.angle)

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
