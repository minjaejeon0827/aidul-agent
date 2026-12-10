"""사이트별 본문 추출 — 도메인별 위치 설정 + 일반 본문 추출기 + PDF 회의록 + 최소 수집.

    sources.yaml selector 칸        추출 방법
    ──────────────────────────────  ─────────────────────────────────────────────────────────────
    CSS 선택자(예: div.poem p)       그 위치의 문단(기존 그대로). 도메인 규칙의 '지울 요소'를 먼저 지움
    auto                            일반 본문 추출기 — 메뉴·머리말·꼬리말·댓글을 지우고 문단이 가장 많이 모인 영역을 고름
    pdf / speaker:<표시>             PDF 글자 추출(pypdf). speaker:대통령 이면 회의록에서 '◯대통령 …' 발언 부분만
    text                            Open API 가 준 본문(외교부 연설문) — 2단계가 남긴 파일을 그대로 문단으로

도메인 규칙(SITE_RULES)은 사람이 확인해 넣습니다. 새 도메인을 승인할 때 본문 위치를 알면 여기에 한 줄 추가하고,
모르면 auto 로 시작해 게시판 '원문'을 보고 고칩니다(docs/templates/CRAWL_DOMAIN_APPROVAL_TEMPLATE.md).
"""

from __future__ import annotations

import io
import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from crawler.pipeline import extract_paragraphs

logger = logging.getLogger(__name__)

WIKISOURCE = {"selector": "div.mw-parser-output div.poem p, div.mw-parser-output p",
              "drop": "div.licenseContainer, div.license-container, .ws-noexport, .mw-references-wrap, ol.references"}
GUTENBERG = {"drop": "#pg-header, #pg-footer, section.pg-boilerplate, div.pg-boilerplate, .pg-boilerplate, "
                     "#pg-machine-header, #pg-start-separator, #pg-end-separator", "gutenberg": True}
SITE_RULES: dict[str, dict[str, Any]] = {
    "ko.wikisource.org": WIKISOURCE,
    "en.wikisource.org": WIKISOURCE,
    "www.gutenberg.org": GUTENBERG,
    "gutenberg.org": GUTENBERG,
}
GENERIC_DROP = ("script, style, noscript, nav, header, footer, aside, form, iframe, button, [role=navigation], "
                "[role=banner], [role=contentinfo], [aria-hidden=true], .breadcrumb, .share, .sns, .comment, .comments, "
                ".related, .recommend, .advert, .ad, .footer, .header, .gnb, .lnb, .snb, .skip, .pagination")
GUTENBERG_META = re.compile(r"^(title|author|translator|editor|release date|most recently updated|language|credits|"
                            r"produced by|e-?text prepared by|original publication|this ebook is for the use)\s*:", re.IGNORECASE)
GUTENBERG_START = re.compile(r"\*\*\*\s*start of (the|this) project gutenberg", re.IGNORECASE)
GUTENBERG_END = re.compile(r"\*\*\*\s*end of (the|this) project gutenberg", re.IGNORECASE)
SPEAKER_MARK = re.compile(r"(?m)^\s*[◯○]\s*(?=\S)")
CHAIR_ROLES = re.compile(r"^(의장|부의장|사무총장|의사국장|위원장|간사|의원|국무총리|부총리|장관|대통령)")


def host_rule(url: str) -> dict[str, Any]:
    """URL 호스트의 사이트 규칙."""
    from urllib.parse import urlsplit

    return SITE_RULES.get((urlsplit(url).hostname or "").lower(), {})


def clean_gutenberg(paragraphs: list[str]) -> list[str]:
    """구텐베르크 머리말·꼬리말(제목·저자·발행일·라이선스) 제거."""
    start = next((i + 1 for i, p in enumerate(paragraphs) if GUTENBERG_START.search(p)), 0)
    end = next((i for i, p in enumerate(paragraphs) if GUTENBERG_END.search(p)), len(paragraphs))
    return [p for p in paragraphs[start:end] if not GUTENBERG_META.match(p)]


def generic_paragraphs(html: str) -> list[str]:
    """일반 본문 추출기: 군더더기를 지운 뒤 '문단 글자 수 × (1 - 링크 비율)'이 가장 큰 영역의 문단."""
    soup = BeautifulSoup(html, "lxml")
    for junk in soup.select(GENERIC_DROP):
        junk.decompose()
    best: Any = None
    best_score = 0.0
    for node in soup.find_all(["article", "main", "section", "div", "td"]):
        paras = node.find_all(["p", "blockquote", "li"], recursive=True)
        text_len = sum(len(p.get_text(" ", strip=True)) for p in paras)
        if text_len < 80:
            continue
        link_len = sum(len(a.get_text(" ", strip=True)) for a in node.find_all("a"))
        score = text_len * (1 - min(link_len / max(text_len, 1), 1.0))
        if node.name in {"article", "main"}:
            score *= 1.2
        if score > best_score:
            best, best_score = node, score
    if best is None:
        best = soup.body or soup
    marker = "data-aidul-main"
    best[marker] = "1"
    return extract_paragraphs(str(soup), f"[{marker}] p, [{marker}] blockquote, [{marker}] li")


def extract_html(html: str, selector: str, url: str) -> list[str]:
    """HTML 본문 추출(사이트 규칙 → 선택자 또는 일반 추출기)."""
    rule = host_rule(url)
    chosen = (selector or "").strip()
    if not chosen or chosen == "auto":
        paragraphs = extract_paragraphs(html, rule["selector"], rule.get("drop")) if rule.get("selector") \
            else generic_paragraphs(html)
    else:
        paragraphs = extract_paragraphs(html, chosen, rule.get("drop"))
    if rule.get("gutenberg"):
        paragraphs = clean_gutenberg(paragraphs)
    return paragraphs


def _join_lines(block: str) -> str:
    """PDF 줄바꿈(쪽 폭에서 끊긴 줄)을 이어 한 문단으로."""
    lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
    lines = [ln for ln in lines if not re.fullmatch(r"[-–]?\s*\d{1,4}\s*[-–]?", ln)]  # 쪽 번호
    return re.sub(r"\s+", " ", " ".join(lines)).strip()


def pdf_paragraphs(data: bytes, selector: str) -> list[str]:
    """PDF(국회 회의록) → 문단. selector 가 speaker:<표시> 이면 그 발언자 부분만(다른 의원 발언·의사 진행은 빼고)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    text = "\n".join((page.extract_text() or "") for page in reader.pages)
    if not text.strip():
        return []
    want = selector.split(":", 1)[1].strip() if selector.startswith("speaker:") else ""
    if want:
        marks = list(SPEAKER_MARK.finditer(text))
        segments = [text[m.end():(marks[i + 1].start() if i + 1 < len(marks) else len(text))]
                    for i, m in enumerate(marks)]
        if want == "외빈":  # 외빈 연설: 의장·의원 등 국회 쪽 발언자가 아닌 가장 긴 발언
            picked = sorted((s for s in segments if not CHAIR_ROLES.match(s.strip())), key=len, reverse=True)[:1]
        else:
            picked = [s for s in segments if s.strip().startswith(want)]
        if not picked:
            return []
        text = "\n\n".join(_drop_label(s) for s in picked)
    blocks = re.split(r"\n\s*\n|(?<=[.!?다요])\s*\n(?=\S)", text)
    return [p for p in (_join_lines(b) for b in blocks) if len(p) >= 8]


def _drop_label(segment: str) -> str:
    """발언 앞의 발언자 표시('대통령 윤석열', '캐나다 총리 ○○○')를 뗍니다."""
    lines = segment.strip().splitlines()
    if lines and len(lines[0]) <= 40 and not re.search(r"[.!?다요]$", lines[0].strip()):
        return "\n".join(lines[1:])
    interpreted = re.match(r"^[^.!?\n]{2,40}?\((통역|번역)\)\s*", segment.strip())  # 외빈: '캐나다 총리 ○○○ (통역)'
    if interpreted:
        return segment.strip()[interpreted.end():]
    return re.sub(r"^\S+\s+\S{2,4}\s+", "", segment.strip())


def text_paragraphs(text: str) -> list[str]:
    """Open API 본문(빈 줄로 나뉜 글) → 문단."""
    return [re.sub(r"\s+", " ", b).strip() for b in re.split(r"\n\s*\n", text or "") if b.strip()]


def minimal_body(paragraphs: list[str], sentences: list[str], context: int = 1, max_chars: int = 6000) -> str:
    """최소 수집: 후보 문장이 든 문단에서 그 문장과 앞뒤 context 문장만 남깁니다(권리가 살아 있는 출처).

    전체 본문을 보관하지 않으므로 게시판 '원문'에는 발췌만 보이고, 링크로 원출처를 엽니다.
    """
    keep: list[str] = []
    wanted = [s for s in sentences if s]
    for para in paragraphs:
        parts = [x.strip() for x in re.split(r"(?<=[.!?。])\s+", para) if x.strip()]
        hits = {i for i, part in enumerate(parts) if any(w in part or part in w for w in wanted)}
        if not hits:
            continue
        idx = sorted({j for i in hits for j in range(max(0, i - context), min(len(parts), i + context + 1))})
        keep.append(" … ".join(" ".join(parts[a:b + 1]) for a, b in _runs(idx)))
        if sum(len(k) for k in keep) >= max_chars:
            break
    return ("[최소 수집 — 후보 문장과 앞뒤 맥락만 보관, 전체는 원문 링크]\n\n" + "\n\n".join(keep))[:max_chars] if keep else ""


def _runs(indices: list[int]) -> list[tuple[int, int]]:
    """연속한 번호 묶음 [(시작, 끝)]."""
    runs: list[tuple[int, int]] = []
    for i in indices:
        if runs and i == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs
