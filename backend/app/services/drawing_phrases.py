"""그림 놀이 대화 문장(템플릿)과 한국어 다듬기.

대표님 대화 예시를 그대로 뼈대로 씁니다.
    첫 추측   : "와, 뭘 그린 걸까? 내가 한번 맞춰볼게. ~인가?"
    틀렸을 때 : "아니라구? 음~ 그럼 힌트를 좀 줄래?"            (drawing_state.ASK_HINT)
    정답 연결 : "아~ ○○를 그린 거였구나! 네 말을 듣고 보니 여기 △△도 있고, □□도 있네!"
    마무리    : 마음에 드는 부분 / 그릴 때 기분 질문 → "다음에 또 그려줘. 내가 맞춰볼게!"

LLM 이 없거나(오프라인) LLM 문장이 검증 노드를 통과하지 못하면 이 템플릿으로 말합니다.
조사(을/를, 이/가)는 받침을 보고 붙이고, 아이가 문장으로 말한 정답("고래가 자고 있어요")은
Kiwi 로 '그림 이름'("고래가 자고 있는 그림")으로 바꿉니다.
"""

from __future__ import annotations

import logging
import re

from app.llm.offline_provider import josa
from app.rag.tokenizer import KoreanTokenizer

logger = logging.getLogger(__name__)

FIRST_OPENER = "와, 뭘 그린 걸까? 내가 한번 맞춰볼게."
RETRY_OPENER = "음~ 다시 잘 볼게!"
HINT_ACK = "아~ 그렇구나!"
CLOSING = "다음에 또 그려줘. 내가 맞춰볼게!"
QUESTIONS = {
    "favorite": "그런데 이 그림에서 네가 제일 마음에 드는 부분은 어디야?",
    "feeling": "그런데 이 그림을 그릴 때 기분이 어땠어?",
}
SKIP_REPLY = "괜찮아! 오늘 그림 놀이 정말 재밌었어."
END_REPLY = "오늘 같이 놀아 줘서 고마워!"
# E2E 2차 F-13(2026-12-22): 1388만 있고 112(아동학대 신고)가 없었고, '보호자 분은…'이라 아이가 직접 걸 수 있는지 몰랐음.
# 아동학대 신고는 112 로 받습니다(국번 없이·24시간). 문장 추천의 위기 안내(rag/context.py CRISIS_RESOURCES)와 번호를 맞춤.
SAFETY_REPLY = ("말해 줘서 고마워. 그 이야기는 꼭 믿을 수 있는 어른에게 말해 줘. "
                "지금 무섭거나 위험하면 너도 112에 바로 전화할 수 있어. 1388에 전화해도 이야기를 들어 줘.")
BLOCKED_REPLY = "그 말은 쓸 수 없어. 그림 이야기로 다시 알려 줄래?"
SCENE_TAILS = ("그림", "모습", "장면", "풍경", "이야기")
STOP_NOUNS = {"제일", "부분", "거", "것", "그림", "나", "내", "저", "여기", "거기", "때", "기분", "마음", "정말", "진짜"}
FEELINGS = (  # (아이 말에 든 줄기, 되받아 줄 말) — 감정에 이름을 새로 붙이지 않고 아이 말을 그대로 되받음
    ("신나", "신났구나"), ("신났", "신났구나"), ("재밌", "재미있었구나"), ("재미있", "재미있었구나"),
    ("즐거", "즐거웠구나"), ("즐겁", "즐거웠구나"), ("행복", "행복했구나"), ("기뻤", "기뻤구나"), ("기쁘", "기뻤구나"),
    ("좋았", "기분이 좋았구나"), ("좋아", "기분이 좋았구나"), ("슬펐", "슬펐구나"), ("슬프", "슬펐구나"),
    ("속상", "속상했구나"), ("화났", "화가 났구나"), ("화나", "화가 났구나"), ("무서", "무서웠구나"),
    ("졸려", "졸렸구나"), ("졸렸", "졸렸구나"), ("힘들", "힘들었구나"), ("떨렸", "떨렸구나"), ("설레", "설렜구나"),
    ("몰라", "잘 모르겠구나"), ("모르", "잘 모르겠구나"),
)


def to_noun_phrase(answer: str) -> str:
    """아이가 말한 정답을 '그림 이름'으로 다듬습니다.

    - "버스", "딸기와 포도", "열매먹는 모습"(이미 이름) → 그대로
    - "고래가 자고 있어요" → "고래가 자고 있는 그림"
    - "…사슴벌레를 그렸어요" → "…사슴벌레"(그렸어요 = 그림 대상)
    - "꽃이야", "버스예요" → "꽃", "버스"(…이야 = 이름)
    """
    text = re.sub(r"\s+", " ", (answer or "").strip()).strip(" .!?~")
    if not text:
        return ""
    try:
        tokenizer = KoreanTokenizer.instance()
        tokens = tokenizer._kiwi.tokenize(text)  # 위치(start·len)가 필요해 내부 Kiwi 사용
        if not tokens or tokens[-1].tag != "EF":
            return text[:40]
        stem_index = max((i for i, t in enumerate(tokens) if t.tag in ("VV", "VA", "VX", "XSV", "XSA")), default=-1)
        copula = max((i for i, t in enumerate(tokens) if t.tag == "VCP"), default=-1)
        if copula > max(stem_index, 0) and tokens[copula - 1].form not in ("거", "것"):
            # "꽃이야"·"어린이집 마당이야"·"버스예요" → 이름만("꽃"·"어린이집 마당"·"버스")
            return text[: tokens[copula].start].strip()[:40] or text[:40]
        if stem_index < 0:
            return text[:40]
        stem = tokens[stem_index]
        if stem.form == "그리" and stem.tag == "VV":
            obj = max((i for i, t in enumerate(tokens[:stem_index]) if t.tag == "JKO"), default=-1)
            return text[: tokens[obj].start].strip(" ,")[:40] if obj > 0 else text[: stem.start].strip()[:40]
        past = any(t.tag == "EP" and t.form in ("었", "았", "였") for t in tokens[stem_index:])
        ending = "은" if stem.tag in ("VA", "XSA") else ("\u11ab" if past else "는")  # ᆫ = 과거 관형형(간·그린)
        joined = tokenizer._kiwi.join([(stem.form, stem.tag), (ending, "ETM")])
        return f"{text[: stem.start]}{joined} 그림"[:40]
    except Exception:
        logger.warning("정답 다듬기 실패 — 원문 그대로 씀", exc_info=True)
        return text[:40]


def connect_message(phrase: str, elements: list[str], *, correct: bool) -> str:
    """정답과 그림 단서를 잇는 문장(대표님 예시 형식)."""
    name = phrase or "멋진 그림"
    if correct:
        head = f"야호, 맞혔다! {josa(name, ('이었구나!', '였구나!'))}"
    elif name.endswith(SCENE_TAILS):
        head = f"아~ {josa(name, ('이었구나!', '였구나!'))}"
    else:
        head = f"아~ {josa(name, ('을', '를'))} 그린 거였구나!"
    parts = [e.strip() for e in elements if e and e.strip()][:2]
    if len(parts) >= 2:
        tail = f"네 말을 듣고 보니 여기 {parts[0]}도 있고, {parts[1]}도 있네!"
    elif parts:
        tail = f"네 말을 듣고 보니 여기 {parts[0]}도 있네!"
    else:
        tail = "네 말을 듣고 보니 그림 속 이야기가 더 잘 보여!"
    return f"{head} {tail}"


def _favorite_part(child_text: str) -> str | None:
    """'고래 꼬리가 제일 좋아' → '고래 꼬리'(첫 조사 앞 명사 묶음). 못 찾으면 첫 명사."""
    text = (child_text or "").strip()
    tokens = KoreanTokenizer.instance()._kiwi.tokenize(text)
    for i, tok in enumerate(tokens):
        if tok.tag in ("JKS", "JX", "JKO", "JKB") and i > 0:
            head = tokens[:i]
            if all(t.tag in ("NNG", "NNP", "NR", "SN", "XSN") for t in head):
                part = text[: tok.start].strip()
                if part and part not in STOP_NOUNS:
                    return part[:12]
            break
    nouns = [n for n in KoreanTokenizer.instance().nouns(text) if n not in STOP_NOUNS]
    return nouns[0][:12] if nouns else None


def favorite_reply(child_text: str) -> str:
    """'마음에 드는 부분' 대답 되받기(아이 낱말을 그대로)."""
    if any(w in (child_text or "") for w in ("몰라", "모르")):
        return "그럴 수 있어! 알려 줘서 고마워."
    part = _favorite_part(child_text)
    if part:
        return f"{josa(part, ('이', '가'))} 제일 마음에 드는구나! 나도 {josa(part, ('이', '가'))} 참 좋아."
    return "그 부분이 제일 마음에 드는구나! 알려 줘서 고마워."


def feeling_reply(child_text: str) -> str:
    """'그릴 때 기분' 대답 되받기(감정 단정·해석 없이, 아이가 먼저 말한 낱말을 그대로)."""
    text = child_text or ""
    hits = [(text.find(stem), echo) for stem, echo in FEELINGS if stem in text]
    if hits:
        return f"그릴 때 {min(hits)[1]}! 이야기해 줘서 고마워."
    return "그랬구나! 이야기해 줘서 고마워."


def reflect_reply(question_type: str, child_text: str) -> str:
    """마무리 질문 대답에 대한 반응(오프라인·대체용)."""
    return favorite_reply(child_text) if question_type == "favorite" else feeling_reply(child_text)


def with_closing(text: str) -> str:
    """마무리 말을 붙입니다(김재희 님 의견: '다음에 또 그려줘. 내가 맞춰볼게…')."""
    body = (text or "").strip()
    return f"{body} {CLOSING}".strip()
