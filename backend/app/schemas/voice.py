"""음성 기능 Pydantic 스키마."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class VoiceInfo(BaseModel):
    """화면이 음성 버튼을 그릴 때 쓰는 정보."""

    features: dict[str, bool] = Field(description="화면별 사용 가능 여부(quote·drawing)")
    stt_model: str
    tts_model: str
    sample_rate: int = Field(description="소리 형식: PCM16 모노, 이 주파수")
    max_seconds: int = Field(description="받아쓰기 연결 하나의 최대 시간(넘으면 화면이 이어서 다시 연결)")
    message: str | None = Field(default=None, description="쓸 수 없을 때 보여 줄 안내")


class SpeechRequest(BaseModel):
    """낭독 요청 — 추천·그림 놀이 응답의 ``speech_ticket`` 만 받습니다(글은 받지 않음)."""

    model_config = ConfigDict(extra="forbid")

    ticket: str = Field(min_length=20, max_length=6000)


class DictationStart(BaseModel):
    """받아쓰기 WebSocket 의 첫 메시지."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["start"]
    token: str = Field(min_length=10, max_length=4096, description="로그인 토큰(주소에 넣지 않음 — 접속 기록에 남지 않게)")
    feature: Literal["quote", "drawing"]
