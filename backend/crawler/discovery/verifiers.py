"""2단계(출처형) — 출처 유형별 확인기. LLM 이 적은 '후보와 근거'를 코드가 하나씩 확인해 이용 확인 상태를 정합니다.

순서(Template Method, 모든 유형 공통):
    ① URL 있음?(검색에서 확인된 URL 만 남아 있음)          없으면 제외(url_unverified)
    ② 수집 허용 확인: 승인 도메인?(domains.py)              차단 → 제외 · 새 도메인 → 승인 대기(held)
    ③ robots.txt 허용? → 페이지 1번 받아 확인(저장하지 않음)  금지 → 제외(robots_blocked) · 일시 장애 → 곧 다시 확인
    ④ 개인정보·상담글 의심?(개인정보 가드와 같은 정규식)     의심 → 제외(pii_detected)
    ⑤ 유형별 확인(Strategy)                                  연설: 공식 기관 주소면 '공개 정치 연설'
                                                            출판사 소개: 국립중앙도서관 ISBN 으로 책 존재 확인
                                                            인터뷰·기관 기록: Wikidata P856 으로 공식 사이트 확인
    ⑥ 라이선스 표시(공공누리 제1유형·CC BY·CC BY-SA·CC0)      있으면 '이용허락 표시 있음'
    ⑦ Wikiquote '잘못 알려진 인용'에 있으면 제외(misattributed), 인용 출처로 실려 있으면 원출처 점수 +
    ⑧ 원출처 우선 점수(0~100) · 수집 방식(전체/최소) · 번역 구분 · 본문 위치(selector)

이용 확인 상태(제안서 '문구별 이용 확인 상태'):
    public_domain(퍼블릭 도메인) · licensed(이용허락 표시 있음) · political_speech(공개 정치 연설) · needs_review(확인 필요)
    LLM 의 rights_basis 는 evidence.llm_rights_basis 에 '후보'로만 남기고 판정에 쓰지 않습니다.
    '확인 필요'는 최소 수집(후보 문장 + 짧은 앞뒤 맥락 + 링크)·사람 검토까지만, 서비스에는 내보내지 않습니다.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from app.services.crawler_labels import TRANSIENT_REASONS
from crawler.discovery.domains import DomainPolicy
from crawler.discovery.http import PoliteApiClient
from crawler.discovery.models import (
    PageSource,
    SuggestedWork,
    WorkOutcome,
    host_of,
    make_source_id,
    meta_key,
    normalize_name,
    work_key,
)
from crawler.discovery.official import OfficialItem
from crawler.discovery.pii import looks_like_counseling
from crawler.discovery.rights import FULL_COLLECT_USAGE, rights_text
from crawler.discovery.sources import SourceLead

logger = logging.getLogger("crawler.discovery")

# 공식 연설을 싣는 정부·국회 주소(저작권법 제24조 '공개적으로 행한 정치적 연설'·'국회에서 공개적으로 행한 진술' 근거 확인용)
OFFICIAL_SPEECH_HOSTS = frozenset({"record.assembly.go.kr", "www.assembly.go.kr", "www.korea.kr", "www.president.go.kr",
                                   "www.mofa.go.kr", "www.opm.go.kr"})
# 라이선스 표시(페이지 HTML 에서 찾음). 비영리(NC)·변경금지(ND)·공공누리 2~4유형은 서비스 사용 범위가 좁아 '확인 필요'로 둠
LICENSE_LIMITED = re.compile(r"creativecommons\.org/licenses/by-(nc|nd)|공공누리\s*제?\s*[234]\s*유형|kogl[_\-\s]?type[_\-\s]?[234]",
                             re.IGNORECASE)
LICENSE_MARKERS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"creativecommons\.org/publicdomain/zero", re.IGNORECASE), "public_domain", "CC0 표시"),
    (re.compile(r"creativecommons\.org/publicdomain/mark", re.IGNORECASE), "public_domain", "Public Domain Mark 표시"),
    (re.compile(r"공공누리\s*제?\s*1\s*유형|kogl[_\-\s]?type[_\-\s]?1\b|opentype01|codetype1\b", re.IGNORECASE), "licensed",
     "공공누리 제1유형(출처표시) 표시"),
    (re.compile(r"creativecommons\.org/licenses/by-sa/", re.IGNORECASE), "licensed", "CC BY-SA 표시"),
    (re.compile(r"creativecommons\.org/licenses/by/", re.IGNORECASE), "licensed", "CC BY 표시"),
)
JS_SHELL = re.compile(r"id=[\"'](root|app|__next)[\"']|__NEXT_DATA__|window\.__NUXT__", re.IGNORECASE)
MIN_PRIMARY_SCORE = 40  # 이보다 낮으면 원출처가 아닌 2차 출처로 보고 제외(not_original)
TYPE_ORDER = ("speech", "institution_record", "interview", "publisher_intro")


def license_of(html: str) -> tuple[str | None, str]:
    """페이지 HTML 의 라이선스 표시 → (이용 상태 | None, 설명)."""
    if LICENSE_LIMITED.search(html):
        return None, "비영리·변경금지 조건 라이선스(서비스 범위 확인 필요)"
    for pattern, status, label in LICENSE_MARKERS:
        if pattern.search(html):
            return status, label
    return None, ""


def is_official_speech_host(host: str) -> bool:
    """공식 기관 연설 주소인지."""
    return host in OFFICIAL_SPEECH_HOSTS or host.endswith((".go.kr", ".assembly.go.kr"))


def primary_score(host: str, source_type: str, *, official_api: bool = False, official_site: bool = False,
                  isbn_match: bool = False, cited_by_wikiquote: bool = False, content_match: bool = True) -> int:
    """원출처 우선 점수(0~100). 공식 API·기관 > 공식 사이트(P856) > 출판사(ISBN 확인) > 원 인터뷰 기사 > 그 밖.

    명언 모음·블로그는 도메인 단계에서 이미 빠지므로 여기서는 '얼마나 원출처에 가까운가'만 봅니다.
    """
    if official_api:
        score = 90
    elif is_official_speech_host(host):
        score = 85
    elif official_site:
        score = 80
    elif source_type == "publisher_intro" and isbn_match:
        score = 70
    elif source_type == "interview":
        score = 60
    else:
        score = 45
    score += 10 if cited_by_wikiquote else 0
    score -= 0 if content_match else 25
    return max(0, min(100, score))


def page_text(html: str) -> str:
    """확인용 본문 텍스트(스크립트·스타일 제외)."""
    soup = BeautifulSoup(html, "lxml")
    for junk in soup.select("script, style, noscript"):
        junk.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True))


class WikiquoteClient:
    """Wikiquote(MediaWiki Action API) — 원출처 단서(인용 출처로 실린 외부 링크)와 '잘못 알려진 인용' 확인.

    Wikiquote 글은 CC BY-SA 지만 인용문 자체의 권리는 원저작자에게 있으므로(상당수가 미국 공정이용) 페이지를 수집하지 않고,
    API 로 '어디가 원출처인지'·'잘못 알려진 말인지'만 확인합니다.
    """

    SECTION = re.compile(r"misattribut|disputed|잘못\s*알려진|오인용", re.IGNORECASE)

    def __init__(self, client: PoliteApiClient) -> None:
        """호출기."""
        self.client = client

    def _api(self, lang: str) -> str:
        return f"https://{'ko' if lang == 'ko' else 'en'}.wikiquote.org/w/api.php"

    def lookup(self, speaker: str, lang: str) -> dict[str, Any]:
        """{'links': [인용 출처 URL…], 'misattributed': '잘못 알려진 인용 절 본문(정규화)'} — 문서가 없으면 빈 값."""
        out: dict[str, Any] = {"links": [], "misattributed": ""}
        data = self.client.get_json("wikiquote", "verify", self._api(lang),
                                    {"action": "parse", "page": speaker, "prop": "sections|externallinks",
                                     "redirects": 1, "format": "json", "formatversion": "2"}, speaker,
                                    judge=lambda d: None if d.get("parse") else "not_found")
        parsed = (data or {}).get("parse") or {}
        out["links"] = [u for u in parsed.get("externallinks") or [] if isinstance(u, str)][:200]
        index = next((s.get("index") for s in parsed.get("sections") or []
                      if isinstance(s, dict) and self.SECTION.search(str(s.get("line", "")))), None)
        if index:
            section = self.client.get_json("wikiquote", "verify", self._api(lang),
                                           {"action": "parse", "page": speaker, "section": index, "prop": "wikitext",
                                            "redirects": 1, "format": "json", "formatversion": "2"}, speaker)
            out["misattributed"] = normalize_name(str(((section or {}).get("parse") or {}).get("wikitext") or ""))
        return out


class SourceVerifier:
    """출처 후보 하나를 확인해 WorkOutcome(대기열·승인 대기·제외)으로 바꿉니다."""

    def __init__(self, client: PoliteApiClient, policy: DomainPolicy, *, user_agent: str, bridge: Any = None,
                 wikidata: Any = None, wikiquote: WikiquoteClient | None = None, today: date | None = None,
                 max_page_bytes: int = 3_000_000) -> None:
        """호출기·도메인 정책·Open API 다리(국립중앙도서관)·Wikidata(P856)·Wikiquote."""
        self.client = client
        self.policy = policy
        self.user_agent = user_agent
        self.bridge = bridge
        self.wikidata = wikidata
        self.wikiquote = wikiquote
        self.today = today
        self.max_page_bytes = max_page_bytes
        self._robots: dict[str, RobotFileParser | None] = {}

    # ── 공통 ──
    def robots_allowed(self, url: str) -> bool | None:
        """robots.txt 허용 여부(못 읽으면 None — 일시 장애로 봄). 호출 기록에는 남기지 않습니다."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser = RobotFileParser()
            try:
                resp = self.client._client.get(origin + "/robots.txt", timeout=10.0)
                parser.parse([] if resp.status_code >= 400 else resp.text.splitlines())
                self._robots[origin] = parser
            except Exception:  # noqa: BLE001 — 네트워크 오류는 '판단 보류'
                self._robots[origin] = None
        cached = self._robots[origin]
        return None if cached is None else cached.can_fetch(self.user_agent, url)

    @staticmethod
    def work_of(lead: SourceLead) -> SuggestedWork:
        return SuggestedWork(title=lead.title[:200], author=lead.speaker[:100], region="kr" if lead.language == "ko" else "en",
                             author_death_year=None, genre=lead.source_type, why_for_teens=lead.why_for_teens[:200])

    def _page(self, lead: SourceLead, url: str, usage: str, basis: str, *, mode: str = "static", selector: str = "auto",
              score: int | None = None, translation: str = "original", api: str = "openai_search") -> PageSource:
        host = host_of(url)
        minimal = usage not in FULL_COLLECT_USAGE
        region = "kr" if lead.language == "ko" else "en"
        name = f"{lead.organization or host} — {lead.speaker} 「{lead.title}」"
        return PageSource(id=make_source_id(region, f"{host}{urlsplit(url).path}?{urlsplit(url).query}"), name=name[:250],
                          url=url, language=lead.language, author=lead.speaker[:100], work=lead.title[:200],
                          rights=rights_text(usage, basis, minimal)[:250], mode=mode, selector=selector, api=api,
                          source_type=lead.source_type, usage_status=usage, collect_mode="minimal" if minimal else "full",
                          organization=lead.organization[:120], published_on=(lead.date or None) and lead.date[:10],
                          translation=translation, primary_score=score, domain=host,
                          dedupe=meta_key(lead.speaker, lead.date, lead.title))

    def _translation(self, lead: SourceLead, text: str) -> str:
        """번역 구분: 출간 번역(번역자 있음) · 기관 번역(비공식 국문본·통역) · 자체 번역 필요(영어 원문) · 원문."""
        if lead.translator or re.search(r"(옮김|번역)\s*[:：]?\s*[가-힣]{2,4}", text[:3000]):
            return "published_translation"
        if re.search(r"비공식\s*국문|국문\s*번역|통역", f"{lead.title} {text[:2000]}"):
            return "institution_translation"
        return "own_translation" if lead.language == "en" else "original"

    def _last_reason(self, mark: int) -> str:
        calls = self.client.calls[mark:]
        return next((c.reason for c in reversed(calls) if c.status != "success" and c.reason), "error") or "error"

    # ── 웹 검색 후보 ──
    def verify(self, lead: SourceLead, origin: str) -> WorkOutcome:
        """출처 후보 하나를 확인합니다."""
        work = self.work_of(lead)
        key = work_key(lead.speaker, lead.title)
        evidence: dict[str, Any] = {"llm_rights_basis": lead.rights_basis, "lead_evidence": lead.evidence[:300],
                                    "organization": lead.organization, "date": lead.date, "translator": lead.translator,
                                    "lead": lead.model_dump()}

        def out(status: str, reason: str | None, rights: str = "", pages: list[PageSource] | None = None,
                transient: bool = False) -> WorkOutcome:
            return WorkOutcome(work, key, status, reason, None, "source_verifier", rights, evidence, pages or [],
                               origin=origin, source_type=lead.source_type, transient=transient)

        if not lead.url:
            return out("rejected", "url_unverified", "검색에서 확인된 원문 URL 없음")
        url = lead.url
        verdict = self.policy.status(url)
        evidence["domain"] = host_of(url)
        if verdict.status == "blocked":
            return out("rejected", verdict.reason, verdict.basis)
        if verdict.status == "pending":
            # 수집 허용을 사람이 확인하기 전까지 받지 않음. 승인되면 이 정보로 바로 대기열에 넣음(registry.release_held)
            page = self._page(lead, url, "needs_review", "승인 대기 도메인 — 수집 허용 확인 전")
            evidence["page"] = page.__dict__ | {"usage_status": "needs_review"}
            evidence["held_reason"] = verdict.basis
            return out("held", "domain_pending", "승인 대기")
        allowed = self.robots_allowed(url)
        if allowed is False:
            return out("rejected", "robots_blocked", "robots.txt 가 이 주소의 수집을 막음")
        if allowed is None:
            return out("rejected", "verify_unavailable", "robots.txt 를 읽지 못함 — 곧 다시 확인", transient=True)
        mark = len(self.client.calls)
        got = self.client.get_page("page_check", "verify", url, f"{lead.speaker} — {lead.title}"[:200], self.max_page_bytes)
        if got is None:
            reason = self._last_reason(mark)
            if reason in TRANSIENT_REASONS:
                return out("rejected", "verify_unavailable", "페이지 일시 장애 — 곧 다시 확인", transient=True)
            return out("rejected", "not_found" if reason == "http_4xx" else reason, "페이지를 열 수 없음")
        body, ctype, final = got
        if host_of(final) != host_of(url) and self.policy.status(final).status != "approved":
            return out("rejected", "robots_blocked", f"승인되지 않은 주소로 이동({host_of(final)})")
        is_pdf = "pdf" in ctype.lower() or body[:5] == b"%PDF-"
        html = "" if is_pdf else body.decode("utf-8", "replace")
        text = "" if is_pdf else page_text(html)
        if text and looks_like_counseling(text):
            return out("rejected", "pii_detected", "개인정보·상담글로 보이는 페이지")
        content_match = is_pdf or bool(text) and (normalize_name(lead.speaker)[:6] in normalize_name(text)
                                                    or normalize_name(lead.title)[:8] in normalize_name(text))
        evidence["content_match"] = content_match
        usage, basis, extra = self.type_check(lead, url, evidence)
        lic_status, lic_label = license_of(html) if html else (None, "")
        if lic_label:
            evidence["license"] = lic_label
        if lic_status and usage == "needs_review":
            usage, basis = lic_status, f"페이지에 {lic_label}"
        cited = False
        if self.wikiquote and lead.source_type in {"interview", "speech", "institution_record"}:
            quote = self.wikiquote.lookup(lead.speaker, lead.language)
            if quote["misattributed"] and normalize_name(lead.title)[:10] and \
                    normalize_name(lead.title)[:10] in quote["misattributed"]:
                return out("rejected", "misattributed", "Wikiquote '잘못 알려진 인용'에 있음")
            cited = any(url.rstrip("/") == link.rstrip("/") for link in quote["links"])
            evidence["wikiquote_cited"] = cited
        score = primary_score(host_of(url), lead.source_type, official_site=extra.get("official_site", False),
                              isbn_match=extra.get("isbn_match", False), cited_by_wikiquote=cited,
                              content_match=content_match)
        evidence["primary_score"] = score
        if score < MIN_PRIMARY_SCORE:
            return out("rejected", "not_original", f"원출처 점수 {score}점(기준 {MIN_PRIMARY_SCORE}점)")
        mode = "pdf" if is_pdf else ("selenium" if len(text) < 200 and JS_SHELL.search(html) else "static")
        page = self._page(lead, url, usage, basis, mode=mode, selector="pdf" if is_pdf else "auto", score=score,
                          translation=self._translation(lead, text))
        return out("queued", None, page.rights, [page])

    def type_check(self, lead: SourceLead, url: str, evidence: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """유형별 확인(Strategy) → (이용 확인 상태, 근거, 원출처 점수용 추가 정보)."""
        host = host_of(url)
        extra: dict[str, Any] = {}
        if lead.source_type == "speech":
            if is_official_speech_host(host):
                return ("political_speech", f"공식 기관({host}) 게시 공개 연설 — 저작권법 제24조(정치적 연설 자유 이용)",
                        extra)
            return "needs_review", "연설이지만 공식 기관 게시물이 아님 — 정치적 연설인지 담당자 확인 필요", extra
        if lead.source_type == "publisher_intro" and self.bridge is not None:
            rows = self.bridge.fetch("nl_isbn", {"title": lead.title[:60], "page_no": "1", "page_size": "5"}, "verify",
                                     f"{lead.title} ISBN 확인") or []
            want = normalize_name(lead.speaker)
            hit = next((r for r in rows if want and want in normalize_name(str(r.get("AUTHOR", "")))), None)
            extra["isbn_match"] = bool(hit)
            if hit:
                evidence["isbn"] = {"isbn": hit.get("EA_ISBN"), "publisher": hit.get("PUBLISHER"),
                                    "publisher_url": hit.get("PUBLISHER_URL")}
                pub = str(hit.get("PUBLISHER_URL") or "")
                if pub and host_of(pub if "://" in pub else f"https://{pub}") == host:
                    extra["official_site"] = True
        if self.wikidata is not None and lead.organization and lead.source_type != "speech":
            sites = self.wikidata.official_sites(lead.organization, lead.language)
            if any(host == host_of(s) or host.endswith("." + host_of(s).removeprefix("www.")) for s in sites):
                extra["official_site"] = True
                evidence["official_site_p856"] = sites[:3]
        note = {"publisher_intro": "출판사·작가 공식 소개 — 저작권이 살아 있음(이용허락 확인 필요)",
                "interview": "인터뷰 기사 — 언론사·발언자 권리(이용허락 확인 필요)",
                "institution_record": "기관 기록 — 기관 이용약관 확인 필요"}.get(lead.source_type, "확인 필요")
        return "needs_review", note, extra

    # ── 공식 Open API 후보(외교부·국회) ──
    def verify_official(self, item: OfficialItem) -> WorkOutcome:
        """공식 연설 Open API 가 준 연설 — 기관 기록이 원출처, 권리 근거는 제24조."""
        lead = SourceLead(source_type="speech", speaker=item.speaker, title=item.title, organization=item.organization,
                          url=item.url, date=item.date, language="ko", rights_basis="political_speech", translator=None,
                          evidence=f"{item.api} Open API", why_for_teens="공식 연설")
        work = self.work_of(lead)
        key = work_key(item.speaker, f"{item.title}|{item.date}")
        evidence: dict[str, Any] = {**item.evidence, "domain": host_of(item.url)}
        verdict = self.policy.status(item.url)
        if verdict.status != "approved":
            return WorkOutcome(work, key, "rejected", verdict.reason or "domain_pending", None, item.api, verdict.basis,
                               evidence, origin="official_api", source_type="speech")
        if item.text and looks_like_counseling(item.text):
            return WorkOutcome(work, key, "rejected", "pii_detected", None, item.api, "개인정보 의심", evidence,
                               origin="official_api", source_type="speech")
        basis = ("국회 회의록 — 국회에서 공개적으로 한 진술(저작권법 제24조)" if item.mode == "pdf"
                 else "외교부 공개 연설(저작권법 제24조)·공공저작물(제24조의2)")
        page = self._page(lead, item.url, "political_speech", basis, mode=item.mode, selector=item.selector,
                          score=primary_score(host_of(item.url), "speech", official_api=True),
                          translation=item.translation, api=item.api)
        if item.mode == "pdf":
            page.name = f"국회 회의록 — {item.title}"[:250]
        return WorkOutcome(work, key, "queued", None, None, item.api, page.rights, evidence, [page],
                           origin="official_api", source_type="speech")
