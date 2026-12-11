"""공공 Open API 를 자동 발견에서 쓰는 다리(Adapter) — 공유(만료)저작물·국립중앙도서관·국회 연설 회의록·외교부 연설문.

웹 서버의 Open API 클라이언트(app/openapi_clients/clients.py)는 비동기 호출·캐시를 쓰지만, 자동 발견은 별도 프로세스에서
차례로 부르고 호출 기록(crawl_api_calls)을 남겨야 합니다. 그래서 요청 만들기(build_request)·파라미터 검증·결과 정규화(normalize)는
같은 클래스를 그대로 쓰고, 실제 호출만 예의 바른 호출기(PoliteApiClient)로 합니다. 연동 상태 점검과 같은 명세·같은 오류 판별입니다.

인증키는 쿼리에만 들어가고, 호출 기록(target)에는 사람이 읽는 대상 이름만 남깁니다(httpx 로그의 키는 http.py 필터가 가림).
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup

from app.core.errors import ServiceError
from crawler.discovery.http import PoliteApiClient
from crawler.discovery.models import normalize_name

logger = logging.getLogger("crawler.discovery")

# Open API 결과 오류 코드 → 대시보드 실패 사유 코드
ERROR_REASON = {"UPSTREAM_AUTH": "auth_failed", "UPSTREAM_QUOTA": "rate_limited", "UPSTREAM_PARAM": "http_4xx",
                "UPSTREAM_ERROR": "http_5xx", "UPSTREAM_FORMAT": "parse_error", "UPSTREAM_XML": "parse_error",
                "UPSTREAM_HTTP": "http_4xx"}
ASSEMBLY_APIS = {"assembly_policy": ("대통령", "대통령시정연설"), "assembly_inaugural": ("대통령", "대통령취임연설"),
                 "assembly_guest": ("외빈", "외빈연설")}
MOFA_BOARD = "https://www.mofa.go.kr/www/brd/m_20140/list.do"  # 외교부 장관 연설문 게시판(파일 주소가 없을 때 원문 링크)


class OpenApiBridge:
    """app.openapi_clients 의 클라이언트를 동기·기록 호출로 쓰는 다리."""

    def __init__(self, settings: Any, polite: PoliteApiClient, registry: Any = None, sink: Any = None) -> None:
        """settings 로 레지스트리(키·상세기능 경로)를 만듭니다.

        Args:
            sink: 공공 데이터 기록기(app.public_data.repository.PublicDataRecorder). 주면 호출 1번을
                openapi_calls 에도 남기고 응답 항목을 중복 검사 후 openapi_items 에 저장합니다(「공공 데이터」 탭).
                없으면 예전처럼 crawl_api_calls 만 남습니다.
        """
        if registry is None:
            from app.openapi_clients.registry import OpenApiRegistry

            registry = OpenApiRegistry(settings)
        self.registry = registry
        self.polite = polite
        self.sink = sink

    def has_key(self, source: str) -> bool:
        """그 Open API 의 인증키가 설정됐는지."""
        client = self.registry.clients.get(source)
        return bool(client and client.api_key)

    def fetch(self, source: str, params: dict[str, Any], purpose: str, target: str) -> list[dict] | None:
        """한 번 호출해 정규화된 목록을 돌려줍니다. 키가 없으면 '건너뜀(key_missing)', 실패하면 None."""
        from app.openapi_clients.xml_json import AUTH_ERROR_CODES, gateway_error

        client = self.registry.clients[source]
        if not client.api_key:
            self.polite.skip(source, purpose, target, "key_missing")
            self._share(source, params, None)
            return None
        try:
            url, query = client.build_request(client.validate_params(params))
        except ServiceError as exc:
            self.polite.skip(source, purpose, target, ERROR_REASON.get(exc.code, "error"))
            self._share(source, params, None)
            return None
        holder: dict[str, list[dict]] = {}

        def error_of(data: Any) -> str | None:
            payload = data if isinstance(data, dict) else {"data": data}
            gw = gateway_error(payload)
            if gw:
                return "auth_failed" if gw[0] in AUTH_ERROR_CODES else "rate_limited" if gw[0] in {"22", "23"} else "http_4xx"
            try:
                holder["items"] = client.normalize(payload)[0]
                return None
            except ServiceError as exc:
                return ERROR_REASON.get(exc.code, "error")

        data = self.polite.get_json(source, purpose, url, query, target, error_of=error_of)
        items = None if data is None else holder.get("items", [])
        self._share(source, params, items)
        return items

    def _share(self, source: str, params: dict[str, Any], items: list[dict] | None) -> None:
        """방금 남긴 호출 기록(polite.calls[-1])을 공공 데이터 표에도 남깁니다. 실패해도 수집은 계속합니다."""
        if self.sink is None or not self.polite.calls:
            return
        try:
            from app.public_data import catalog
            from app.public_data.gateway import params_hash
            from app.public_data.repository import CallRecord

            call = self.polite.calls[-1]
            if call.api != source:
                return
            clean = {k: str(v) for k, v in params.items() if v not in (None, "")}
            client = self.registry.clients[source]
            record = CallRecord(source, catalog.dataset_of(source, clean), "crawler", call.status, call.reason,
                                call.http_status, call.duration_ms, call.response_format,
                                params_hash(source, clean)[:16], call.called_at)
            self.sink.record(record, items or [], clean, client.license_note, str(client.api_key or ""))
        except Exception:
            logger.exception("공공 데이터 기록 실패(수집은 계속) source=%s", source)


class ExpiredWorksClient:
    """한국저작권위원회 공유(만료)저작물 목록에서 저작자(와 작품)를 찾습니다 — 한국 작가 만료 근거의 두 번째 경로."""

    def __init__(self, bridge: OpenApiBridge) -> None:
        """다리를 받습니다."""
        self.bridge = bridge

    def find_author(self, author: str, title: str = "") -> str | None:
        """목록에 저작자가 있으면 짧은 근거 문장, 없으면 None. 응답 칸 이름이 바뀌어도 되도록 값 전체에서 이름을 찾습니다."""
        items = self.bridge.fetch("copyright_expired", {"authorNameKor": author[:60], "pageNo": "1", "numOfRows": "20"},
                                  "verify", f"{author} 공유(만료)저작물")
        if not items:
            return None
        want, work = normalize_name(author), normalize_name(title)
        matched = [i for i in items if any(normalize_name(str(v)) == want for v in i.values() if isinstance(v, str))]
        if not matched:
            return None
        titled = [i for i in matched if work and any(work in normalize_name(str(v)) for v in i.values()
                                                     if isinstance(v, str))]
        return f"저작자 '{author}' {len(matched)}건" + (" · 작품명 일치" if titled else "")


@dataclass
class OfficialItem:
    """공식 Open API 에서 받은 연설 한 건(2단계 확인 전 후보)."""

    api: str
    source_type: str
    speaker: str
    title: str
    organization: str
    url: str
    date: str | None
    language: str
    mode: str  # pdf(국회 회의록 PDF) | openapi(응답 본문을 그대로 씀)
    selector: str  # pdf: speaker:<발언자 표시> · openapi: text
    text: str = ""  # openapi 모드 본문(2단계에서 받은 것 — 4단계 수집기가 정제)
    translation: str = "original"
    evidence: dict[str, Any] = field(default_factory=dict)


def html_to_text(html: str) -> str:
    """외교부 API content(HTML 태그 포함 가능) → 문단을 빈 줄로 나눈 글."""
    soup = BeautifulSoup(html or "", "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    blocks = [b.get_text(" ", strip=True) for b in soup.find_all(["p", "div", "li"]) if not b.find(["p", "div", "li"])]
    text = "\n\n".join(b for b in blocks if b) or soup.get_text("\n", strip=True)
    return re.sub(r"[ \t ]+", " ", text).strip()


class OfficialSpeechFinder:
    """공식 연설을 Open API 로 찾습니다(LLM 없음, 원출처·권리 근거가 분명한 길)."""

    def __init__(self, bridge: OpenApiBridge, eraco: list[str], per_run: int) -> None:
        """대수 목록(제22대, 제21대 …)과 한 번에 가져올 수."""
        self.bridge = bridge
        self.eraco = [e for e in eraco if e] or ["제22대"]
        self.per_run = max(1, per_run)

    def find(self, known_urls: set[str]) -> list[OfficialItem]:
        """외교부 연설문 → 국회 연설 회의록 순서로 아직 모르는 연설을 per_run 건까지."""
        from crawler.discovery.models import url_hash

        out: list[OfficialItem] = []
        for item in self.mofa() + self.assembly():
            if url_hash(item.url) in known_urls:
                continue
            out.append(item)
            if len(out) >= self.per_run:
                break
        return out

    def mofa(self) -> list[OfficialItem]:
        """16. 외교부 연설문 — 응답에 본문이 있어 페이지를 따로 받지 않습니다."""
        rows = self.bridge.fetch("mofa_speech", {"pageNo": "1", "numOfRows": str(min(self.per_run * 3, 30))}, "search",
                                 "외교부 연설문 최근 목록") or []
        items: list[OfficialItem] = []
        for row in rows:
            title = str(row.get("title") or "").strip()
            text = html_to_text(str(row.get("content") or ""))
            if not title or len(text) < 80:
                continue
            date = str(row.get("updt_date") or "")[:10] or None
            speaker = str(row.get("speecher") or "외교부 장관").strip()[:100]
            file_url = str(row.get("file_url") or "").strip()
            digest = hashlib.sha1(f"{title}|{date}".encode(), usedforsecurity=False).hexdigest()[:12]
            url = file_url if file_url.startswith("https://") else f"{MOFA_BOARD}#speech-{digest}"
            translated = bool(re.search(r"비공식\s*국문|국문\s*번역|번역본", title))
            items.append(OfficialItem("mofa_speech", "speech", speaker, title[:200], "외교부", url, date, "ko", "openapi",
                                      "text", text, "institution_translation" if translated else "original",
                                      {"api": "mofa_speech", "file_url": file_url or None}))
        return items

    def assembly(self) -> list[OfficialItem]:
        """15·17·18. 국회 연설 포함 회의록 — 회의록 PDF 에서 연설자 부분만 수집합니다."""
        items: list[OfficialItem] = []
        for api, (speaker, kind) in ASSEMBLY_APIS.items():
            for eraco in self.eraco:
                rows = self.bridge.fetch(api, {"ERACO": eraco, "pIndex": "1", "pSize": "5"}, "search",
                                         f"{kind} 포함 회의록 {eraco}")
                if rows is None:
                    break  # 키 없음·실패면 이 API 의 다른 대수도 건너뜀
                for row in rows:
                    url = str(row.get("DOWN_URL") or "").strip()
                    if not url.startswith("https://"):
                        continue
                    date = str(row.get("CONF_DT") or "")[:10] or None
                    title = (f"{row.get('CONF_KND') or kind + ' 포함 회의록'} — {row.get('ERACO', eraco)} "
                             f"{row.get('SESS', '')} {row.get('DGR', '')} {row.get('CMIT_NM', '')}").strip()
                    guest = api == "assembly_guest"
                    items.append(OfficialItem(api, "speech", speaker, title[:200], "국회사무처", url, date, "ko", "pdf",
                                              f"speaker:{'외빈' if guest else '대통령'}", "",
                                              "institution_translation" if guest else "original",
                                              {"api": api, "conf_id": row.get("CONF_ID"), "eraco": row.get("ERACO")}))
        items.sort(key=lambda i: i.date or "", reverse=True)
        return items
