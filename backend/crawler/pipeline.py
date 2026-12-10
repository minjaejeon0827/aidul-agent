"""문구 후보 정제 파이프라인: 파싱 → 문장 분리 → 필터 → 중복 제거 → 태그 제안 → 저장.

PROJECT 요구 흐름: 300~500개 수집 → 중복·부적합 제거 → 100~150개 선별(사람 검토).
이 모듈은 '후보(collected)'까지 만들고, 선별(selected)은 LABEL_GUIDELINE.md 에 따라 사람이 합니다.

디자인 패턴: Pipeline(Chain of Responsibility 변형) — 각 단계가 후보를 걸러 다음 단계로 넘깁니다.
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# 청소년 문구로 부적합할 수 있는 표현(자동 제외가 아니라 '검토 필요' 사유로 기록)
SENSITIVE_PATTERNS = {
    "죽음·자해": r"죽(음|어|는다|었)|자살|목숨|무덤|death|die|grave|suicide",
    "술·폭력": r"술잔|취하|칼|피를|blood|wine|kill|sword",
    "차별 가능 표현": r"계집|오랑캐|savage",
}
# 편집 안내문·장 제목 같은 본문 외 문장(자동 제외)
BOILERPLATE = re.compile(r"저작권|라이선스|위키문헌|project gutenberg|gutenberg|ebook|license|^chapter\b|^제\s*\d+\s*장|^[ivxlcdm]+\.?$",
                         re.I)
ARCHAIC_HANGUL = re.compile(r"[ᄀ-ᇿ㄰-㆏ꥠ-꥿ힰ-퟿]")  # 옛한글·자모
HANJA = re.compile(r"[一-鿿]")


@dataclass
class Candidate:
    """수집 후보 1건."""

    raw_text: str
    author: str
    work_title: str
    source_name: str
    source_url: str
    language: str
    rights: str
    normalized_hash: str = ""
    status: str = "collected"  # collected | duplicate | excluded
    exclude_reason: str = ""
    review_flags: list[str] = field(default_factory=list)
    suggested_topics: list[str] = field(default_factory=list)
    difficulty: float = 0.0


def normalize(text: str) -> str:
    """비교용 정규화: NFKC, 공백·문장부호 제거, 소문자."""
    text = unicodedata.normalize("NFKC", text).lower()
    return re.sub(r"[\s\W_]+", "", text)


def text_hash(text: str) -> str:
    """정규화 문자열의 SHA-256."""
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


BREAK_MARK = "\ue000"  # <br> 자리 표시(공백 문자가 아니라서 공백 정리에 지워지지 않음)


def extract_paragraphs(html: str, selector: str, drop: str | None = None) -> list[str]:
    """BeautifulSoup4 로 본문 문단을 뽑습니다(스크립트·각주·편집 링크 제거).

    줄바꿈은 ``<br>``(시의 행 나눔)만 살리고, HTML 소스의 줄바꿈(70자마다 줄을 바꿔 쓴 구텐베르크 HTML 등)은
    공백으로 바꿉니다. 예전에는 소스 줄바꿈까지 행으로 보아, 산문 한 문단이 '시'로 잘려(2행씩 ' / ' 로 묶임)
    문장 후보가 깨지고 게시판 원문이 줄마다 끊겨 보였습니다(2026-12-09 시연 영상의 『논어』 원문). ``<pre>`` 는 그대로 둡니다.

    Args:
        drop: 더 지울 요소의 CSS 선택자(사이트별 규칙 — crawler/extractors.py).
    """
    try:
        soup = BeautifulSoup(html, "lxml")
        junk_selector = "script, style, sup.reference, span.mw-editsection, nav, footer, table.metadata"
        for junk in soup.select(junk_selector + (f", {drop}" if drop else "")):
            junk.decompose()
        paragraphs: list[str] = []
        for node in soup.select(selector):
            if node.name == "pre" or node.find_parent("pre") is not None:
                text = node.get_text("", strip=False)
            else:
                for br in node.find_all("br"):
                    br.replace_with(BREAK_MARK)
                text = re.sub(r"\s+", " ", node.get_text(" ", strip=False)).replace(BREAK_MARK, "\n")
            text = re.sub(r"[ \t\u00a0]*\n[ \t\u00a0]*", "\n", text)
            text = re.sub(r"[ \t\u00a0]+", " ", text).strip()
            if text:
                paragraphs.append(text)
        return paragraphs
    except Exception:
        logger.exception("HTML 파싱 실패")
        return []
    finally:
        logger.debug("문단 추출 완료")


def split_sentences(paragraph: str, language: str) -> list[str]:
    """언어별 문장 분리. 한국어는 Kiwi, 그 밖은 정규식. 시(줄바꿈)는 2~4행 묶음으로 자릅니다."""
    try:
        lines = [ln.strip() for ln in paragraph.split("\n") if ln.strip()]
        if len(lines) >= 3:  # 시·운문: 짧은 연(stanza) 단위가 인용에 적합
            return [" / ".join(lines[i:i + 2]) for i in range(0, len(lines), 2)]
        text = " ".join(lines)
        if language == "ko":
            from app.rag.tokenizer import KoreanTokenizer

            kiwi = KoreanTokenizer.instance()._kiwi  # noqa: SLF001 — 같은 싱글톤 재사용
            return [s.text.strip() for s in kiwi.split_into_sents(text)]
        return [s.strip() for s in re.split(r"(?<=[.!?。])\s+", text) if s.strip()]
    except Exception:
        logger.exception("문장 분리 실패 — 문단 그대로 사용")
        return [paragraph]


def difficulty_score(text: str, language: str) -> float:
    """읽기 난이도(0 쉬움 ~ 1 어려움): 길이, 한자·옛한글 비율, 평균 어절 길이."""
    try:
        length_penalty = min(len(text) / 160, 1.0)
        hanja = len(HANJA.findall(text)) / max(len(text), 1)
        archaic = 1.0 if ARCHAIC_HANGUL.search(text) else 0.0
        words = text.split()
        avg_word = sum(len(w) for w in words) / max(len(words), 1)
        word_penalty = min(avg_word / (8 if language == "en" else 5), 1.0)
        return round(0.35 * length_penalty + 0.25 * min(hanja * 5, 1) + 0.2 * archaic + 0.2 * word_penalty, 3)
    except Exception:
        logger.exception("난이도 계산 실패")
        return 1.0


def suggest_topics(text: str) -> list[str]:
    """서비스와 같은 맥락 규칙으로 주제 태그를 '제안'합니다(최종 라벨은 사람이 확정)."""
    try:
        from app.rag.context import analyze_context

        return analyze_context(text).topic_hints
    except Exception:
        logger.exception("주제 제안 실패")
        return []


class CandidatePipeline:
    """후보 정제 파이프라인."""

    def __init__(self, min_len: int = 8, max_len: int = 160, max_difficulty: float = 0.75,
                 near_dup_threshold: float = 0.8) -> None:
        """필터 기준을 설정합니다."""
        self.min_len = min_len
        self.max_len = max_len
        self.max_difficulty = max_difficulty
        self.near_dup_threshold = near_dup_threshold
        self._seen_hash: set[str] = set()
        self._seen_tokens: list[set[str]] = []

    def build(self, html: str, source: dict) -> list[Candidate]:
        """HTML 한 페이지에서 후보를 만듭니다."""
        return self.build_from_paragraphs(extract_paragraphs(html, source.get("selector", "p")), source)

    def build_from_paragraphs(self, paragraphs: list[str], source: dict) -> list[Candidate]:
        """이미 뽑은 본문 문단에서 후보를 만듭니다(본문을 따로 보관할 때 HTML 을 두 번 파싱하지 않도록)."""
        out: list[Candidate] = []
        try:
            for para in paragraphs:
                for sent in split_sentences(para, source.get("language", "ko")):
                    out.append(self._evaluate(Candidate(
                        raw_text=sent, author=source.get("author", ""), work_title=source.get("work", ""),
                        source_name=source.get("name", source.get("id", "")), source_url=source["url"],
                        language=source.get("language", "ko"), rights=source.get("rights", ""))))
            return out
        finally:
            logger.info("후보 %s건 생성 (%s)", len(out), source.get("id"))

    def _tokens(self, text: str, language: str) -> set[str]:
        """근접 중복 판정용 토큰 집합(한국어 Kiwi, 그 밖 단어)."""
        if language == "ko":
            from app.rag.tokenizer import cached_content_tokens

            return set(cached_content_tokens(text))
        return {w for w in re.findall(r"[a-z一-鿿]+", text.lower()) if len(w) > 2}

    def _evaluate(self, cand: Candidate) -> Candidate:
        """길이·난이도·중복·민감 표현을 차례로 검사합니다."""
        try:
            text = cand.raw_text
            cand.normalized_hash = text_hash(text)
            if not self.min_len <= len(text) <= self.max_len:
                cand.status, cand.exclude_reason = "excluded", f"길이 {len(text)}자"
                return cand
            too_few_words = (len(re.findall(r"[\u4e00-\u9fff]", text)) < 4 if cand.language == "zh"
                             else len(re.findall(r"\w+", text)) < 3)
            if BOILERPLATE.search(text.strip().strip('"“”')) or too_few_words:
                cand.status, cand.exclude_reason = "excluded", "본문 외 문장(안내문·제목)"
                return cand
            cand.difficulty = difficulty_score(text, cand.language)
            if cand.difficulty > self.max_difficulty:
                cand.status, cand.exclude_reason = "excluded", f"난이도 {cand.difficulty}"
                return cand
            if cand.normalized_hash in self._seen_hash:
                cand.status, cand.exclude_reason = "duplicate", "완전 중복"
                return cand
            tokens = self._tokens(text, cand.language)
            for seen in self._seen_tokens:
                union = tokens | seen
                if union and len(tokens & seen) / len(union) >= self.near_dup_threshold:
                    cand.status, cand.exclude_reason = "duplicate", "근접 중복(Jaccard)"
                    return cand
            self._seen_hash.add(cand.normalized_hash)
            if tokens:
                self._seen_tokens.append(tokens)
            cand.review_flags = [name for name, pat in SENSITIVE_PATTERNS.items() if re.search(pat, text, re.I)]
            cand.suggested_topics = suggest_topics(text) if cand.language == "ko" else []
            return cand
        except Exception:
            logger.exception("후보 평가 실패")
            cand.status, cand.exclude_reason = "excluded", "평가 오류"
            return cand


def write_outputs(cands: Iterable[Candidate], out_dir: Path) -> dict[str, int]:
    """CSV(utf-8-sig, 엑셀 호환)·JSON 으로 저장하고 상태별 건수를 돌려줍니다."""
    rows = [asdict(c) for c in cands]
    out_dir.mkdir(parents=True, exist_ok=True)
    stats: dict[str, int] = {}
    try:
        with (out_dir / "candidates.csv").open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["raw_text"])
            writer.writeheader()
            for row in rows:
                row = {**row, "review_flags": "|".join(row.get("review_flags", [])),
                       "suggested_topics": "|".join(row.get("suggested_topics", []))}
                writer.writerow(row)
        (out_dir / "candidates.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        for row in rows:
            stats[row["status"]] = stats.get(row["status"], 0) + 1
        return stats
    finally:
        logger.info("후보 저장 %s → %s", stats, out_dir)


def save_to_mysql(cands: Iterable[Candidate]) -> int:
    """quote_candidates 테이블에 저장합니다(파라미터 바인딩, 중복 해시는 무시)."""
    from app.core.config import get_settings
    from app.db.mysql import MySQLPool

    rows = [(c.raw_text[:1000], c.normalized_hash, c.author[:100], c.work_title[:200], c.source_name[:100],
             c.source_url[:500], c.status, c.exclude_reason[:100] or None) for c in cands]
    try:
        pool = MySQLPool.instance(get_settings())
        return pool.execute_many(
            "INSERT IGNORE INTO quote_candidates (raw_text, normalized_hash, author, work_title, source_name, "
            "source_url, status, exclude_reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", rows)
    except Exception:
        logger.exception("MySQL 저장 실패")
        raise
    finally:
        logger.info("MySQL 저장 시도 %s건", len(rows))
