"""'오늘의 문장' 라우터."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request

from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.core.security import CurrentPrincipal, Principal
from app.routers.deps import current_request_id, get_container
from app.schemas.quotes import QuoteOut, RecommendRequest, RecommendResponse, ReportPreview, TopicCode
from app.services.container import Container

router = APIRouter(prefix="/api/v1", tags=["quotes"])
Dep = Annotated[Container, Depends(get_container)]


@router.post("/quotes/recommend", response_model=RecommendResponse, summary="상황 맞춤 문구 추천")
@limiter.limit(get_settings().rate_limit_recommend)
async def recommend(request: Request, body: RecommendRequest, principal: CurrentPrincipal, c: Dep) -> RecommendResponse:
    """고민·대화 요약과 최근 표시 문구 ID 를 받아 문구 ID·원문·저자·작품명·출처·선정 이유를 반환합니다.

    - 적합한 후보가 없거나 위기 신호가 있으면 ``status=no_result`` (위기 시 ``safety_notice`` 포함)
    - 보안 정책 위반 입력은 ``status=blocked``
    """
    return await _with_speech(await c.quotes.recommend(body, current_request_id()), principal, c)


async def _with_speech(res: RecommendResponse, principal: Principal, c: Container) -> RecommendResponse:
    """'고른 이유' 낭독 이용권을 붙입니다(웹 화면 사용자만 — MCP·서비스 호출에는 붙이지 않음).

    인용문은 넘기지 않고 '빼야 할 글'로만 알려 줍니다. 위기 안내·결과 없음은 소리로 읽지 않습니다(주변에 들리지 않게).
    """
    if principal.kind == "user" and res.status == "ok" and res.quote:
        res.speech_ticket = await c.voice.ticket(res.reason, "quote", principal.subject, res.request_id,
                                                 quote_text=res.quote.text)
    return res


@router.get("/recommendations/{recommendation_id}", response_model=RecommendResponse, summary="저장된 추천 조회(재추천 없음)")
async def get_recommendation(principal: CurrentPrincipal, c: Dep,
                             recommendation_id: str = Path(pattern=r"^rec_[a-f0-9]{16}$")) -> RecommendResponse:
    """카드·리포트 화면을 다시 열 때 같은 결과를 재사용합니다."""
    return await c.quotes.get_recommendation(recommendation_id, current_request_id())


@router.post("/recommendations/{recommendation_id}/report", response_model=ReportPreview, summary="리포트에 연결")
async def create_report(principal: CurrentPrincipal, c: Dep,
                        recommendation_id: str = Path(pattern=r"^rec_[a-f0-9]{16}$")) -> ReportPreview:
    """추천 결과를 리포트에 연결하고 미리보기를 반환합니다."""
    return await c.quotes.create_report(recommendation_id, current_request_id())


@router.get("/reports/{report_id}", response_model=ReportPreview, summary="리포트 미리보기")
async def get_report(principal: CurrentPrincipal, c: Dep,
                     report_id: str = Path(pattern=r"^rep_[a-f0-9]{16}$")) -> ReportPreview:
    """리포트 미리보기(카드와 같은 추천 결과)."""
    return await c.quotes.get_report(report_id, current_request_id())


@router.get("/quotes/{quote_id}", response_model=QuoteOut, summary="문구 단건 조회")
async def get_quote(principal: CurrentPrincipal, c: Dep, quote_id: str = Path(pattern=r"^Q\d{3,5}$")) -> QuoteOut:
    """서비스 가능 문구만 조회됩니다."""
    return c.quotes.get_quote(quote_id)


@router.get("/quotes", summary="문구 검색(관리·MCP 용)")
async def search_quotes(principal: CurrentPrincipal, c: Dep,
                        keyword: Annotated[str | None, Query(max_length=20, pattern=r"^[0-9A-Za-z가-힣\s]+$")] = None,
                        topic: TopicCode | None = None,
                        limit: Annotated[int, Query(ge=1, le=50)] = 10) -> dict:
    """키워드·주제로 등록 문구를 찾습니다(추천 로직과 별개)."""
    return {"items": c.quotes.search(keyword, topic, limit)}
