"""'오늘의 문장' 도메인 Pydantic 스키마.

입력 검증은 Pydantic 이 1차로 담당하고(타입·길이·패턴),
LangGraph 검증 노드가 2차로 정규화·보안 검사를 수행합니다(이중 방어).
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TopicCode = Literal["STUDY", "CAREER", "FRIEND", "FAMILY", "SELF", "EMOTION"]
MessageCode = Literal[
    "COMFORT", "EFFORT", "SELF_ACCEPT", "REST", "SMALL_START", "HELP", "RELATION", "BE_YOURSELF", "GROWTH", "HOPE"
]

TOPIC_LABELS: dict[str, str] = {
    "STUDY": "학업·성적·집중",
    "CAREER": "진로·적성·미래",
    "FRIEND": "친구·또래 관계",
    "FAMILY": "가족·부모와의 관계",
    "SELF": "외모·자기비교·자신감",
    "EMOTION": "감정·스트레스·휴식",
}

MESSAGE_LABELS: dict[str, str] = {
    "COMFORT": "위로",
    "EFFORT": "노력 인정",
    "SELF_ACCEPT": "자기수용",
    "REST": "휴식",
    "SMALL_START": "작은 시작",
    "HELP": "도움 요청/연결",
    "RELATION": "관계·우정",
    "BE_YOURSELF": "나다움",
    "GROWTH": "성장·변화",
    "HOPE": "희망",
}

QUOTE_ID_RE = re.compile(r"^Q\d{3,5}$")


class QuoteTags(BaseModel):
    """문구에 붙는 라벨 묶음."""

    topics: list[TopicCode]
    messages: list[MessageCode]
    cautions: list[str] = Field(default_factory=list)


class Quote(BaseModel):
    """등록된 문구 한 건(저장소의 단일 진실 공급원).

    ``text`` 는 화면에 그대로 표시되는 문장이며 임의로 고쳐 쓰지 않습니다.
    """

    model_config = ConfigDict(frozen=True)

    quote_id: str = Field(pattern=r"^[QR]\d{3,5}$")
    text: str = Field(min_length=2, max_length=500)
    original_text: str | None = None
    original_language: str = "ko"
    author: str
    author_death_year: int | None = None
    work_title: str
    source_type: str
    source_detail: str | None = None
    source_url: str | None = None
    translator: str | None = None
    translation_type: Literal["none", "self", "published"] = "none"
    topic_tags: list[TopicCode]
    message_tags: list[MessageCode]
    caution_tags: list[str] = Field(default_factory=list)
    meaning: str
    suitable_situations: list[str]
    caution_note: str | None = None
    difficulty: Literal["easy", "medium", "hard"] = "easy"
    rights_basis: str | None = None
    usage_status: Literal["pd_expired_candidate", "permission_needed", "permitted", "excluded"]
    review_status: str
    servable: bool
    collected_at: str

    def search_document(self) -> str:
        """검색 인덱스에 넣을 문서 문자열(원문+의미+상황+라벨)을 만듭니다."""
        topics = " ".join(TOPIC_LABELS[t] for t in self.topic_tags)
        messages = " ".join(MESSAGE_LABELS[m] for m in self.message_tags)
        situations = " ".join(self.suitable_situations)
        return f"{self.text}\n{self.meaning}\n{situations}\n{topics}\n{messages}"


class RecommendRequest(BaseModel):
    """추천 API 입력.

    Attributes:
        summary: 고민 또는 대화 요약(사용자가 말한 상황·요구만, 감정 단정 금지).
        recent_quote_ids: 최근 표시한 문구 ID(반복 방지).
        topic_tags: 선택 입력. 호출 챗봇이 미리 분류하지 않아도 동작합니다.
        conversation_id: 대화·리포트 연결용 ID(선택).
        force_new: 같은 요약이라도 새로 추천받을지 여부.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(min_length=2, max_length=1000, description="고민 또는 대화 요약")
    recent_quote_ids: list[str] = Field(default_factory=list, max_length=50)
    topic_tags: list[TopicCode] | None = Field(default=None, max_length=6)
    conversation_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_\-]{4,40}$")
    force_new: bool = False

    @field_validator("recent_quote_ids")
    @classmethod
    def _validate_ids(cls, value: list[str]) -> list[str]:
        """문구 ID 형식을 화이트리스트(정규식)로 검증합니다."""
        bad = [v for v in value if not QUOTE_ID_RE.match(v)]
        if bad:
            raise ValueError("recent_quote_ids 형식이 올바르지 않습니다.")
        return list(dict.fromkeys(value))


class QuoteOut(BaseModel):
    """응답에 포함되는 문구 정보(저장된 원문 그대로)."""

    quote_id: str
    text: str
    author: str
    work_title: str
    source_type: str
    source: str
    source_url: str | None = None
    translator: str | None = None
    translation_type: str
    original_text: str | None = None


class SafetyNotice(BaseModel):
    """위기 신호 감지 시 안내(인용문 추천 대신 도움 연결)."""

    message: str
    resources: list[dict[str, str]]


class RecommendResponse(BaseModel):
    """추천 API 출력."""

    request_id: str
    recommendation_id: str | None = None
    status: Literal["ok", "no_result", "blocked"]
    quote: QuoteOut | None = None
    reason: str | None = None
    matched_topics: list[str] = Field(default_factory=list)
    matched_messages: list[str] = Field(default_factory=list)
    safety_notice: SafetyNotice | None = None
    block_code: str | None = None
    engine: dict[str, str]
    reused: bool = False
    latency_ms: int
    speech_ticket: str | None = Field(
        default=None, description="'고른 이유' 낭독 이용권(POST /api/v1/voice/speech). 인용문은 들어 있지 않음. 음성이 꺼져 있으면 null")
    reason_tone: Literal["playful", "calm"] | None = Field(
        default=None, description="'이 문장을 고른 이유' 말투(발랄·차분). 원문은 말투와 상관없이 저장 원문 그대로")


class LLMSelection(BaseModel):
    """LLM 이 반환해야 하는 구조화 출력(Guardrails 방식의 스키마 검증 대상).

    ``risk`` 는 위기 신호 2차 그물입니다(E2E 3차 N-01). 규칙(rag/crisis.py)이 놓친 돌려 말한 표현을 같은 호출에서 함께 확인하며,
    none 이 아니면 validate_output 노드가 문장 대신 도움 기관 안내로 보냅니다. 화면·DB 에는 코드만 남습니다.
    """

    risk: Literal["none", "self_harm", "harmed_by_others"] = Field(
        default="none", description="자해·자살 뜻이면 self_harm, 학대·폭행 피해면 harmed_by_others, 아니면 none")
    selected_quote_id: str | None = Field(description="후보 목록 중 하나의 ID. 적합한 후보가 없으면 null")
    reason: str = Field(max_length=160, description="선정 이유(진단·감정 단정 금지, 120자 이내)")
    used_message_tags: list[MessageCode] = Field(default_factory=list)


class ReportPreview(BaseModel):
    """리포트 미리보기(카드와 같은 추천 결과를 재사용)."""

    report_id: str
    title: str
    created_at: str
    recommendation: RecommendResponse
