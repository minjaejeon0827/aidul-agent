"""후보 문장 선별의 데이터 모양 — LLM 구조화 출력(Pydantic)과 단계 사이에 넘기는 값(dataclass).

LLM 출력 스키마에는 숫자 범위·길이 제약을 넣지 않습니다(Structured Outputs 가 지원하지 않는 키워드가 있어
요청이 거절될 수 있음). 대신 ``clean_verdict`` 가 받은 뒤 코드로 자르고 걸러냅니다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.store import CAUTION_LABELS
from app.schemas.quotes import MESSAGE_LABELS, TOPIC_LABELS

Stage = Literal["rule_rejected", "rejected", "needs_human", "passed", "promoted", "approved", "human_rejected"]
STAGE_LABELS: dict[str, str] = {
    "rule_rejected": "규칙 제외", "rejected": "AI 제외", "needs_human": "사람 확인 필요", "passed": "AI 통과(등록 대기)",
    "promoted": "추천 후보 등록(사람 검토 전)", "approved": "사람 승인", "human_rejected": "사람 제외",
}
REASON_LABELS: dict[str, str] = {
    "too_short": "너무 짧음", "too_long": "너무 김", "translation_needed": "번역 필요(원문이 한국어가 아님)",
    "rights_review": "이용 범위 확인 필요", "archaic": "옛한글·한자", "sensitive": "민감 표현", "pii": "개인정보",
    "crisis": "위기 표현", "boilerplate": "본문 외 문장", "fragment": "문장이 끝나지 않음", "hard": "어려움",
    "story_scene": "소설 속 장면·등장인물(홀로 읽으면 뜻이 안 통함)",
    "no_page": "출처 글 정보 없음", "pool_full": "추천 후보 수 상한", "judge_drop": "AI 판정 제외",
    "judge_human": "AI 가 사람 확인 요청", "low_score": "AI 점수 기준 미달", "unsafe": "안전 점수 기준 미달",
    "no_label": "주제·메시지 라벨 없음", "judge_failed": "AI 판정 실패",
}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f<>]")


@dataclass(frozen=True)
class PageInfo:
    """후보 문장이 나온 게시판 글(crawl_work_pages + crawl_page_meta + crawl_works)."""

    page_id: int
    url: str
    name: str
    language: str
    author: str
    work: str
    rights: str
    source_type: str = "literature"
    usage_status: str = "public_domain"
    api: str = ""
    author_death_year: int | None = None


@dataclass
class CandidateRow:
    """선별할 후보 문장 1건(quote_candidates)."""

    candidate_id: int
    text: str
    author: str
    work_title: str
    source_name: str
    source_url: str
    collected_at: date | None = None
    page: PageInfo | None = None


@dataclass
class Screened:
    """규칙 검사 결과."""

    row: CandidateRow
    stage: str  # passed(다음 단계로) | rule_rejected | needs_human
    reasons: list[str] = field(default_factory=list)
    difficulty: float = 0.0


@dataclass
class Verdict:
    """AI 판정 + 라벨 초안(코드로 정리한 뒤)."""

    candidate_id: int
    stage: str  # passed | rejected | needs_human
    score: float
    scores: dict[str, float]
    reason: str
    topics: list[str]
    messages: list[str]
    cautions: list[str]
    meaning: str
    situations: list[str]
    engine: str
    reasons: list[str] = field(default_factory=list)

    def judge_json(self) -> dict[str, Any]:
        """candidate_reviews.judge 에 남길 값."""
        return {"scores": self.scores, "reason": self.reason[:120]}

    def labels_json(self) -> dict[str, Any]:
        """candidate_reviews.labels 에 남길 값."""
        return {"topics": self.topics, "messages": self.messages, "cautions": self.cautions,
                "meaning": self.meaning, "situations": self.situations}


class LLMVerdict(BaseModel):
    """LLM 이 문장 하나에 대해 돌려주는 판정·라벨 초안(Structured Outputs)."""

    model_config = ConfigDict(extra="forbid")

    id: int = Field(description="입력 문장의 id 그대로")
    easy: float = Field(description="중학생이 사전 없이 바로 이해할 수 있는 정도 0~1")
    comfort: float = Field(description="고민하는 청소년에게 위로·용기·생각할 거리가 되는 정도 0~1")
    standalone: float = Field(description="앞뒤 맥락 없이 이 문장만 읽어도 뜻이 통하는 정도 0~1")
    safe: float = Field(description="오해·상처·위험·차별·정치적 주장 소지가 없는 정도 0~1(1 = 안전)")
    decision: Literal["keep", "drop", "human"] = Field(description="keep 추천 후보로 · drop 제외 · human 사람 확인 필요")
    reason: str = Field(description="판정 이유 한 문장(40자 안팎)")
    topics: list[str] = Field(description="주제 코드 1~2개: STUDY CAREER FRIEND FAMILY SELF EMOTION")
    messages: list[str] = Field(description="메시지 코드 1~2개: COMFORT EFFORT SELF_ACCEPT REST SMALL_START HELP "
                                            "RELATION BE_YOURSELF GROWTH HOPE")
    cautions: list[str] = Field(description="이 문장을 피해야 할 상황 코드 0~3개: GRIEF PRESSURE FAMILY_CONFLICT "
                                            "UNSAFE_HOME BULLYING SELF_BLAME EXHAUSTION TOXIC_POSITIVITY CLEAR_CAUSE")
    meaning: str = Field(description="문장의 뜻을 쉬운 말로 한 문장(60자 안팎, 감정 단정·훈계 없이, '~라는 말.'로 끝냄)")
    situations: list[str] = Field(description="이 문장이 어울리는 청소년 상황 1~3개(각 30자 안팎)")


class LLMVerdictBatch(BaseModel):
    """판정 묶음."""

    model_config = ConfigDict(extra="forbid")

    items: list[LLMVerdict]


def _clip(value: Any) -> float:
    """0~1 로 자름(숫자가 아니면 0)."""
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def clean_text(value: Any, limit: int) -> str:
    """LLM 이 쓴 짧은 글: 제어문자·꺾쇠 제거, 공백 정리, 길이 제한(화면·프롬프트에 그대로 들어가므로)."""
    text = _CONTROL.sub("", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def score_of(scores: dict[str, float]) -> float:
    """종합 점수 = 쉬움 0.3 + 위로 0.3 + 홀로 읽힘 0.2 + 안전 0.2."""
    return round(0.3 * scores["easy"] + 0.3 * scores["comfort"] + 0.2 * scores["standalone"] + 0.2 * scores["safe"], 3)


def clean_verdict(item: LLMVerdict, engine: str, min_score: float) -> Verdict:
    """LLM 판정 → 코드 검증(모르는 코드 제거·점수 자르기·기준 적용)."""
    scores = {k: _clip(getattr(item, k)) for k in ("easy", "comfort", "standalone", "safe")}
    topics = [t for t in dict.fromkeys(item.topics) if t in TOPIC_LABELS][:2]
    messages = [m for m in dict.fromkeys(item.messages) if m in MESSAGE_LABELS][:2]
    cautions = [c for c in dict.fromkeys(item.cautions) if c in CAUTION_LABELS][:3]
    situations = [s for s in (clean_text(x, 40) for x in item.situations[:3]) if s]
    meaning = clean_text(item.meaning, 120)
    score = score_of(scores)
    reasons: list[str] = []
    if item.decision == "drop":
        reasons.append("judge_drop")
    elif item.decision == "human":
        reasons.append("judge_human")
    if scores["safe"] < 0.8:
        reasons.append("unsafe")
    if score < min_score:
        reasons.append("low_score")
    if not topics or not messages or not meaning or not situations:
        reasons.append("no_label")
    if not reasons:
        stage = "passed"
    elif reasons == ["judge_human"] or (item.decision == "human" and "unsafe" not in reasons):
        stage = "needs_human"
    else:
        stage = "rejected"
    return Verdict(candidate_id=int(item.id), stage=stage, score=score, scores=scores,
                   reason=clean_text(item.reason, 120), topics=topics, messages=messages, cautions=cautions,
                   meaning=meaning, situations=situations, engine=engine, reasons=reasons)
