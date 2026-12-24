"""오프라인(규칙 기반) LLM 대체 공급자.

목적:
    - OpenAI API 키가 없는 개발·테스트·CI·데모 환경에서도 LangGraph 전체 흐름을 그대로 검증합니다.
    - 결과가 결정적(deterministic)이라 회귀 테스트·평가 기준선(baseline)으로 쓰기 좋습니다.

주의:
    - 응답 품질의 상한은 gpt-6-luna(온라인) 쪽이 훨씬 높습니다. 평가 보고서에서 두 모드를 구분해 보고합니다.
"""

from __future__ import annotations

import logging
import re

from app.llm.base import (
    ConnectContext,
    GuessContext,
    LLMProvider,
    ReflectContext,
    SelectionContext,
)
from app.llm.tone import hook_of, policy_of
from app.llm.vision_features import DrawingFeatures
from app.rag.tokenizer import KoreanTokenizer
from app.schemas.drawing import LLMConnection, LLMGuess, LLMReflection
from app.schemas.quotes import LLMSelection

logger = logging.getLogger(__name__)


def has_batchim(word: str) -> bool:
    """마지막 글자에 받침이 있는지 확인합니다(조사 선택용)."""
    if not word:
        return False
    code = ord(word[-1]) - 0xAC00
    return 0 <= code <= 11171 and code % 28 != 0


def josa(word: str, pair: tuple[str, str]) -> str:
    """받침 유무에 따라 조사를 붙입니다. pair=(받침 있을 때, 없을 때)."""
    return word + (pair[0] if has_batchim(word) else pair[1])


SCENE_ACTIVITY = {
    "바닷가": "물놀이하는", "밤하늘": "별을 구경하는", "공원": "소풍 가는", "눈 오는 날": "눈사람 만드는",
    "생일 파티": "생일 파티 하는", "무지개": "무지개를 보는", "집": "집에서 노는", "나무": "나무 아래에서 노는",
}
CATEGORY_GUESSES = {
    "바다 동물": {"blue": "고래", "gray": "고래", "orange": "물고기", "red": "문어", "green": "거북이", "_": "물고기"},
    "동물": {"orange": "고양이", "brown": "강아지", "gray": "코끼리", "green": "개구리", "blue": "물고기", "_": "토끼"},
    "탈것": {"red": "소방차", "yellow": "버스", "blue": "자동차", "gray": "기차", "_": "자동차"},
    "음식": {"red": "딸기", "pink": "케이크", "yellow": "바나나", "brown": "빵", "_": "과일"},
    "날씨": {"white": "눈", "blue": "비", "yellow": "맑은 날", "_": "구름"},
    "사람": {"_": "친구들"},
    # E2E 2차 F-04: "힘이 세고 뿔이 있는 곤충들이야" → "힘 그림일까?" (곤충 범주가 없어 첫 명사 '힘'을 씀)
    "곤충": {"brown": "장수풍뎅이", "dark": "사슴벌레", "green": "사마귀", "yellow": "나비", "red": "무당벌레", "_": "곤충"},
}
CATEGORY_WORDS = {
    "바다 동물": ("바다에 사는", "바닷속", "물속에 사는", "바다 동물"),
    "동물": ("동물", "애완", "반려", "짐승"), "탈것": ("탈것", "차", "타는", "타고", "자동차"),
    "음식": ("음식", "먹는", "먹을", "과일", "간식"), "날씨": ("날씨", "계절"), "사람": ("사람", "친구", "누구"),
    "곤충": ("곤충", "벌레", "풍뎅이"),
}
# 힌트에서 '추측 대상'으로 쓰지 않을 낱말(한 글자 위치·단위어 등). 꽃·집·해·별처럼 한 글자 대상은 씀
HINT_STOP_NOUNS = frozenset({"힌트", "정답", "그림", "거", "것", "수", "때", "곳", "눈", "키", "등", "데", "안", "밖", "위",
                             "옆", "속", "앞", "뒤", "밑", "쪽", "번", "개",
                             # 2026-12-22: 생김새·성질을 말하는 낱말은 '무엇을 그렸나'의 답이 아님("힘이 세고…" → "힘 그림일까?")
                             "힘", "색", "색깔", "모양", "크기", "기분", "느낌", "생각", "마음", "이름", "지금", "오늘", "정도",
                             "말", "사실", "하나", "둘", "뿔", "다리", "날개", "꼬리"})
# 사람이 아닌 대상이 '뭐 하고 있게?'일 때 차례로 추측할 활동(그림을 못 보는 규칙 엔진이라 흔한 것부터)
OBJECT_ACTIVITIES = ("쿨쿨 자는", "신나게 노는", "맛있게 먹는")
CONFIRM_WORDS = ("맞아", "맞았", "맞어", "그거야", "응 ")
PEOPLE_WORDS = ("가족", "엄마", "아빠", "동생", "형", "누나", "언니", "오빠", "친구", "할머니", "할아버지", "우리")
ACTIVITY_ASK = re.compile(r"(뭘|뭐|무엇을|무얼)\s*하(는지|고)|하는 (거|것)|뭐 해|무슨 놀이|어디 (가|갔)")
SUBJECT_PATTERNS = (
    re.compile(r"([^\s!?.]+(?:\s[^\s!?.]+)?)(?:을|를) 그린 걸까"),
    re.compile(r"((?:\S+\s){0,3}\S+ 모습)일까"),
    re.compile(r"(\S+(?:\s\S+)?) 그림일까"),
    re.compile(r"(\S+)일까\?"),
)


def subject_of(text: str) -> str:
    """오프라인 추측 문장에서 추측 대상(명사구)을 뽑습니다."""
    question = re.split(r"(?<=[.!])\s+", (text or "").strip())[-1]
    for pattern in SUBJECT_PATTERNS:
        m = pattern.search(question)
        if m:
            return m.group(1).strip()[:30]
    return ""


class OfflineProvider(LLMProvider):
    """규칙 기반 공급자."""

    name = "offline-rules"

    async def select_quote(self, ctx: SelectionContext) -> LLMSelection:
        """후보 점수·메시지 선호도로 문구를 고릅니다."""
        if ctx.out_of_scope or not ctx.candidates:
            return LLMSelection(selected_quote_id=None, reason="상황에 맞는 문장을 찾지 못했어요.")
        best: tuple[float, dict] | None = None
        fresh = [c for c in ctx.candidates if not c.get("seen")]  # 방금 본 문장은 새 문장이 없을 때만
        for cand in fresh or ctx.candidates:
            score = float(cand["retrieval_score"])
            msgs = set(cand["message_codes"])
            score += 0.012 * len(set(cand["topic_codes"]) & set(ctx.topics))
            score += 0.018 * len(msgs & set(ctx.preferred_messages))
            if msgs & set(ctx.discouraged_messages) and not msgs & set(ctx.preferred_messages):
                score -= 0.03
            if cand.get("difficulty") == "medium":
                score -= 0.002
            if best is None or score > best[0]:
                best = (score, cand)
        if best is None:  # 후보가 있으면 일어나지 않지만, assert 대신 명시적으로 처리(-O 실행 시에도 안전)
            raise ValueError("선택할 후보가 없습니다.")
        cand = best[1]
        topic_hit = [t for t in cand["topic_codes"] if t in ctx.topics]
        if not topic_hit and not (set(cand["message_codes"]) & set(ctx.preferred_messages)) and cand["dense"] < 0.12:
            return LLMSelection(selected_quote_id=None, reason="상황에 충분히 맞는 문장이 없어요.")
        msg_hit = [m for m in cand["message_codes"] if m in ctx.preferred_messages] or cand["message_codes"][:1]
        # 말투(2026-12-23): 또래 친구 반말 — 이야기 속 낱말 + 문구 뜻풀이(원문 인용 없음)
        reason = policy_of(ctx.tone).reason_for(cand["quote_id"], cand["meaning"], hook=hook_of(ctx.summary, ctx.topics),
                                                angle=ctx.angle)
        return LLMSelection(selected_quote_id=cand["quote_id"], reason=reason, used_message_tags=msg_hit)

    async def guess_drawing(self, ctx: GuessContext) -> LLMGuess:
        """색·위치 단서와 아이의 힌트로 추측 문장을 만듭니다(이전 추측·대상은 피함).

        후보 순서: 힌트 범주(동물이라면… 물고기일까?) → 힌트 낱말(로봇 그림일까?) → 힌트를 그대로 되받기
        (바다에 사는 큰 동물일까?) → 그림 색·모양 단서. 추측 차례에는 늘 무언가를 추측합니다(힌트만 다시 조르지 않음).
        """
        feats: DrawingFeatures = ctx.features or DrawingFeatures(clues=["여러 가지 색"], scenes=["재미있는 장면"],
                                                                generic=True)
        hint_text = " ".join(ctx.hints)
        clue = feats.clues[0]
        candidates: list[tuple[str, str]] = []
        try:
            if hint_text:
                candidates.extend(self._from_hint(hint_text, ctx.hints[-1], feats, ctx.previous_subjects))
            for scene in feats.scenes:
                candidates.append((f"{josa(clue, ('이', '가'))} 보이네! {josa(scene, ('을', '를'))} 그린 걸까?", scene))
            for extra in feats.clues[1:]:
                candidates.append((f"{josa(extra, ('도', '도'))} 있네. {extra.split()[-1]} 그림일까?", extra.split()[-1]))
        except Exception:
            logger.warning("오프라인 추측 후보 만들기 실패 — 기본 문장 사용", exc_info=True)
        used = set(ctx.previous_subjects)
        for text, subject in candidates:
            if text not in ctx.previous_guesses and len(text) <= 60 and subject not in used:
                return LLMGuess(guess=text, subject=subject[:30], clues=feats.clues[:3],
                                ack="아~ 그렇구나!" if hint_text else "", observations=feats.clues[:4])
        fallback = next((c for c in ("즐거운 하루", "신나는 놀이", "좋아하는 것") if c not in used), "즐거운 하루")
        return LLMGuess(guess=f"음~ 그럼 {josa(fallback, ('을', '를'))} 그린 걸까?", subject=fallback,
                        clues=feats.clues[:3], ack="아~ 그렇구나!" if hint_text else "", observations=feats.clues[:4])

    async def connect_answer(self, ctx: ConnectContext) -> LLMConnection:
        """정답 + 처음 본 단서(색·모양)로 '여기 △△도 있고, □□도 있네!' 문장을 만듭니다."""
        from app.services.drawing_phrases import connect_message, to_noun_phrase

        phrase = ctx.answer.strip()[:40] if ctx.correct else to_noun_phrase(ctx.answer)
        pool = [o for o in [*ctx.observations, *ctx.clues] if o and o != "여러 가지 색"] or list(ctx.clues)
        elements = list(dict.fromkeys(pool))[:2]
        return LLMConnection(answer_phrase=phrase, elements=elements,
                             message=connect_message(phrase, elements, correct=ctx.correct))

    async def reflect_reply(self, ctx: ReflectContext) -> LLMReflection:
        """아이 말을 그대로 되받는 반응(감정 해석 없음)."""
        from app.services.drawing_phrases import reflect_reply

        return LLMReflection(message=reflect_reply(ctx.question_type, ctx.child_text))

    @staticmethod
    def _from_hint(hint: str, last_hint: str, feats: DrawingFeatures,
                   previous_subjects: list[str] | None = None) -> list[tuple[str, str]]:
        """힌트 문장에서 사람·범주·활동·낱말을 읽어 (추측 문장, 추측 대상) 후보를 만듭니다.

        2026-12-22(E2E 2차 F-04):
            - "고래는 맞아! 고래가 지금 뭐 하고 있게?" → 대상은 그대로(고래) 두고 활동을 추측("고래가 쿨쿨 자는 걸까?").
              예전에는 사람 낱말이 없으면 '친구들'을 넣어 "친구들이 함께 노는 모습일까?"가 나왔음.
            - 낱말 하나로 추측할 때 첫 명사 대신 '이름 자리' 명사(마지막 명사)를 씀: "…뿔이 있는 곤충들이야" → 곤충.
            - 색 규칙이 하나도 안 맞은 그림(feats.generic)에는 "여러 가지 색이 보이네" 같은 단서를 앞에 붙이지 않음.
        """
        from app.services.drawing_phrases import to_noun_phrase

        nouns = [n for n in KoreanTokenizer.instance().nouns(last_hint)
                 if n not in HINT_STOP_NOUNS and n not in PEOPLE_WORDS]
        people = next((w for w in PEOPLE_WORDS if w in hint), None)
        clue = feats.clues[0]
        clue_prefix = "" if feats.generic else f"{josa(clue, ('이', '가'))} 보이네. "
        scene = feats.scenes[0]
        out: list[tuple[str, str]] = []
        dominant = max(feats.total, key=lambda c: 0 if c in ("white", "gray", "dark", "sky") else feats.total[c], default="_")
        for category, words in CATEGORY_WORDS.items():
            if any(w in hint for w in words):
                table = CATEGORY_GUESSES[category]
                # 색에 맞는 것부터, 이미 말한 것은 guess_drawing 이 건너뜀 → 같은 범주 안에서 다른 것을 추측
                for name in dict.fromkeys([table.get(dominant, table["_"]), *table.values()]):
                    out.append((f"{josa(category.split()[-1], ('이라면', '라면'))}… {name}일까?", name))
                break
        if ACTIVITY_ASK.search(hint) or people:
            confirmed = (previous_subjects or [])[-1:] if any(w in last_hint for w in CONFIRM_WORDS) else []
            thing = nouns[0] if nouns else (confirmed[0] if confirmed else None)
            if people or not thing:
                subject = people or "친구들"
                activity = SCENE_ACTIVITY.get(scene, "함께 노는")
                out.append((f"{clue_prefix}{josa(subject, ('이', '가'))} {activity} 모습일까?", f"{subject} {activity} 모습"))
            else:  # 사람이 아닌 대상(고래·강아지…)이 무엇을 하는지 묻는 힌트
                for activity in OBJECT_ACTIVITIES:
                    out.append((f"{josa(thing, ('이', '가'))} {activity} 걸까?", f"{thing} {activity} 모습"))
        phrase = to_noun_phrase(last_hint)  # 아이 말을 그대로 되받기: "가을에 밖에 놀러 갔어" → "가을에 밖에 놀러 간 그림"
        naming = bool(phrase) and phrase != last_hint.strip(" .!?~") and not phrase.endswith("그림")
        if naming and len(phrase) <= 30:  # "…곤충들이야" 처럼 이름을 알려 준 말이면 그 이름을 먼저
            out.append((f"{phrase}일까?", phrase))
        if nouns:
            head = nouns[-1]  # 이름 자리(서술어 바로 앞) 명사
            out.append((f"{head} 그림일까?", head))
        if phrase and len(phrase) <= 30 and not naming:
            out.append((f"{phrase}일까?", phrase))
        return out
