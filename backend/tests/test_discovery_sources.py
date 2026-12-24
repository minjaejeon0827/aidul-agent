"""출처형 자동 발견(웹 검색·공식 연설 Open API) — 2026-12-10 요청 G 단위 테스트.

    - 1단계: OpenAI 웹 검색(호출 1) → JSON 정리(호출 2, Structured Outputs). 검색에서 확인되지 않은 URL 은 비움
    - 수집 허용: 승인·차단·승인 대기 도메인, 상담 게시판 주소
    - 확인기: 라이선스 표시·원출처 점수·개인정보/상담글 차단
    - 사이트별 추출: 구텐베르크 머리말 제거, HTML 소스 줄바꿈(논어 드로어 문제), 국회 회의록 PDF 발언자, 최소 수집
    - Open API 14~18: 국립중앙도서관 오류 코드, 열린국회정보 JSON·XML·INFO-200·ERROR-290, 외교부 returnType
    - 예의 있는 호출기: Retry-After 재시도, 연속 실패 차단(circuit_open), 로그 속 인증키 가림

외부 API 는 부르지 않습니다(httpx/httpx2 MockTransport).
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from app.core.errors import ServiceError
from app.openapi_clients.registry import OpenApiRegistry
from crawler.discovery.domains import DomainPolicy
from crawler.discovery.http import ApiPolicy, PoliteApiClient, mask_secrets
from crawler.discovery.pii import PII_PATTERNS, looks_like_counseling, scrub
from crawler.discovery.rights import parse_rights, rights_text
from crawler.discovery.sources import (
    SOURCE_QUESTION,
    OpenAIWebSearchSourceSuggester,
    SourceLead,
    collect_search_urls,
    create_source_suggesters,
)
from crawler.discovery.verifiers import (
    MIN_PRIMARY_SCORE,
    SourceVerifier,
    license_of,
    primary_score,
)
from crawler.extractors import (
    clean_gutenberg,
    extract_html,
    minimal_body,
    pdf_paragraphs,
)
from crawler.pipeline import extract_paragraphs
from tests.conftest import make_settings

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "crawler"
KOREA = "https://www.korea.kr/briefing/speechView.do?newsId=132038301"
MOFA = "https://www.mofa.go.kr/www/brd/m_20140/view.do?seq=302820"


# ── 1단계: 웹 검색 → JSON 정리(호출 두 번) ─────────────────────────────
def search_settings(**over):
    base = {"openai_api_key": SecretStr("sk-test-not-real"), "openai_model": "gpt-6-luna", "openai_base_url": None,
            "openai_reasoning_effort": "low", "openai_timeout_s": 5, "crawl_discovery_search_model": "",
            "crawl_discovery_llm": "auto", "effective_llm_provider": "openai"}
    base.update(over)
    return SimpleNamespace(**base)


def responses_body() -> dict:
    """Responses API 응답: web_search_call.action.sources + message 의 url_citation."""
    return {
        "id": "resp_1", "object": "response", "created_at": 1, "model": "gpt-6-luna", "status": "completed",
        "parallel_tool_calls": True, "tool_choice": "required", "tools": [],
        "output": [
            {"type": "web_search_call", "id": "ws_1", "status": "completed",
             "action": {"type": "search", "query": "외교부 장관 연설문",
                        "sources": [{"type": "url", "url": KOREA + "&utm_source=openai"}]}},
            {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "text": "외교부 장관 기조연설과 제주포럼 만찬사가 있어요.",
                          "annotations": [{"type": "url_citation", "url": MOFA, "title": "외교부 연설문",
                                           "start_index": 0, "end_index": 10}]}]},
        ],
    }


def lead(url: str | None, **over) -> dict:
    item = {"source_type": "speech", "speaker": "외교부 장관", "title": "기조연설", "organization": "외교부",
            "url": url, "date": "2025-12-14", "language": "ko", "rights_basis": "political_speech",
            "translator": None, "evidence": "검색 결과", "why_for_teens": "함께 사는 법"}
    item.update(over)
    return item


def test_web_search_and_json_formatting_are_two_calls_and_unseen_urls_are_emptied():
    import httpx2

    bodies: list[tuple[str, dict]] = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append((request.url.path, body))
        if request.url.path.endswith("/responses"):
            return httpx2.Response(200, json=responses_body())
        leads = {"sources": [lead(KOREA + "&utm_source=openai"), lead(MOFA, title="제주포럼 만찬사"),
                             lead("https://www.example-quotes.com/made-up", title="지어낸 주소")]}
        return httpx2.Response(200, json={
            "id": "c1", "object": "chat.completion", "created": 1, "model": "gpt-6-luna",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(leads, ensure_ascii=False)}}]})

    recorder = PoliteApiClient("pytest", interval_s=0)
    suggester = OpenAIWebSearchSourceSuggester(search_settings(), recorder, {"blocked_domains": ["namu.wiki"]},
                                               httpx2.Client(transport=httpx2.MockTransport(handler)))
    out = suggester.suggest(5, ["이미 모은 연설"], set())

    (path1, search), (path2, fmt) = bodies
    assert path1.endswith("/responses") and path2.endswith("/chat/completions")
    assert search["tools"][0]["type"] == "web_search" and search["tool_choice"] == "required"
    assert search["tools"][0]["filters"] == {"blocked_domains": ["namu.wiki"]}
    assert search["include"] == ["web_search_call.action.sources"]
    assert SOURCE_QUESTION.splitlines()[0][:20] in search["input"][1]["content"]  # 사용자가 정한 질문 그대로
    assert fmt["response_format"]["type"] == "json_schema" and fmt["response_format"]["json_schema"]["strict"]
    assert [lead.url for lead in out] == [KOREA, MOFA, None]  # 추적 꼬리 제거 · 검색에 없던 URL 은 비움
    assert out[2].rights_basis == "needs_review"
    assert [(c.api, c.purpose, c.status) for c in recorder.calls] == [
        ("openai_search", "search", "success"), ("openai_search", "format", "success")]
    assert "sk-test" not in json.dumps([c.__dict__ for c in recorder.calls], default=str)


def test_search_urls_come_only_from_citations_and_sources():
    text, urls = collect_search_urls(responses_body())
    assert "만찬사" in text and {u["url"] for u in urls} == {KOREA + "&utm_source=openai", MOFA}


def test_without_a_key_only_the_checked_seed_sources_are_used():
    recorder = PoliteApiClient("pytest", interval_s=0)
    chain = create_source_suggesters(search_settings(openai_api_key=SecretStr(""), effective_llm_provider="offline"),
                                     recorder, {})
    assert [s.name for s in chain] == ["seed"]
    assert (recorder.calls[0].api, recorder.calls[0].status, recorder.calls[0].reason) == \
        ("openai_search", "skipped", "llm_unavailable")
    seeds = chain[0].suggest(10, [], set())
    assert seeds and all(s.url and s.url.startswith("https://") for s in seeds)


# ── 수집 허용(도메인) ───────────────────────────────────────────
def test_domain_policy_approves_blocks_and_holds_new_domains():
    policy = DomainPolicy()
    assert policy.status(KOREA).status == "approved"
    assert policy.status("https://kin.naver.com/qna/detail.naver?d1id=1").reason == "domain_blocked"
    assert policy.status("https://ko.wikiquote.org/wiki/x").reason == "domain_blocked"  # 명언 모음은 수집하지 않음
    assert policy.status("https://www.youth.go.kr/counsel/view?id=1").reason == "pii_detected"  # 상담 게시판 주소
    assert policy.status("http://www.korea.kr/x").status == "blocked"  # https 만
    assert policy.status("https://www.haneul-books.kr/intro").status == "pending"
    with_db = DomainPolicy(db_status={"www.haneul-books.kr": {"status": "approved", "basis": "담당자 승인",
                                                              "source_types": "publisher_intro"}})
    assert with_db.status("https://www.haneul-books.kr/intro").types == ["publisher_intro"]
    assert all(not d.startswith("*.") for d in policy.blocked_domains())  # 웹 검색 blocked_domains 형식


def verifier(policy: DomainPolicy | None = None) -> SourceVerifier:
    return SourceVerifier(PoliteApiClient("pytest", interval_s=0), policy or DomainPolicy(), user_agent="pytest")


def test_verifier_holds_new_domains_and_never_fetches_them():
    outcome = verifier().verify(SourceLead(**lead("https://www.haneul-books.kr/intro", source_type="publisher_intro")),
                                "openai_search")
    assert (outcome.status, outcome.reason) == ("held", "domain_pending")
    assert outcome.evidence["page"]["usage_status"] == "needs_review"
    no_url = verifier().verify(SourceLead(**lead(None)), "openai_search")
    assert (no_url.status, no_url.reason) == ("rejected", "url_unverified")
    blocked = verifier().verify(SourceLead(**lead("https://www.brainyquote.com/quotes/x")), "openai_search")
    assert (blocked.status, blocked.reason) == ("rejected", "domain_blocked")


# ── 확인기: 라이선스·원출처 점수·이용 상태 ──────────────────────────
@pytest.mark.parametrize(("html", "status"), [
    ('<a href="https://creativecommons.org/licenses/by/4.0/">CC BY</a>', "licensed"),
    ('<img alt="공공누리 제1유형">', "licensed"),
    ('<a href="https://creativecommons.org/publicdomain/zero/1.0/">CC0</a>', "public_domain"),
    ('<a href="https://creativecommons.org/licenses/by-nc/4.0/">CC BY-NC</a>', None),  # 비영리 조건 → 확인 필요
    ('<img alt="공공누리 제3유형">', None),
    ("<p>무단 전재 금지</p>", None),
])
def test_license_markers(html, status):
    assert license_of(html)[0] == status


def test_primary_score_prefers_official_sources():
    official_api = primary_score("www.mofa.go.kr", "speech", official_api=True)
    gov = primary_score("www.korea.kr", "speech")
    publisher = primary_score("www.haneul-books.kr", "publisher_intro", isbn_match=True)
    other = primary_score("news.example.com", "institution_record")
    assert official_api > gov > publisher > other >= MIN_PRIMARY_SCORE
    assert primary_score("news.example.com", "institution_record", content_match=False) < MIN_PRIMARY_SCORE
    assert primary_score("news.example.com", "interview", cited_by_wikiquote=True) == 70


def test_usage_status_round_trips_through_the_nine_field_rights_text():
    text = rights_text("needs_review", "출판사 소개", True)
    assert text.startswith("[확인 필요·최소 수집]")
    assert parse_rights(text)[:2] == ("needs_review", True)
    assert parse_rights("저작자 1943년 사망 — 국내 보호기간 만료")[:2] == ("public_domain", False)  # 예전 기록


# ── 개인정보·상담글 ────────────────────────────────────────────
def test_pii_patterns_match_the_web_guard():
    """웹 서버 가드(app/guards/pii.py)와 정규식이 같아야 함(Presidio 를 불러오지 않으려고 소스로 비교)."""
    tree = ast.parse((ROOT / "app" / "guards" / "pii.py").read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "_PATTERNS")
    # 이름 규칙(KR_NAME_INTRO)은 조각을 이어 붙인 식이라 뺌 — 수집기에는 없는 규칙(작품 속 인물 이름을 가리면 원문이 바뀜)
    web = {k.value: ast.literal_eval(v) for k, v in zip(node.value.keys, node.value.values) if k.value in PII_PATTERNS}
    for name, pattern in PII_PATTERNS.items():
        assert pattern.pattern == web[name][0][0]


def test_counseling_posts_and_personal_data_are_blocked():
    assert looks_like_counseling("문의: 900101-1234567")
    assert looks_like_counseling("작성자: 익명 조회수 12 댓글 3 고민 상담 부탁해요")
    assert not looks_like_counseling("대통령 시정연설 전문. 문의 02-123-4567")
    assert scrub("연락은 010-1234-5678 로") == "연락은 <KR_PHONE> 로"


# ── 사이트별 추출 ──────────────────────────────────────────────
def test_html_source_newlines_are_spaces_so_wrapped_lines_join():
    """2026-12-09 영상: 구텐베르크 논어가 줄마다 문단으로 갈라지던 문제 — 소스 줄바꿈은 공백, <br> 만 줄바꿈."""
    html = "<div><p>The Master said, Is it not pleasant\nto learn with a constant perseverance\nand application?</p>" \
           "<p>첫 줄<br>둘째 줄</p></div>"
    paras = extract_paragraphs(html, "p")
    assert paras[0] == "The Master said, Is it not pleasant to learn with a constant perseverance and application?"
    assert paras[1].splitlines() == ["첫 줄", "둘째 줄"]


def test_gutenberg_header_metadata_is_dropped():
    paras = ["Title: The Analects", "Author: Confucius", "Release date: May 1, 2002",
             "*** START OF THE PROJECT GUTENBERG EBOOK THE ANALECTS ***", "The Master said, ...",
             "*** END OF THE PROJECT GUTENBERG EBOOK THE ANALECTS ***", "Section 1. General Terms of Use"]
    assert clean_gutenberg(paras) == ["The Master said, ..."]
    html = "<div id='pg-header'>Title: x</div><main><p>본문 문단 하나입니다.</p></main>"
    assert extract_html(html, "p", "https://www.gutenberg.org/files/1/1-h/1-h.htm") == ["본문 문단 하나입니다."]


def test_generic_extractor_skips_menus_and_footers():
    html = ("<html><body><nav><a>메뉴</a><a>정책</a></nav><header>머리말</header>"
            "<article><p>존경하는 국민 여러분, 오늘 저는 함께 사는 법에 대해 말씀드리겠습니다.</p>"
            "<p>서로 다른 생각을 존중하는 것이 민주주의의 출발입니다.</p></article>"
            "<footer>저작권 안내 · 개인정보처리방침</footer></body></html>")
    assert extract_html(html, "auto", "https://www.korea.kr/x") == [
        "존경하는 국민 여러분, 오늘 저는 함께 사는 법에 대해 말씀드리겠습니다.", "서로 다른 생각을 존중하는 것이 민주주의의 출발입니다."]


def test_assembly_minutes_pdf_keeps_only_the_speakers_words():
    policy = (FIXTURES / "auto_kr_46c8d9a75c.pdf").read_bytes()  # 대통령 시정연설
    paras = pdf_paragraphs(policy, "speaker:대통령")
    assert paras[0] == "존경하는 국민 여러분, 의장님과 의원 여러분." and not any("의사일정" in p for p in paras)
    guest = pdf_paragraphs((FIXTURES / "auto_kr_8fb58eaff3.pdf").read_bytes(), "speaker:외빈")  # 외빈(통역)
    assert guest[0] == "존경하는 의장님, 의원 여러분." and not any("김진표" in p for p in guest)


def test_minimal_collection_keeps_the_sentence_and_its_neighbours_only():
    paras = ["첫 문장. 둘째 문장. 후보 문장입니다. 넷째 문장. 다섯째 문장.", "관계없는 문단."]
    body = minimal_body(paras, ["후보 문장입니다."], context=1)
    assert body.startswith("[최소 수집") and "둘째 문장. 후보 문장입니다. 넷째 문장." in body
    assert "첫 문장" not in body and "관계없는" not in body
    assert minimal_body(paras, ["없는 문장"]) == ""


# ── Open API 14~18 ────────────────────────────────────────────
def registry(handler) -> OpenApiRegistry:
    settings = make_settings(data_go_kr_service_key="SECRET-DATA-KEY", nl_cert_key="SECRET-NL-KEY",
                             assembly_api_key="SECRET-ASSEMBLY-KEY")
    return OpenApiRegistry(settings, transport=httpx.MockTransport(handler))


ASSEMBLY_OK = {"VCONFSNACONFLIST": [
    {"head": [{"list_total_count": 1}, {"RESULT": {"CODE": "INFO-000", "MESSAGE": "정상 처리되었습니다."}}]},
    {"row": [{"CONF_ID": "053000", "ERACO": "제21대", "SESS": "제410회", "DGR": "제10차", "CONF_DT": "2023-10-31",
              "CONF_KND": "국회본회의", "CMIT_NM": "국회본회의", "DOWN_URL": "https://record.assembly.go.kr/x.pdf"}]}]}


def test_assembly_speech_minutes_json_rows_nodata_and_key_errors():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=ASSEMBLY_OK)

    result = asyncio.run(registry(handler).fetch("assembly_policy", {"ERACO": "제21대", "pIndex": "1", "pSize": "1"}))
    assert result.items[0]["DOWN_URL"].endswith(".pdf") and result.total == 1
    assert "open.assembly.go.kr/portal/openapi/VCONFSNACONFLIST" in seen[0] and "Type=json" in seen[0]
    assert "SECRET-ASSEMBLY-KEY" not in json.dumps(result.to_dict(), ensure_ascii=False)

    nodata = {"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}}
    empty = asyncio.run(registry(lambda r: httpx.Response(200, json=nodata)).fetch("assembly_guest", {"ERACO": "제22대"}))
    assert empty.items == [] and empty.total == 0

    bad_key = "<RESULT><CODE>ERROR-290</CODE><MESSAGE>인증키가 유효하지 않습니다.</MESSAGE></RESULT>"
    with pytest.raises(ServiceError) as exc:
        asyncio.run(registry(lambda r: httpx.Response(200, text=bad_key, headers={"Content-Type": "text/xml"}))
                    .fetch("assembly_inaugural", {"ERACO": "제20대"}))
    assert exc.value.code == "UPSTREAM_AUTH"
    with pytest.raises(ServiceError) as wrong:  # ERACO 는 '제N대' 형식만
        asyncio.run(registry(handler).fetch("assembly_policy", {"ERACO": "21' OR 1=1"}))
    assert wrong.value.status_code == 422


@pytest.mark.parametrize(("code", "kind"), [("010", "UPSTREAM_AUTH"), ("000", "UPSTREAM_ERROR")])
def test_nl_isbn_error_codes(code, kind):
    body = {"ERR_CODE": code, "ERR_MESSAGE": "오류"}
    with pytest.raises(ServiceError) as exc:
        asyncio.run(registry(lambda r: httpx.Response(200, json=body)).fetch("nl_isbn", {"title": "토지"}))
    assert exc.value.code == kind


def test_nl_isbn_returns_docs_and_hides_the_key():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"TOTAL_COUNT": "1", "docs": [{"TITLE": "토지", "EA_ISBN": "9788900000000"}]})

    result = asyncio.run(registry(handler).fetch("nl_isbn", {"title": "토지", "page_size": "1"}))
    assert result.items[0]["EA_ISBN"] == "9788900000000" and "result_style=json" in seen[0]
    assert "SECRET-NL-KEY" not in json.dumps(result.to_dict(), ensure_ascii=False)


def test_mofa_speeches_ask_for_json_with_the_capitalised_return_type():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"response": {
            "header": {"resultCode": "0", "resultMsg": "정상"},
            "body": {"items": {"item": [{"title": "제주포럼 만찬사", "speecher": "외교부 장관", "updt_date": "2025-06-01",
                                         "content": "<p>내용</p>", "file_url": ""}]}, "totalCount": 1}}})

    result = asyncio.run(registry(handler).fetch("mofa_speech", {"pageNo": "1", "numOfRows": "1"}))
    assert "1262000/speechesService/getSpeeches" in seen[0] and "returnType=JSON" in seen[0]
    assert result.items[0]["speecher"] == "외교부 장관"


# ── 예의 있는 호출기 ────────────────────────────────────────────
def test_retry_after_is_honoured_up_to_the_retry_limit():
    sleeps: list[float] = []
    calls: list[int] = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"error": {"code": "maxlag", "info": "Waiting for wdqs1017: 6.68 seconds lagged"}},
                              headers={"Retry-After": "7"}, request=request)

    client = PoliteApiClient("pytest", interval_s=0, transport=httpx.MockTransport(handler), sleep=sleeps.append,
                             max_wait_s=30)
    assert client.get_json("wikidata", "verify", "https://www.wikidata.org/w/api.php", {}, "x") is None
    assert len(calls) == 1 + 3 and sleeps.count(7.0) == 3  # 기본 3번 다시 시도, Retry-After 7초
    assert client.calls[-1].reason == "server_busy"


def test_two_timeouts_open_the_circuit_for_the_rest_of_the_run():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    client = PoliteApiClient("pytest", interval_s=0, transport=httpx.MockTransport(handler), sleep=lambda s: None,
                             policies={"gutendex": ApiPolicy(timeout_s=20, breaker_threshold=2)})
    for _ in range(3):
        client.get_json("gutendex", "verify", "https://gutendex.com/books/", {"search": "x"}, "x")
    assert [(c.status, c.reason) for c in client.calls] == [
        ("failure", "timeout"), ("failure", "timeout"), ("skipped", "circuit_open")]
    assert client.is_open("gutendex") and not client.is_open("wikidata")


def test_keys_are_masked_in_logs(caplog):
    url = "https://apis.data.go.kr/x?serviceKey=SECRET1&pageNo=1&cert_key=SECRET2&KEY=SECRET3"
    assert mask_secrets(url) == "https://apis.data.go.kr/x?serviceKey=***&pageNo=1&cert_key=***&KEY=***"
    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info('HTTP Request: GET %s "HTTP/1.1 200 OK"', url)
    assert "SECRET" not in caplog.text and "serviceKey=***" in caplog.text
