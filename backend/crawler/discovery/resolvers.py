"""2단계 — 추천받은 작품이 실제로 있는지, 저작권이 끝났는지 검색 API 로 확인하고 수집할 페이지를 정합니다.

어댑터(Adapter 패턴) — 서로 다른 API 응답을 같은 모양(``PageSource``·사망 연도)으로 바꿉니다.
- ``MediaWikiClient``: MediaWiki Action API(ko·en 위키문헌). 검색(list=search) → 문서 크기·작가 페이지 연결(prop=info|links)
  → 장·시 단위 하위 문서(generator=allpages, 자연 정렬). 요청은 하나씩 차례로, maxlag=5, 묶을 수 있는 건 한 번에.
- ``WikidataClient``: Wikidata(같은 MediaWiki Action API)에서 작가의 사망 연도(P570)·공식 웹사이트(P856)를 확인.
  읽기 요청에는 maxlag 를 붙이지 않습니다(기본). Wikidata 의 maxlag 는 쿼리 서비스(WDQS) 지연까지 더한 값이라
  2026-12-09 실행처럼 몇 시간씩 5초를 넘을 수 있고, 위키미디어 개발자도 '읽기 요청은 복제 지연에 영향을 주지 않으니
  maxlag 를 쓰지 말라'고 안내합니다(phabricator T244030). 필요하면 CRAWL_DISCOVERY_WIKIDATA_MAXLAG 로 다시 켤 수 있습니다.
- ``ExpiredWorksClient``: 한국저작권위원회 공유(만료)저작물 API — Wikidata 가 일시 장애일 때 한국 작가의 만료 근거로 씀.
- ``GutendexClient``: Gutendex 검색 API 로 영어권 작품의 미국 퍼블릭 도메인 여부(copyright=false)와 사망 연도 확인.
  본문은 gutenberg.org 에서 받지 않습니다 — Project Gutenberg 는 사이트 자동 접근을 막는다고 안내하므로
  (gutenberg.org/policy/robot_access.html) 링크는 작품 소개 페이지만 근거로 남기고, 원문은 위키문헌에서 수집합니다.

``WorkResolver``(Template Method): 작가 확인(hook) → 국내 저작권 판정(공통) → 페이지 찾기(공통) 순서를 고정합니다.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from datetime import date
from typing import Any

from app.services.crawler_labels import TRANSIENT_REASONS
from crawler.discovery.http import PoliteApiClient
from crawler.discovery.models import (
    PageSource,
    SuggestedWork,
    WorkOutcome,
    make_source_id,
    meta_key,
    normalize_name,
    work_key,
)
from crawler.discovery.rights import korean_copyright_decision, rights_text

PRIMARY_SCORE_ARCHIVE = 80  # 원문 아카이브(위키문헌·공식 기록) — 원출처 우선 점수(verifiers.py 와 같은 기준)

logger = logging.getLogger("crawler.discovery")

MAXLAG = 5  # 위키미디어 서버 복제 지연이 5초를 넘으면 잠깐 쉬어 달라는 신호(비대화형 작업 권장 매개변수)
MIN_PAGE_BYTES = 300  # 이보다 짧은 문서는 목차·동음이의 문서일 가능성이 커서 수집하지 않음(짧은 시는 300바이트 이상)
SELECTOR = "div.mw-parser-output div.poem p, div.mw-parser-output p"
AUTHOR_NS = {"ko": "저자", "en": "Author"}


def natural_key(title: str) -> list[Any]:
    """'제2장'·'Chapter 10' 이 사전순으로 뒤섞이지 않게 숫자를 숫자로 비교합니다(자연 정렬)."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", title) if part]


def page_url(host: str, title: str) -> str:
    """위키 문서 URL(기본 수집처와 같은 형식: 공백은 _)."""
    return f"https://{host}/wiki/{title.replace(' ', '_')}"


class MediaWikiClient:
    """MediaWiki Action API 어댑터(위키문헌)."""

    def __init__(self, client: PoliteApiClient, lang: str) -> None:
        """lang: ko | en."""
        self.client = client
        self.lang = lang
        self.host = f"{lang}.wikisource.org"
        self.api = f"https://{self.host}/w/api.php"

    def _query(self, purpose: str, params: dict[str, Any], target: str, judge: Any = None) -> dict | None:
        base = {"action": "query", "format": "json", "formatversion": "2", "maxlag": MAXLAG}
        data = self.client.get_json("mediawiki", purpose, self.api, {**base, **params}, target, judge)
        return data if isinstance(data, dict) else None

    def search(self, text: str, limit: int = 5) -> list[dict]:
        """본문 이름공간(0)에서 문서를 찾습니다."""
        data = self._query("search", {"list": "search", "srsearch": text, "srnamespace": 0, "srlimit": limit,
                                      "srprop": "size"}, text,
                           judge=lambda d: None if (d.get("query") or {}).get("search") else "not_found")
        return list(((data or {}).get("query") or {}).get("search") or [])

    def page_info(self, title: str, author: str) -> dict | None:
        """문서 크기와 작가 페이지 연결 여부(한 번의 요청으로)."""
        author_page = f"{AUTHOR_NS[self.lang]}:{author}"
        data = self._query("verify", {"titles": title, "prop": "info|links", "pltitles": author_page,
                                      "redirects": 1}, title)
        pages = ((data or {}).get("query") or {}).get("pages") or []
        if not pages or pages[0].get("missing"):
            return None
        page = pages[0]
        return {"title": page.get("title", title), "length": int(page.get("length") or 0),
                "author_link": bool(page.get("links"))}

    def subpages(self, title: str, limit: int) -> list[dict]:
        """'제목/…' 하위 문서와 크기(장·시 단위). 자연 정렬."""
        data = self._query("pages", {"generator": "allpages", "gapprefix": f"{title}/", "gapnamespace": 0,
                                     "gaplimit": limit, "prop": "info"}, f"{title}/")
        pages = ((data or {}).get("query") or {}).get("pages") or []
        items = [{"title": p["title"], "length": int(p.get("length") or 0)} for p in pages if not p.get("missing")]
        return sorted(items, key=lambda p: natural_key(p["title"]))


class WikidataClient:
    """Wikidata 어댑터 — 작가 사망 연도(P570) 확인."""

    API = "https://www.wikidata.org/w/api.php"

    def __init__(self, client: PoliteApiClient, maxlag: int | None = None) -> None:
        """호출기를 받습니다. maxlag: None 이면 읽기 요청에 붙이지 않음(기본)."""
        self.client = client
        self.maxlag = maxlag if maxlag and maxlag > 0 else None

    def _params(self, params: dict[str, Any]) -> dict[str, Any]:
        return {**params, "maxlag": self.maxlag} if self.maxlag else params

    def official_sites(self, name: str, lang: str) -> list[str]:
        """이름으로 찾은 항목의 공식 웹사이트(P856) 주소들(출판사·기관·작가 공식 사이트인지 확인용)."""
        found = self.client.get_json(
            "wikidata", "official_site", self.API,
            self._params({"action": "wbsearchentities", "search": name, "language": lang, "uselang": lang,
                          "type": "item", "limit": 3, "format": "json"}), name,
            judge=lambda d: None if d.get("search") else "not_found")
        hits = (found or {}).get("search") or []
        ids = [str(h["id"]) for h in (hits if isinstance(hits, list) else [hits]) if isinstance(h, dict) and h.get("id")]
        if not ids:
            return []
        data = self.client.get_json("wikidata", "official_site", self.API,
                                    self._params({"action": "wbgetentities", "ids": "|".join(ids[:3]),
                                                  "props": "claims", "format": "json"}), name)
        entities = (data or {}).get("entities") or {}
        if isinstance(entities, list):
            entities = {str(e.get("id")): e for e in entities if isinstance(e, dict)}
        sites: list[str] = []
        for qid in ids[:3]:
            for c in ((entities.get(qid) or {}).get("claims") or {}).get("P856", []):
                value = ((c.get("mainsnak") or {}).get("datavalue") or {}).get("value")
                if isinstance(value, str) and value.startswith(("http://", "https://")):
                    sites.append(value)
        return sites

    def death_year(self, name: str, lang: str) -> tuple[int | None, dict[str, Any]]:
        """이름으로 사람(Q5)을 찾아 사망 연도를 돌려줍니다. 동명이인이 서로 다르면 None(사람 확인)."""
        found = self.client.get_json(
            "wikidata", "verify", self.API,
            self._params({"action": "wbsearchentities", "search": name, "language": lang, "uselang": lang,
                          "type": "item", "limit": 5, "format": "json"}), name,
            judge=lambda d: None if d.get("search") else "not_found")
        hits = (found or {}).get("search") or []
        ids = [str(hit["id"]) for hit in (hits if isinstance(hits, list) else [hits]) if isinstance(hit, dict)
               and hit.get("id")][:5]
        if not ids:
            return None, {"wikidata": "검색 결과 없음" if found is not None else "호출 실패"}
        data = self.client.get_json(
            "wikidata", "verify", self.API,
            self._params({"action": "wbgetentities", "ids": "|".join(ids), "props": "claims|labels",
                          "languages": lang, "format": "json"}), name)
        entities = (data or {}).get("entities") or {}
        if isinstance(entities, list):  # XML 로 받아 변환한 경우: [{"id": "Q…", …}] → {"Q…": …}
            entities = {str(e.get("id")): e for e in entities if isinstance(e, dict)}
        years: dict[str, int] = {}
        want = normalize_name(name)
        for qid in ids:
            ent = entities.get(qid) or {}
            claims = ent.get("claims") or {}
            is_human = any(((c.get("mainsnak") or {}).get("datavalue") or {}).get("value", {}).get("id") == "Q5"
                           for c in claims.get("P31", []))
            label = ((ent.get("labels") or {}).get(lang) or {}).get("value", "")
            if not is_human or normalize_name(label) != want:
                continue
            for c in claims.get("P570", []):
                time_value = (((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}).get("time", "")
                match = re.match(r"^[+-](\d{4})", time_value)
                if match:
                    years[qid] = int(match.group(1))
                    break
        distinct = set(years.values())
        if len(distinct) == 1:
            qid, year = next(iter(years.items()))
            return year, {"wikidata": qid}
        if data is None:
            return None, {"wikidata": "호출 실패"}
        return None, {"wikidata": "동명이인 사망 연도가 서로 다름" if distinct else "사망 연도 없음"}


class GutendexClient:
    """Gutendex 검색 API 어댑터(Project Gutenberg 목록의 메타데이터만 사용)."""

    URL = "https://gutendex.com/books/"

    def __init__(self, client: PoliteApiClient) -> None:
        """호출기를 받습니다."""
        self.client = client

    def find(self, title: str, author: str) -> dict[str, Any] | None:
        """영어·미국 퍼블릭 도메인(copyright=false) 책 중 제목·작가가 맞는 것."""
        surname = author.split()[-1] if author.split() else author
        want = normalize_name(title)
        data = self.client.get_json("gutendex", "verify", self.URL,
                                    {"search": f"{title} {surname}", "languages": "en", "copyright": "false"},
                                    title, judge=lambda d: None if d.get("results") else "not_found")
        for book in (data or {}).get("results", []):
            got = normalize_name(str(book.get("title", "")).split(";")[0].split(":")[0])
            names = [a for a in book.get("authors", []) if normalize_name(surname) in normalize_name(a.get("name", ""))]
            if names and book.get("copyright") is False and (got == want or got.startswith(want) or want.startswith(got)):
                death = max((a.get("death_year") for a in names if a.get("death_year") is not None), default=None)
                return {"id": book.get("id"), "title": book.get("title"), "death_year": death,
                        "landing": f"https://www.gutenberg.org/ebooks/{book.get('id')}"}
        return None


class WorkResolver(ABC):
    """작품 하나를 확인하는 순서(Template Method): 작가 확인 → 국내 저작권 판정 → 위키문헌 페이지 찾기."""

    region = "kr"
    lang = "ko"

    def __init__(self, client: PoliteApiClient, pages_per_work: int = 2, today: date | None = None,
                 wikidata_maxlag: int | None = None, expired: Any = None) -> None:
        """작품당 수집할 페이지 수, 기준일, Wikidata maxlag(None=읽기에 붙이지 않음), 공유(만료)저작물 확인기."""
        self.client = client
        self.pages_per_work = max(1, pages_per_work)
        self.today = today
        self.wiki = MediaWikiClient(client, self.lang)
        self.wikidata_maxlag = wikidata_maxlag
        self.expired = expired

    def _transient_since(self, mark: int, apis: set[str]) -> bool:
        """mark 이후 apis 호출이 모두 일시 장애(시간 초과·서버 혼잡·건너뜀)로 끝났는지 — 데이터가 없어서가 아니라
        서버 사정으로 확인하지 못한 경우를 가립니다(30일이 아니라 곧 다시 확인)."""
        calls = [c for c in self.client.calls[mark:] if c.api in apis]
        if not calls or any(c.status == "success" for c in calls):
            return False
        return any((c.reason or "") in TRANSIENT_REASONS for c in calls)

    @abstractmethod
    def verify_author(self, work: SuggestedWork) -> tuple[int | None, str, dict[str, Any]]:
        """(확인한 사망 연도, 확인 방법, 근거)."""

    def extra_rights(self, evidence: dict[str, Any]) -> str:
        """권리 근거에 덧붙일 문구(영어권: 미국 퍼블릭 도메인)."""
        return ""

    def resolve(self, work: SuggestedWork) -> WorkOutcome:
        """작품을 확인해 대기열에 넣을 페이지를 정합니다."""
        key = work_key(work.author, work.title)
        mark = len(self.client.calls)
        death, verified_by, evidence = self.verify_author(work)
        if work.author_death_year is not None and death is not None and abs(work.author_death_year - death) > 1:
            evidence["llm_death_year"] = work.author_death_year  # LLM 답과 달라도 확인한 값을 씀(기록만)
        decision = korean_copyright_decision(death, self.today)
        if not decision.expired and evidence.get("expired_list"):
            # 사망 연도는 못 얻었지만 공유(만료)저작물 공식 목록에 저작자가 있음 → 만료 근거로 인정
            decision = type(decision)(True, None, f"한국저작권위원회 공유(만료)저작물 목록 등재({evidence['expired_list']})")
        if not decision.expired:
            if death is None and self._transient_since(mark, {"wikidata", "gutendex", "copyright_expired"}):
                evidence["transient"] = "확인 API 가 응답하지 않아 판정 보류"
                return WorkOutcome(work, key, "rejected", "verify_unavailable", None, verified_by,
                                   "확인 API 일시 장애 — 곧 다시 확인", evidence, transient=True)
            return WorkOutcome(work, key, "rejected", decision.reason_code, death, verified_by, decision.basis, evidence)
        rights = decision.basis + self.extra_rights(evidence)
        mark = len(self.client.calls)
        pages, reason = self.locate_pages(work, rights, evidence)
        if not pages:
            if reason == "not_found" and self._transient_since(mark, {"mediawiki"}):
                return WorkOutcome(work, key, "rejected", "verify_unavailable", death, verified_by, rights, evidence,
                                   transient=True)
            return WorkOutcome(work, key, "rejected", reason, death, verified_by, rights, evidence)
        return WorkOutcome(work, key, "queued", None, death, f"{verified_by}+mediawiki", rights, evidence, pages)

    def locate_pages(self, work: SuggestedWork, rights: str,
                     evidence: dict[str, Any]) -> tuple[list[PageSource], str | None]:
        """위키문헌에서 작품 문서를 찾고, 하위 문서(장·시)가 있으면 앞에서부터 pages_per_work 개를 고릅니다."""
        hits = self.wiki.search(f"{work.title} {work.author}") or self.wiki.search(work.title)
        best = self._best_title(hits, work.title)
        if not best:
            return [], "not_found"
        info = self.wiki.page_info(best, work.author)
        if not info:
            return [], "not_found"
        evidence.update({"wikisource_title": info["title"], "author_link": info["author_link"]})
        children = [p for p in self.wiki.subpages(info["title"], max(10, self.pages_per_work * 5))
                    if p["length"] >= MIN_PAGE_BYTES]
        chosen = children[: self.pages_per_work] if children else (
            [info] if info["length"] >= MIN_PAGE_BYTES else [])
        if not chosen:
            return [], "no_text"
        return [self._page(work, p["title"], rights) for p in chosen], None

    @staticmethod
    def _best_title(hits: list[dict], title: str) -> str | None:
        """검색 결과 중 작품명과 같거나(괄호 설명 무시) 서로 포함하는 문서."""
        want = normalize_name(title)
        names = [h.get("title", "") for h in hits]
        for name in names:
            if normalize_name(name.split("/")[0]) == want:
                return name
        for name in names:
            got = normalize_name(name.split("/")[0])
            if want and got and min(len(want), len(got)) >= 2 and (want in got or got in want):
                return name
        return None

    def _page(self, work: SuggestedWork, title: str, rights: str) -> PageSource:
        sub = title.split("/", 1)[1] if "/" in title else ""
        if self.lang == "ko":
            name = f"위키문헌 — {work.author} 『{work.title}』" + (f" {sub}" if sub else "")
        else:
            name = f"Wikisource — {work.author}, {work.title}" + (f" / {sub}" if sub else "")
        url = page_url(self.wiki.host, title)
        return PageSource(id=make_source_id(self.region, f"{self.wiki.host}/{title}"), name=name[:250],
                          url=url, language=self.lang, author=work.author, work=work.title,
                          rights=rights_text("public_domain", rights)[:250], selector=SELECTOR, api="mediawiki",
                          source_type="literature", usage_status="public_domain", collect_mode="full",
                          organization="위키문헌", translation="original", primary_score=PRIMARY_SCORE_ARCHIVE,
                          domain=self.wiki.host, dedupe=meta_key(work.author, None, f"{work.title}/{sub}"))


class KoreanWorkResolver(WorkResolver):
    """대한민국 작품: Wikidata 로 사망 연도 확인 → ko.wikisource."""

    region = "kr"
    lang = "ko"

    def __init__(self, client: PoliteApiClient, pages_per_work: int = 2, today: date | None = None,
                 wikidata_maxlag: int | None = None, expired: Any = None) -> None:
        """Wikidata 어댑터를 함께 만듭니다."""
        super().__init__(client, pages_per_work, today, wikidata_maxlag, expired)
        self.wikidata = WikidataClient(client, wikidata_maxlag)

    def verify_author(self, work: SuggestedWork) -> tuple[int | None, str, dict[str, Any]]:
        """Wikidata 사망 연도 → 못 얻으면 공유(만료)저작물 목록(한국저작권위원회)에서 저작자 확인."""
        year, evidence = self.wikidata.death_year(work.author, "ko")
        if year is None and self.expired is not None:
            listed = self.expired.find_author(work.author, work.title)
            if listed:
                evidence["expired_list"] = listed
                return None, "copyright_expired", evidence
        return year, "wikidata", evidence


class EnglishWorkResolver(WorkResolver):
    """영어권 작품: Wikidata(사망 연도) → 모르면 Gutendex → en.wikisource.

    2026-12-24(E2E 3차 N-05): 순서를 바꿨습니다. Gutendex 공개 서버는 이번 달 102회 중 1회만 성공했고(대부분 시간 초과),
    만든 곳도 '직접 서버를 두고 쓰라'고 안내합니다. Wikidata 는 346회 중 340회 성공했고, 국내 저작권 판단에 필요한
    작가 사망 연도를 그대로 줍니다. Gutendex 는 Wikidata 가 모르는 작가일 때만 부릅니다.
    """

    region = "en"
    lang = "en"

    def __init__(self, client: PoliteApiClient, pages_per_work: int = 2, today: date | None = None,
                 wikidata_maxlag: int | None = None, expired: Any = None) -> None:
        """Gutendex·Wikidata 어댑터를 함께 만듭니다."""
        super().__init__(client, pages_per_work, today, wikidata_maxlag, expired)
        self.gutendex = GutendexClient(client)
        self.wikidata = WikidataClient(client, wikidata_maxlag)

    def verify_author(self, work: SuggestedWork) -> tuple[int | None, str, dict[str, Any]]:
        """Wikidata 사망 연도(모르거나 장애면 Gutendex)."""
        year, evidence = self.wikidata.death_year(work.author, "en")
        if year is not None:
            return year, "wikidata", evidence
        book = self.gutendex.find(work.title, work.author)
        if book and book.get("death_year") is not None:
            return book["death_year"], "gutendex", {"gutendex_id": book["id"], "gutenberg_page": book["landing"],
                                                    "us_public_domain": True}
        return None, "wikidata", evidence

    def extra_rights(self, evidence: dict[str, Any]) -> str:
        """미국 퍼블릭 도메인이면 덧붙이고, 영어 원문임을 적습니다."""
        us = " · 미국 퍼블릭 도메인(Gutendex copyright=false)" if evidence.get("us_public_domain") else ""
        return f"{us} · 영어 원문(한국어는 자체 번역 표기)"


def create_resolvers(client: PoliteApiClient, pages_per_work: int, today: date | None = None,
                     wikidata_maxlag: int | None = None, expired: Any = None) -> dict[str, WorkResolver]:
    """지역별 확인기(Factory)."""
    return {"kr": KoreanWorkResolver(client, pages_per_work, today, wikidata_maxlag, expired),
            "en": EnglishWorkResolver(client, pages_per_work, today, wikidata_maxlag, expired)}
