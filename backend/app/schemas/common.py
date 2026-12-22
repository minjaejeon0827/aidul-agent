"""공통 스키마(인증·작업 큐·헬스체크)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class TokenResponse(BaseModel):
    """OAuth2 토큰 응답."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class JobCreateResponse(BaseModel):
    """비동기 작업 접수 응답(202). 사용자는 '처리 중' 메시지를 먼저 받습니다."""

    job_id: str
    status: Literal["queued", "processing"]
    message: str
    status_url: str


class JobStatusResponse(BaseModel):
    """작업 상태 조회 응답."""

    job_id: str
    job_type: str
    status: Literal["queued", "processing", "done", "failed"]
    progress: int = Field(ge=0, le=100)
    download_url: str | None = None
    error: str | None = None


class CardJobRequest(BaseModel):
    """카드 이미지 생성 작업 요청."""

    recommendation_id: str = Field(pattern=r"^rec_[a-f0-9]{16}$")


class EvalJobRequest(BaseModel):
    """평가 작업 요청."""

    suite: Literal["quotes", "drawing", "all"] = "all"


class HealthResponse(BaseModel):
    """헬스체크 응답."""

    status: Literal["ok", "degraded"]
    version: str
    components: dict[str, Any] = Field(description="배포 확인용 저장소 종류(store·session_store)만")
