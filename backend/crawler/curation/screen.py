"""① 규칙 검사 — AI 를 부르기 전에 값싸게 거릅니다(LLM 비용·지연 절약, 위험 문장은 AI 에게도 보내지 않음).

판정
    passed       : AI 판정으로 넘김
    rule_rejected: 길이·옛한글·민감 표현·개인정보·위기 표현·본문 외 문장·끝나지 않은 문장·소설 속 장면·번역 필요
    needs_human  : 이용 범위 확인 필요(이용허락 표시·확인 필요 글, 출처 글 정보 없음)

이용 확인 상태(crawl_page_meta.usage_status)
    public_domain    → 자동 선별 가능(저작권 만료)
    political_speech → 자동 선별 가능(저작권법 제24조 공개 정치연설) — AI 판정이 정치적 주장 문장은 뺌
    licensed·needs_review·글 없음 → 사람 확인(라이선스 조건은 회사 담당자가 검토 — PROJECT_PROPOSAL.md)
"""

from __future__ import annotations

import logging
import re

from app.rag.crisis import detect_crisis
from app.rag.tokenizer import is_story_scene
from crawler.curation.models import CandidateRow, Screened
from crawler.discovery.pii import pii_hits
from crawler.pipeline import (
    ARCHAIC_HANGUL,
    BOILERPLATE,
    HANJA,
    SENSITIVE_PATTERNS,
    difficulty_score,
)

logger = logging.getLogger("crawler.curation")

AUTO_USAGE = frozenset({"public_domain", "political_speech"})
HANGUL = re.compile(r"[가-힣]")
LETTER = re.compile(r"[A-Za-z가-힣]")
# 한국어 문장 끝(평서·의문·명령·감탄·시 행) — 이걸로 끝나지 않으면 잘린 조각으로 봄
SENTENCE_END = re.compile(r"([다요라까네지오소죠냐자게세래군나]|[.!?…])[\s\"'”’」』)\]]*$")
LEADING_FRAGMENT = re.compile(r"^(그러나|그래서|그러므로|그리고|하지만|그런데|그는|그녀는|그들은|이것은|저것은|또한|및)\b")
DIGITS = re.compile(r"\d")


class RuleScreen:
    """규칙 검사기(상태 없음 — 문장마다 같은 결과)."""

    def __init__(self, min_chars: int = 10, max_chars: int = 90, max_difficulty: float = 0.6) -> None:
        """길이·난이도 기준."""
        self.min_chars = max(2, min_chars)
        self.max_chars = max(self.min_chars + 1, max_chars)
        self.max_difficulty = max_difficulty

    def check(self, row: CandidateRow) -> Screened:
        """후보 1건을 판정합니다(예외는 '규칙 제외'로 — 이상한 문장이 다음 단계로 가지 않게)."""
        text = (row.text or "").strip()
        try:
            reasons: list[str] = []
            length = len(text)
            if length < self.min_chars:
                reasons.append("too_short")
            elif length > self.max_chars:
                reasons.append("too_long")
            letters = len(LETTER.findall(text)) or 1
            if len(HANGUL.findall(text)) / letters < 0.7 or (row.page and row.page.language not in {"ko", ""}):
                reasons.append("translation_needed")
            if ARCHAIC_HANGUL.search(text) or HANJA.search(text):
                reasons.append("archaic")
            if any(re.search(p, text, re.IGNORECASE) for p in SENSITIVE_PATTERNS.values()):
                reasons.append("sensitive")
            if pii_hits(text):
                reasons.append("pii")
            if detect_crisis(text):
                reasons.append("crisis")
            if is_story_scene(text):
                reasons.append("story_scene")
            if BOILERPLATE.search(text) or len(DIGITS.findall(text)) > 4:
                reasons.append("boilerplate")
            if not SENTENCE_END.search(text) or LEADING_FRAGMENT.search(text):
                reasons.append("fragment")
            difficulty = difficulty_score(text, "ko")
            if difficulty > self.max_difficulty:
                reasons.append("hard")
            if reasons:
                return Screened(row, "rule_rejected", reasons, difficulty)
            if row.page is None:
                return Screened(row, "needs_human", ["no_page"], difficulty)
            if row.page.usage_status not in AUTO_USAGE:
                return Screened(row, "needs_human", ["rights_review"], difficulty)
            return Screened(row, "passed", [], difficulty)
        except Exception:
            logger.exception("규칙 검사 실패 candidate=%s — 규칙 제외로 둡니다", row.candidate_id)
            return Screened(row, "rule_rejected", ["boilerplate"], 1.0)
