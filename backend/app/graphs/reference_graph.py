"""'참고'(공공 데이터) LangGraph — 오늘의 문장·무슨 그림일까? 화면 아래에 붙는 공공 Open API 정보를 만듭니다.

    START ─ validate_request ──(stop)──▶ END        검증 노드: 차단된 추천·빈 단어는 멈춤. 그림 단어는 가드 체인
                │                                  (입력 검증 → 인젝션 → PII → 유해성/위기)을 통과한 것만
                ▼
          plan_references                          규칙 표(app/public_data/references.py)로 카드 계획
                ▼
          fetch_references                         관문(OpenApiGateway)·저장된 항목에서 가져오기(시간 제한, 일부 실패 허용)
                ▼
          validate_output ─▶ END                   검증 노드: HTML 제거(nh3)·https 링크만·개인정보 패턴 항목 제외·
                                                    길이 제한·출처(Open API 서비스 이름·기관·이용 조건) 필수

이 그래프는 추천·추측 결과를 바꾸지 않습니다(별도 요청으로 화면이 따로 부름). 실패하면 빈 '참고'를 돌려줍니다.

2026-12-20: 화면에 보인 항목은 '데이터 활용'(오늘의 문장 - '참고' · 무슨 그림일까? - '참고')으로 뒤에서 기록합니다
(「공공 데이터」 게시판의 '데이터 활용' 칸 — 응답을 기다리게 하지 않음, 실패해도 '참고'는 그대로).
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Any, TypedDict

import nh3
from langgraph.graph import END, START, StateGraph

from app.graphs.common import logged_node
from app.public_data import catalog
from app.public_data.references import (
    RefPlan,
    match_tokens,
    plans_for_drawing,
    plans_for_recommendation,
)

logger = logging.getLogger(__name__)

MAX_ITEMS = 5
# 개인 정보로 보이는 값(주민번호·이메일·휴대전화)이 든 항목은 화면에 내보내지 않음. 기관 대표번호(지역번호)는 허용
PERSONAL = (re.compile(r"(?<!\d)\d{6}\s*-\s*[1-8]\d{6}(?!\d)"), re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]"),
            re.compile(r"(?<!\d)01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}(?!\d)"))
TOKEN = re.compile(r"^[가-힣A-Za-z]{2,12}$")


class ReferenceState(TypedDict, total=False):
    """그래프 상태."""

    kind: str  # recommendation | drawing
    record: dict[str, Any]
    quote: Any
    signals: Any
    words: list[str]
    tokens: tuple[str, ...]
    plans: list[RefPlan]
    cards: list[dict[str, Any]]
    stop: bool
    trace: list[dict[str, Any]]


def plain(text: Any, limit: int) -> str:
    """HTML·제어문자 제거 후 길이 제한(Stored XSS 방어 — nh3 로 태그를 모두 지움)."""
    cleaned = nh3.clean(str(text or ""), tags=set())
    cleaned = re.sub(r"[\x00-\x1f]", " ", cleaned)
    cleaned = cleaned.replace("&amp;", "&").replace("&lt;", "‹").replace("&gt;", "›").replace("&quot;", '"')
    return re.sub(r"\s+", " ", cleaned).strip()[:limit]


def card_of(plan: RefPlan, source: str, items: list[dict[str, Any]], *, as_of: datetime | None, stale: bool,
            license_note: str = "") -> dict[str, Any]:
    """카드 한 장(출처 정보 포함)."""
    meta = catalog.info(source)
    rows = []
    seen: set[tuple[str, str]] = set()
    for item in items:
        title, subtitle, url = catalog.describe(source, item)
        key = (re.sub(r"\s+", "", title), re.sub(r"\s+", "", subtitle))
        if key in seen:  # E2E 2차 F-12: 진로심리검사 목록에 같은 검사(직업흥미검사(H))가 두 번 보였음
            continue
        seen.add(key)
        rows.append({"title": title, "subtitle": subtitle, "url": url})
    return {"key": plan.key, "title": plan.title, "description": plan.description, "source": source,
            "number": meta.number, "service": meta.service, "provider": meta.provider,
            "license_note": license_note, "as_of": as_of.isoformat(timespec="seconds") if as_of else None,
            "stale": stale, "items": rows, "finder": None}


def sanitize_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """출력 검증(그래프의 validate_output 노드와 지역 센터 찾기가 함께 씀).

    - 출처(Open API 서비스 이름·기관)를 못 밝히는 카드는 버림
    - 제목·설명은 HTML 을 모두 지운 평문, 길이 제한
    - 링크는 https 만
    - 주민번호·이메일·휴대전화 패턴이 보이는 항목은 버림(기관 대표번호는 허용)
    """
    safe: list[dict[str, Any]] = []
    for card in cards:
        try:
            if not card.get("service") or not card.get("provider"):
                continue
            items = []
            for item in card.get("items") or []:
                title, subtitle = plain(item.get("title"), 120), plain(item.get("subtitle"), 160)
                if not title or any(p.search(f"{title} {subtitle}") for p in PERSONAL):
                    continue
                items.append({"title": title, "subtitle": subtitle, "url": catalog.safe_url(item.get("url"))})
            if not items and not card.get("finder"):
                continue
            safe.append({**card, "title": plain(card.get("title"), 60), "description": plain(card.get("description"), 200),
                         "license_note": plain(card.get("license_note"), 160), "items": items[:MAX_ITEMS]})
        except Exception:
            logger.exception("참고 카드 검증 실패 — 그 카드는 버림")
    return safe


class ReferenceGraphBuilder:
    """'참고' 그래프 조립기(빌더)."""

    def __init__(self, gateway: Any, repo: Any, guard_chain: Any, tokenizer: Any, timeout_s: float = 6.0) -> None:
        """관문·저장소(없으면 None)·그림 단어 가드 체인·형태소 분석기·시간 제한."""
        self.gateway = gateway
        self.repo = repo
        self.guards = guard_chain
        self.tokenizer = tokenizer
        self.timeout_s = timeout_s
        self._usage_tasks: set[asyncio.Task[Any]] = set()

    # ── 노드 ──
    async def validate_request(self, state: ReferenceState) -> dict:
        """검증 노드: 차단된 추천은 멈추고, 그림 단어는 가드 체인을 통과한 명사만 남깁니다(원문은 기록하지 않음)."""
        if state.get("kind") == "recommendation":
            record = state.get("record") or {}
            return {"stop": record.get("status") == "blocked"}
        tokens: list[str] = []
        for word in (state.get("words") or [])[:6]:
            text = str(word or "")[:40]
            if not text.strip():
                continue
            try:
                checked = await self.guards.run(text)
            except Exception:
                logger.exception("참고 단어 가드 실패 — 그 단어는 버림")
                continue
            if checked.verdict != "pass":
                continue  # 인젝션·개인정보(마스킹)·유해/위기 단어는 쓰지 않음
            try:
                nouns = self.tokenizer.nouns(checked.text)
            except Exception:
                logger.warning("형태소 분석 실패 — 띄어쓰기로 나눔", exc_info=True)
                nouns = checked.text.split()
            for noun in [*nouns, checked.text.replace(" ", "")]:
                if TOKEN.match(noun) and noun not in tokens:
                    tokens.append(noun)
        return {"tokens": tuple(tokens[:10]), "stop": not tokens}

    async def plan_references(self, state: ReferenceState) -> dict:
        """규칙 표로 카드 계획."""
        if state.get("kind") == "recommendation":
            return {"plans": plans_for_recommendation(state.get("record") or {}, state.get("quote"), state.get("signals"))}
        return {"plans": plans_for_drawing(state.get("tokens") or ())}

    async def fetch_references(self, state: ReferenceState) -> dict:
        """카드마다 가져오기(동시에, 전체 시간 제한). 한 장이 실패해도 나머지는 보여 줍니다."""
        plans = state.get("plans") or []
        if not plans:
            return {"cards": []}
        tasks = [asyncio.ensure_future(self._one(plan, state)) for plan in plans]
        done, pending = await asyncio.wait(tasks, timeout=self.timeout_s)
        for task in pending:
            task.cancel()
        if pending:
            logger.warning("참고 %d장은 시간 제한(%.1f초)을 넘어 빼고 보여 줘요.", len(pending), self.timeout_s)
        cards = []
        for task in tasks:  # 계획 순서 유지
            if task in done and not task.cancelled() and task.exception() is None and task.result():
                cards.append(task.result())
            elif task in done and not task.cancelled() and task.exception() is not None:
                logger.warning("참고 카드 실패: %s", type(task.exception()).__name__)
        usage = [card.pop("_usage") for card in cards if "_usage" in card]
        if usage:
            self._record_usage("drawing_reference" if state.get("kind") == "drawing" else "quote_reference", usage)
        return {"cards": cards}

    def _record_usage(self, usage_type: str, usage: list[dict[str, Any]]) -> None:
        """보인 항목의 데이터 활용 기록(뒤에서, 최선을 다해)."""
        if self.repo is None or not hasattr(self.repo, "record_usage"):
            return
        ids = [int(i) for u in usage for i in u.get("ids", [])]
        keys = [(str(u["dataset"]), str(k)) for u in usage if u.get("dataset") for k in u.get("keys", [])]
        try:
            task = asyncio.ensure_future(asyncio.to_thread(self.repo.record_usage, usage_type, ids, keys))
            self._usage_tasks.add(task)
            task.add_done_callback(self._usage_tasks.discard)
        except Exception:  # 기록 실패가 '참고'를 막지 않게
            logger.warning("참고 데이터 활용 기록 예약 실패", exc_info=True)

    async def _one(self, plan: RefPlan, state: ReferenceState) -> dict[str, Any] | None:
        """카드 한 장."""
        if plan.finder:
            card = card_of(plan, plan.source, [], as_of=None, stale=False,
                           license_note=self._license(plan.source))
            card["finder"] = {"regions": list(_regions())}
            return card
        if plan.match_url:
            if self.repo is None:
                return None
            item = await asyncio.to_thread(self.repo.item_by_url, plan.match_url)
            if not item:
                return None
            seen = item.get("last_seen_at_utc")
            as_of = seen.replace(tzinfo=timezone.utc) if isinstance(seen, datetime) else None
            card = card_of(plan, str(item["source"]), [item["payload"]], as_of=as_of, stale=False,
                           license_note=str(item.get("license_note") or ""))
            card["_usage"] = {"ids": [item["item_id"]] if item.get("item_id") else []}
            return card
        if not self.gateway.has_key(plan.source):
            return None  # 키가 없으면 그 카드는 빼고(연동 상태에서 안내)
        result = await self.gateway.fetch(plan.source, plan.params, caller="reference", query_ttl=plan.query_ttl)
        if plan.tokens:
            # 서버 안에서만 비교: 방금 받은 1쪽 + 예열(warmup)로 저장해 둔 다른 쪽 항목까지
            pool_items = list(result.items)
            if self.repo is not None:
                stored = await asyncio.to_thread(self.repo.items_in_dataset,
                                                 catalog.dataset_of(plan.source, plan.params), 2000)
                pool_items += [row["payload"] for row in stored if isinstance(row.get("payload"), dict)]
            items = match_tokens(pool_items, plan.tokens, plan.source)
        else:
            items = plan.select(result.items)
        if not items:
            return None
        card = card_of(plan, plan.source, items, as_of=result.fetched_at, stale=result.stale,
                       license_note=result.license_note)
        card["_usage"] = {"dataset": catalog.dataset_of(plan.source, plan.params),
                          "keys": [catalog.item_key(plan.source, item) for item in items[:MAX_ITEMS]]}
        return card

    @staticmethod
    def _license(source: str) -> str:
        """카드 이용 조건(클라이언트 license_note 와 같음 — 키가 없어도 보여 줌)."""
        from app.openapi_clients.clients import ALL_CLIENTS

        for cls in ALL_CLIENTS:
            if getattr(cls, "source", None) == source:
                return str(getattr(cls, "license_note", "") or "")
        return ""

    async def validate_output(self, state: ReferenceState) -> dict:
        """검증 노드: 화면에 내보내기 전 정리(HTML 제거·https 링크만·개인정보 패턴 항목 제외·출처 필수)."""
        return {"cards": sanitize_cards(state.get("cards") or [])}

    @staticmethod
    def _route(state: ReferenceState) -> str:
        """멈춤 여부."""
        return "stop" if state.get("stop") else "go"

    def build(self):  # type: ignore[no-untyped-def]
        """그래프를 컴파일합니다(다른 그래프와 같은 방식 — 노드 래퍼 타입은 LangGraph 오버로드와 맞지 않아 검사 제외)."""
        g = StateGraph(ReferenceState)
        g.add_node("validate_request", logged_node("reference.validate_request")(self.validate_request))
        g.add_node("plan_references", logged_node("reference.plan")(self.plan_references))
        g.add_node("fetch_references", logged_node("reference.fetch")(self.fetch_references))
        g.add_node("validate_output", logged_node("reference.validate_output")(self.validate_output))
        g.add_edge(START, "validate_request")
        g.add_conditional_edges("validate_request", self._route, {"stop": END, "go": "plan_references"})
        g.add_edge("plan_references", "fetch_references")
        g.add_edge("fetch_references", "validate_output")
        g.add_edge("validate_output", END)
        return g.compile()


def _regions() -> list[dict[str, str]]:
    """지역 선택 목록."""
    from app.public_data.references import REGIONS

    return [{"code": short, "label": full} for short, full in REGIONS.items()]
