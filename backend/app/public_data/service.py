"""공공 데이터 서비스(Facade) — 라우터가 쓰는 '참고'·지역 센터 찾기.

    for_recommendation(rec_id) : 저장된 추천(마스킹 요약·주제·문장)을 다시 읽어 '참고' 카드(LangGraph)
    for_drawing(words)         : 그림 놀이가 끝났을 때 정답·추측 단어 → 저장된 주니어 직업 목록과 비교(외부로 안 보냄)
    youth_centers(region)      : 고른 시·도의 청소년상담복지센터(짧은 이름 → 정식 이름 순으로 시도)
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from app.core.errors import ServiceError
from app.graphs.reference_graph import ReferenceGraphBuilder, card_of, sanitize_cards
from app.public_data import catalog
from app.public_data.gateway import OpenApiGateway
from app.public_data.references import REGIONS, RefPlan

logger = logging.getLogger(__name__)

CENTER_TTL = timedelta(days=7)


class PublicDataService:
    """'참고'와 지역 센터 찾기."""

    def __init__(self, settings: Any, gateway: OpenApiGateway, store: Any, quotes: Any, guard_chain: Any,
                 tokenizer: Any) -> None:
        """관문·저장소(추천 기록)·문구 서비스·그림 단어 가드·형태소 분석기."""
        self.settings = settings
        self.gateway = gateway
        self.store = store
        self.quotes = quotes
        self.enabled = bool(getattr(settings, "public_data_references", True))
        self.graph = ReferenceGraphBuilder(gateway, gateway.repo, guard_chain, tokenizer,
                                           float(getattr(settings, "public_data_reference_timeout_s", 6.0))).build()

    async def for_recommendation(self, recommendation_id: str) -> dict[str, Any]:
        """저장된 추천의 '참고'.

        Raises:
            ServiceError: 추천이 없으면 404.
        """
        record = await self.store.arun("get_recommendation", recommendation_id)
        if not record:
            raise ServiceError(404, "NOT_FOUND", "추천 결과를 찾을 수 없어요.")
        if not self.enabled:
            return {"cards": [], "enabled": False}
        from app.rag.context import SAFETY_REASON, analyze_context

        quote = self.quotes.quotes.get(record["quote_id"]) if record.get("quote_id") else None
        signals = analyze_context(str(record.get("masked_summary") or ""))  # 이미 PII 마스킹된 요약
        if record.get("reason") == SAFETY_REASON and not signals.crisis:  # 규칙은 놓치고 AI 가 본 위험 신호도 상담센터 안내로
            signals.crisis = ["SELF_HARM"]
        state = await self.graph.ainvoke({"kind": "recommendation", "record": record, "quote": quote,
                                          "signals": signals, "trace": []})
        return {"cards": state.get("cards", []), "enabled": True}

    async def for_drawing(self, words: list[str]) -> dict[str, Any]:
        """그림 놀이 '참고' — 단어는 저장하지도 외부로 보내지도 않습니다."""
        if not self.enabled:
            return {"cards": [], "enabled": False}
        state = await self.graph.ainvoke({"kind": "drawing", "words": words, "trace": []})
        return {"cards": state.get("cards", []), "enabled": True}

    async def youth_centers(self, region: str) -> dict[str, Any]:
        """고른 시·도의 청소년상담복지센터(최대 30곳).

        Raises:
            ServiceError: 모르는 지역(422)·키 없음(503).
        """
        if region not in REGIONS:
            raise ServiceError(422, "REGION_INVALID", "지역을 목록에서 골라 주세요.")
        if not self.gateway.has_key("youth_center"):
            raise ServiceError(503, "API_KEY_MISSING", "청소년상담복지센터 Open API 키가 아직 설정되지 않았어요. 1388 로 전화해 주세요.")
        plan = RefPlan("youth_center", f"{REGIONS[region]} 청소년상담복지센터", "센터에 전화하기 전에 운영 시간을 확인해 주세요.",
                       "youth_center")
        result = None
        for name in (region, REGIONS[region]):  # API 가 짧은 이름·정식 이름 중 무엇을 받든
            try:
                result = await asyncio.wait_for(
                    self.gateway.fetch("youth_center", {"ctpvNm": name, "pageNo": "1", "numOfRows": "30"},
                                       caller="reference", query_ttl=CENTER_TTL),
                    timeout=float(getattr(self.settings, "public_data_reference_timeout_s", 6.0)) + 4)
            except asyncio.TimeoutError as exc:
                raise ServiceError(504, "UPSTREAM_TIMEOUT", "센터 목록을 가져오는 데 시간이 오래 걸려요. 1388 로 전화해 주세요.") from exc
            if result.items:
                break
        items = (result.items if result else [])[:30]
        card = card_of(plan, "youth_center", items, as_of=result.fetched_at if result else None,
                       stale=bool(result and result.stale), license_note=result.license_note if result else "")
        cards = sanitize_cards([card])
        return {"region": region, "region_label": REGIONS[region],
                "card": cards[0] if cards else {**card, "items": []}, "service": catalog.info("youth_center").service}
