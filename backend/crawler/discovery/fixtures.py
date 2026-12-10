"""오프라인 재현용 가짜 검색 API — httpx 전송기(Fake 객체).

위키문헌 MediaWiki·Wikidata·Gutendex·Wikiquote, 공공 Open API(국회 연설 회의록 3종·외교부 연설문·공유(만료)저작물(XML)·
국립중앙도서관 ISBN), 출처 페이지·robots.txt 를 catalog.json 의 작은 목록으로 흉내 냅니다(응답 모양은 각 기관 명세서 기준).

인터넷이 막힌 PC·CI 에서도 '자동 발견 → 대기열 → 수집 → 완료 목록 → 대시보드' 전 과정을 돌려 볼 수 있게,
``tests/fixtures/crawler/discovery/catalog.json`` 의 작은 목록으로 실제 API 와 같은 모양의 응답을 만듭니다.

    python -m crawler.discover --mysql --fixtures tests/fixtures/crawler

catalog.json 의 ``faults`` 로 시간 초과·XML 응답을 일부러 섞어 실패 통계와 XML → JSON 변환도 함께 확인합니다.
"""

from __future__ import annotations

import json
import logging
from html import escape
from pathlib import Path
from typing import Any

import httpx

from crawler.discovery.models import normalize_name

logger = logging.getLogger("crawler.discovery")

CATALOG_NAME = Path("discovery") / "catalog.json"


def load_catalog(fixtures_dir: Path) -> dict[str, Any]:
    """고정 목록을 읽습니다(fixtures_dir/discovery/catalog.json)."""
    path = fixtures_dir / CATALOG_NAME
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        logger.warning("자동 발견 고정 목록이 없어요: %s — 모든 검색이 '결과 없음'이 됩니다.", path)
        return {}


class FixtureTransport(httpx.BaseTransport):
    """catalog.json 으로 MediaWiki·Wikidata·Gutendex 응답을 흉내 내는 전송기."""

    def __init__(self, catalog: dict[str, Any]) -> None:
        """고정 목록(dict)을 받습니다."""
        self.catalog = catalog
        self.requests: list[str] = []

    # ── 공통 ──
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """요청 주소를 보고 알맞은 가짜 API 로 보냅니다."""
        params = dict(request.url.params)
        self.requests.append(f"{request.url.host}{request.url.path}?{request.url.query.decode()}")
        fault = self._fault(request.url.host, params)
        if fault == "timeout":
            raise httpx.ReadTimeout("fixture timeout", request=request)
        if fault == "http_503":
            return httpx.Response(503, json={"error": "busy"}, request=request)
        host = request.url.host
        if request.url.path == "/robots.txt":
            robots = (self.catalog.get("robots") or {}).get(host)
            return (httpx.Response(200, text=robots, request=request) if robots is not None
                    else httpx.Response(404, text="", request=request))
        if host.endswith(".wikisource.org"):
            lang = host.split(".", 1)[0]
            return self._wikisource(request, lang, params, xml=fault == "xml")
        if host == "www.wikidata.org":
            return self._json(request, self._wikidata(params))
        if host == "gutendex.com":
            return self._json(request, self._gutendex(params))
        if host.endswith(".wikiquote.org"):
            return self._json(request, self._wikiquote(params))
        if host == "open.assembly.go.kr":
            return self._json(request, self._assembly(request.url.path.rsplit("/", 1)[-1], params))
        if host == "apis.data.go.kr" and "speechesService" in request.url.path:
            items = self.catalog.get("mofa", [])
            return self._json(request, {"response": {"header": {"resultCode": "0", "resultMsg": "정상"},
                                                     "body": {"items": {"item": items}, "totalCount": len(items),
                                                              "pageNo": 1, "numOfRows": len(items)}}})
        if host == "apis.data.go.kr" and "ShrWrtgService" in request.url.path:
            return self._expired(request, params)
        if host == "www.nl.go.kr":
            want = normalize_name(params.get("title", ""))
            docs = [d for d in self.catalog.get("isbn", []) if want and want in normalize_name(d.get("TITLE", ""))]
            return self._json(request, {"PAGE_NO": "1", "TOTAL_COUNT": str(len(docs)), "docs": docs})
        page = (self.catalog.get("web") or {}).get(str(request.url))
        if page is not None:
            return httpx.Response(200, content=str(page.get("html", "")).encode("utf-8"), request=request,
                                  headers={"Content-Type": page.get("content_type", "text/html; charset=utf-8")})
        return httpx.Response(404, json={"error": "fixture: unknown host"}, request=request)

    def _fault(self, host: str, params: dict[str, str]) -> str | None:
        """catalog.faults 에 맞는 요청이면 그 장애 종류(timeout | http_503 | xml)."""
        text = " ".join(str(params.get(k, "")) for k in ("srsearch", "search", "titles", "gapprefix"))
        for rule in self.catalog.get("faults", []):
            if host.endswith(rule.get("host", "")) and rule.get("contains", "") in text:
                return str(rule.get("kind"))
        return None

    @staticmethod
    def _json(request: httpx.Request, data: Any) -> httpx.Response:
        return httpx.Response(200, json=data, request=request)

    # ── 위키문헌(MediaWiki Action API) ──
    def _pages(self, lang: str) -> dict[str, dict[str, Any]]:
        return (self.catalog.get("wikisource", {}).get(lang) or {}).get("pages", {})

    def _wikisource(self, request: httpx.Request, lang: str, params: dict[str, str], xml: bool) -> httpx.Response:
        pages = self._pages(lang)
        if params.get("list") == "search":
            want = normalize_name(params.get("srsearch", ""))
            hits = [{"ns": 0, "title": t, "size": p.get("length", 0)} for t, p in pages.items()
                    if "/" not in t and normalize_name(t) and normalize_name(t) in want]
            hits = hits[: int(params.get("srlimit", 5))]
            if xml:
                items = "".join(f"<p ns=\"0\" title=\"{escape(h['title'], quote=True)}\" size=\"{h['size']}\"/>" for h in hits)
                body = (f"<?xml version=\"1.0\"?><api batchcomplete=\"\"><query><searchinfo totalhits=\"{len(hits)}\"/>"
                        f"<search>{items}</search></query></api>")
                return httpx.Response(200, content=body.encode("utf-8"), request=request,
                                      headers={"Content-Type": "text/xml; charset=utf-8"})
            return self._json(request, {"batchcomplete": True, "query": {"search": hits}})
        if params.get("generator") == "allpages":
            prefix = params.get("gapprefix", "")
            found = [{"ns": 0, "title": t, "length": p.get("length", 0)} for t, p in pages.items() if t.startswith(prefix)]
            return self._json(request, {"batchcomplete": True, "query": {"pages": found}} if found
                              else {"batchcomplete": True})
        if params.get("titles"):
            title = params["titles"]
            page = pages.get(title)
            if page is None:
                return self._json(request, {"query": {"pages": [{"ns": 0, "title": title, "missing": True}]}})
            item: dict[str, Any] = {"ns": 0, "title": title, "length": page.get("length", 0)}
            author_page = params.get("pltitles", "")
            if page.get("author") and author_page.endswith(":" + page["author"]):
                item["links"] = [{"ns": 102, "title": author_page}]
            return self._json(request, {"batchcomplete": True, "query": {"pages": [item]}})
        return self._json(request, {"batchcomplete": True})

    # ── Wikidata ──
    def _wikidata(self, params: dict[str, str]) -> dict[str, Any]:
        authors = self.catalog.get("authors", {})
        if params.get("action") == "wbsearchentities":
            hit = authors.get(params.get("search", ""))
            return {"search": [{"id": hit["qid"], "label": params["search"]}] if hit else [], "success": 1}
        if params.get("action") == "wbgetentities":
            lang = params.get("languages", "en")
            by_qid = {a["qid"]: (name, a) for name, a in authors.items()}
            entities: dict[str, Any] = {}
            for qid in params.get("ids", "").split("|"):
                if qid not in by_qid:
                    continue
                name, info = by_qid[qid]
                claims: dict[str, Any] = {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}]}
                if info.get("death_year") is not None:
                    claims["P570"] = [{"mainsnak": {"datavalue": {"value": {"time": f"+{info['death_year']:04d}-01-01T00:00:00Z"}}}}]
                entities[qid] = {"id": qid, "labels": {lang: {"language": lang, "value": name}}, "claims": claims}
            return {"entities": entities, "success": 1}
        return {"error": {"code": "badvalue", "info": "fixture"}}

    # ── Gutendex ──
    def _gutendex(self, params: dict[str, str]) -> dict[str, Any]:
        want = normalize_name(params.get("search", ""))
        books = [b for b in self.catalog.get("gutendex", [])
                 if normalize_name(str(b.get("title", "")).split(";")[0]) in want
                 and (params.get("copyright") != "false" or b.get("copyright") is False)]
        return {"count": len(books), "next": None, "previous": None, "results": books[:32]}

    # ── Wikiquote ──
    def _wikiquote(self, params: dict[str, str]) -> dict[str, Any]:
        page = (self.catalog.get("wikiquote") or {}).get(params.get("page", ""))
        if page is None:
            return {"error": {"code": "missingtitle", "info": "fixture"}}
        if params.get("section"):
            return {"parse": {"title": params["page"], "wikitext": page.get("misattributed", "")}}
        sections = [{"index": "1", "line": "Quotes"}] + (
            [{"index": "2", "line": "Misattributed"}] if page.get("misattributed") else [])
        return {"parse": {"title": params["page"], "sections": sections, "externallinks": page.get("links", [])}}

    # ── 열린국회정보(15·17·18) ──
    def _assembly(self, service: str, params: dict[str, str]) -> dict[str, Any]:
        rows = [r for r in (self.catalog.get("assembly") or {}).get(service, []) if r.get("ERACO") == params.get("ERACO")]
        if not rows:
            return {"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}}
        return {service: [{"head": [{"list_total_count": len(rows)},
                                    {"RESULT": {"CODE": "INFO-000", "MESSAGE": "정상 처리되었습니다."}}]},
                          {"row": rows}]}

    # ── 공유(만료)저작물(XML 전용 → 수집기가 JSON 으로 변환) ──
    def _expired(self, request: httpx.Request, params: dict[str, str]) -> httpx.Response:
        items = (self.catalog.get("expired") or {}).get(params.get("authorNameKor", ""), [])
        rows = "".join("<item>" + "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in item.items()) + "</item>"
                       for item in items)
        body = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?><response><header><resultCode>00</resultCode>"
                f"<resultMsg>NORMAL SERVICE.</resultMsg></header><body><items>{rows}</items>"
                f"<totalCount>{len(items)}</totalCount></body></response>")
        return httpx.Response(200, content=body.encode("utf-8"), request=request,
                              headers={"Content-Type": "application/xml; charset=utf-8"})
