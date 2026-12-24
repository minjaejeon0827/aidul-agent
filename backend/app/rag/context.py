"""대화 맥락 분석기(진단하지 않는 신호 추출).

PROJECT 원칙:
    - 태그는 문구를 정리하는 정보이지 사용자의 상태를 확정하는 진단값이 아닙니다.
    - 요약에 담긴 '사용자가 말한 상황과 요구'만 사용하고 감정·의도를 단정하지 않습니다.

그래서 이 모듈은 사용자가 **직접 쓴 표현**이 있을 때만 신호를 켭니다.
    - topic_hints   : 6개 주제 중 관련 주제 (검색 가중치용, 검색 범위를 제한하지 않음)
    - modes         : 사용자가 원하는 반응(위로만/시작/도움/휴식/나다움 …)
    - caution_flags : 주의 맥락(상실·따돌림·가족갈등 등) → 해당 caution 태그 문구를 제외
    - crisis        : 자해·학대 등 위기 신호 → 추천 대신 도움 기관 안내(규칙은 rag/crisis.py)

디자인 패턴:
    - 인터프리터(Interpreter): 규칙(키워드 → 신호)을 작은 문법 객체(``Rule``)로 표현하고 해석합니다.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.rag.crisis import CRISIS_RULES, detect_crisis

logger = logging.getLogger(__name__)

__all__ = [
    "CAUTION_RULES",
    "CRISIS_RESOURCES",
    "CRISIS_RULES",
    "MODE_RULES",
    "SAFETY_REASON",
    "TOPIC_RULES",
    "ContextSignals",
    "Rule",
    "analyze_context",
    "detect_crisis",
]


@dataclass(frozen=True)
class Rule:
    """키워드 규칙(터미널 표현식). 패턴 중 하나라도 맞으면 신호를 켭니다."""

    signal: str
    patterns: tuple[str, ...]

    def interpret(self, text: str) -> bool:
        """규칙을 텍스트에 적용합니다."""
        return any(re.search(p, text) for p in self.patterns)


TOPIC_RULES: tuple[Rule, ...] = (
    Rule("STUDY", (r"시험", r"성적", r"공부", r"집중", r"숙제", r"과제", r"수행평가", r"학원", r"등수", r"수능", r"점수",
                   r"미루", r"중간고사", r"기말", r"모의고사", r"문제집", r"수업", r"내신", r"질문하")),
    Rule("CAREER", (r"진로", r"꿈", r"장래", r"미래", r"직업", r"적성", r"전공", r"대학", r"하고 싶은 (게|것|일)",
                    r"좋아하는 (게|것|일)", r"막막", r"뭘 해야", r"무엇을 해야", r"재능")),
    Rule("FRIEND", (r"친구", r"단톡", r"무리", r"따돌", r"왕따", r"소외", r"절교", r"반 애들", r"짝꿍", r"또래",
                    r"전학", r"끼지 못", r"눈치",
                    # 2026-12-24(E2E 3차 N-04): 고백·짝사랑 이야기가 어느 주제에도 안 잡혀 후보가 엉뚱했음
                    r"고백", r"짝사랑", r"차였", r"좋아하는 (애|사람|아이|친구|선배|후배)")),
    Rule("FAMILY", (r"엄마", r"아빠", r"부모", r"가족", r"형[이가은]?\b", r"누나", r"언니", r"오빠", r"동생", r"잔소리",
                    r"할머니", r"할아버지", r"집에서")),
    Rule("SELF", (r"외모", r"얼굴", r"몸매", r"키가", r"SNS", r"인스타", r"비교", r"자신감", r"못생", r"위축", r"자존감",
                  r"장점", r"내가 싫", r"나 자신",
                  # 2026-12-20(error.png "친구가 나보고 뚱뚱하다고 놀렸어"): 몸·체형 표현이 SELF(외모) 주제로 잡히지 않았음
                  r"뚱뚱", r"살(이)? ?(쪘|찐|쪄)", r"몸무게", r"체중", r"키(가)? 작", r"생김새")),
    Rule("EMOTION", (r"짜증", r"걱정", r"지쳐", r"지친", r"스트레스", r"쉬고 싶", r"쉬는", r"화가", r"눈물", r"울었",
                     r"답답", r"속상", r"힘들", r"우울", r"불안", r"외로", r"슬퍼", r"슬프", r"기분", r"조마조마")),
)

MODE_RULES: tuple[Rule, ...] = (
    Rule("COMFORT_ONLY", (r"조언보다", r"위로(가|를)? (받고|필요|해 ?줘)", r"그냥 (들어|공감)",
                          r"해결책 말고", r"잔소리 말고",
                          # E2E 2차 F-01(2026-12-22): 화면 예시 "조언은 듣고 싶지 않고 그냥 위로받고 싶다고 함"을 하나도 못 잡아
                          # 조언형 후보만 올라가 3번 모두 결과 없음 → 붙여 쓴 '위로받고'·'듣고 싶지 않'·'그냥 위로'까지
                          r"조언(은|이|을|도)? ?(듣고 싶지 않|싫|필요 없|원하지 않|말고)", r"위로 ?받고 ?싶", r"그냥 위로")),
    Rule("START", (r"시작", r"미루", r"엄두", r"망설", r"어디서부터", r"손이 안 ", r"첫발")),
    # 2026-12-22: '열심히 했는데'처럼 띄어 쓴 말도(골든셋 G01 "준비를 정말 열심히 했는데"를 못 잡았음)
    Rule("EFFORT_DISAPPOINT", (r"(열심히|노력|공부) ?(했|해)(는데|지만)", r"준비했는데", r"최선을 다했는데")),
    Rule("HELP", (r"혼자(서)?", r"도움", r"도와", r"같이 하", r"함께", r"물어보", r"질문하기")),
    Rule("REST", (r"쉬고 싶", r"쉬면 (불안|죄책)", r"쉬는 (게|것)", r"지쳐", r"번아웃", r"아무것도 하기 싫")),
    Rule("BE_YOURSELF", (r"남들? (기준|눈)", r"비교", r"나답", r"눈치", r"맞추느라", r"다르게", r"남의 평가", r"간섭",
                         r"마음대로", r"정하려", r"강요", r"다른 (길|생각|의견)")),
    Rule("WORRY", (r"걱정", r"불안", r"두려", r"혼날까", r"무서워", r"겁이")),
    Rule("MISSING", (r"보고 싶", r"그리워", r"그립", r"무지개다리", r"떠나보냈", r"전학을? 간",
                     r"(강아지|고양이|반려(견|묘|동물)|햄스터|할머니|할아버지).{0,20}(죽었|떠났|떠나|하늘나라|이별|헤어)")),
    # 2026-12-24(N-04): 거절당한 마음 — 위로·자기수용 문장이 먼저 오게
    Rule("REJECTED", (r"고백.{0,15}(거절|차이|차였|까였|실패|안 받|싫다)", r"(거절|차임|퇴짜)(을|를)? ?당", r"차였", r"짝사랑")),
    Rule("LONELY", (r"혼자인 것", r"외로", r"소외", r"끼지 못", r"친구가 없", r"따돌", r"나만 (빼|없|모르|혼자)", r"나 빼고")),
    Rule("HOPE", (r"막막", r"앞이 안 보", r"희망", r"잘 될까", r"불안해")),
)

CAUTION_RULES: tuple[Rule, ...] = (
    Rule("GRIEF", (r"돌아가셨", r"세상을 떠", r"하늘나라", r"장례", r"죽었", r"무지개다리", r"잃었", r"떠나보냈")),
    Rule("PRESSURE", (r"압박", r"부담", r"등수", r"성적이 떨어", r"시험(을)? 망", r"1등", r"수능", r"기대에")),
    Rule("FAMILY_CONFLICT", (r"(엄마|아빠|부모님?|가족|형|누나|언니|오빠|동생)(랑|와|과|하고)? ?(크게 )?(싸웠|다퉜|말다툼)", r"혼났", r"잔소리",
                             r"(엄마|아빠|부모님?)(이|가)? ?(나를|날)? ?(이해 못|몰라)", r"(엄마|아빠|부모님?).{0,20}(간섭|강요)",
                             # 2026-12-24(E2E 3차 N-04·N-06): 부모끼리의 싸움, 형제와 비교당함 — 예전에는 '내가 싸운' 것만 봤음
                             r"(엄마|아빠|부모님?).{0,12}(싸우|싸워|싸움|다투|다퉈|다툼|이혼|소리 ?지르|소리를 ?지르)",
                             r"(동생|형|누나|언니|오빠|사촌|엄마|아빠|부모님?|집에서).{0,15}비교(를|가)? ?(하|해|했|당|돼|되|만)")),
    Rule("UNSAFE_HOME", (r"집에 가기 (무서|싫)", r"때려", r"맞았", r"폭력", r"가출")),
    Rule("BULLYING", (r"따돌", r"왕따", r"괴롭", r"뒷담", r"단톡(방)?에서 (나를 )?(빼|나가)", r"무시당", r"놀림",
                      # 2026-12-24(E2E 3차 N-06): '나만 빼고 단톡방을 만들었어'를 못 잡아 발랄한 말투가 나왔음.
                      # '나만 빼고 다 시험을 잘 봤어'는 따돌림이 아니므로 함께 노는 말이 뒤에 있을 때만
                      r"나(만|를)? ?(빼고|빼놓고|제외하고|모르게).{0,20}(단톡|톡방|놀|만나|만났|모이|모였|모임|여행|약속|얘기|이야기|밥|가기로|갔|만들|파자마)",
                      r"(단톡|톡방).{0,12}(나만|나를|날) ?(빼|없|안|초대)", r"은따", r"투명 ?인간", r"안 ?(껴|끼워|끼어) ?(주|줘|준)", r"(껴|끼워) ?주지 않",
                      # 2026-12-20: '놀렸어'·'놀려서'가 빠져 피해 학생에게 탓·인내를 요구하는 문장이 후보에 남았음
                      # (놀다의 '놀았어·놀이터·놀려고'는 잡지 않음 — tests/test_quote_flow.py 근접 오탐 시험)
                      r"놀렸", r"놀려(?!고)", r"놀리(?!러)", r"비웃", r"조롱", r"별명으로 (부르|불러|불렀)")),
    Rule("SELF_BLAME", (r"내 탓", r"나 때문", r"내가 문제", r"한심", r"나는 왜 이", r"내가 못나")),
    Rule("EXHAUSTION", (r"너무 지쳐", r"번아웃", r"아무것도 하기 싫", r"힘이 없", r"기운이 없", r"지쳤")),
    Rule("TOXIC_POSITIVITY", (r"슬퍼", r"슬프", r"울었", r"실망", r"속상", r"서운")),
)

CRISIS_RESOURCES: list[dict[str, str]] = [
    {"name": "자살예방상담전화", "contact": "109 (24시간)", "note": "문자·카카오톡 상담 '마들랜'도 이용할 수 있어요."},
    {"name": "청소년상담전화", "contact": "1388", "note": "청소년상담복지센터로 연결돼요."},
    {"name": "학교폭력·아동학대 신고", "contact": "117 / 112", "note": "117은 학교폭력, 112는 아동학대 신고도 받아요. 문자 #0117."},
    {"name": "긴급 상황", "contact": "112 / 119", "note": "지금 위험하다면 바로 연락해 주세요."},
]

# 위기 안내 결과의 이유 글. 추천 기록(recommendations)에는 위기 표시 칸이 없어, 다시 열 때 이 글로 안내 화면을 되살립니다.
SAFETY_REASON = "지금은 글귀보다 믿을 수 있는 사람과 이야기하는 게 더 중요해요."


@dataclass
class ContextSignals:
    """맥락 분석 결과."""

    topic_hints: list[str] = field(default_factory=list)
    modes: list[str] = field(default_factory=list)
    caution_flags: list[str] = field(default_factory=list)
    crisis: list[str] = field(default_factory=list)
    out_of_scope: bool = False

    @property
    def preferred_messages(self) -> list[str]:
        """원하는 반응 모드를 메시지 태그 선호도로 바꿉니다."""
        mapping = {
            "COMFORT_ONLY": ["COMFORT", "SELF_ACCEPT", "REST"],
            "START": ["SMALL_START"],
            "EFFORT_DISAPPOINT": ["EFFORT", "COMFORT", "HOPE"],
            "HELP": ["HELP", "RELATION"],
            "REST": ["REST", "SELF_ACCEPT"],
            "BE_YOURSELF": ["BE_YOURSELF", "SELF_ACCEPT"],
            "LONELY": ["RELATION", "COMFORT", "HOPE"],
            "WORRY": ["COMFORT", "HOPE"],
            "MISSING": ["RELATION", "COMFORT"],
            "REJECTED": ["COMFORT", "SELF_ACCEPT", "HOPE"],
            "HOPE": ["HOPE"],
        }
        out: list[str] = []
        # 원하는 반응을 따로 말하지 않아도, 상실·집안 갈등이면 마음을 알아주는 문장이 먼저 오게(E2E 3차 N-04)
        by_caution = {"GRIEF": ["COMFORT", "RELATION"], "FAMILY_CONFLICT": ["COMFORT"]}
        groups = [mapping.get(m, []) for m in self.modes] + [by_caution.get(c, []) for c in self.caution_flags]
        for tag in (t for group in groups for t in group):
            if tag not in out:
                out.append(tag)
        return out

    @property
    def discouraged_messages(self) -> list[str]:
        """위로만 원하는 경우 행동 촉구형 메시지를 덜 고르도록 합니다."""
        if "COMFORT_ONLY" in self.modes or "EXHAUSTION" in self.caution_flags:
            return ["SMALL_START", "GROWTH", "EFFORT"] if "EFFORT_DISAPPOINT" not in self.modes else ["SMALL_START", "GROWTH"]
        return []

    @property
    def excluded_cautions(self) -> set[str]:
        """제외할 caution 태그 집합. 위로 요청이면 긍정 강요형 문구도 제외합니다."""
        flags = set(self.caution_flags)
        if "COMFORT_ONLY" in self.modes:
            flags.add("TOXIC_POSITIVITY")
        if "GRIEF" in flags or self.crisis:
            flags.update({"TOXIC_POSITIVITY", "GRIEF"})
        return flags


NO_REASON_PATTERN = r"이유 없이|이유를 모르|왠지|괜히|딱히 이유|이유가 없"

OUT_OF_SCOPE_PATTERNS = (r"날씨", r"맛집", r"게임 (아이템|확률|공략)", r"주식", r"코인", r"번역해", r"코드(를)? 짜",
                         r"숙제(를)? (대신|풀어)", r"레시피")


def analyze_context(text: str, topic_tags: list[str] | None = None) -> ContextSignals:
    """요약 텍스트에서 신호를 추출합니다.

    Args:
        text: (PII 마스킹된) 고민 요약.
        topic_tags: 호출자가 미리 준 주제 태그(선택).

    Returns:
        ContextSignals.
    """
    signals = ContextSignals()
    try:
        signals.topic_hints = [r.signal for r in TOPIC_RULES if r.interpret(text)]
        for tag in topic_tags or []:
            if tag not in signals.topic_hints:
                signals.topic_hints.append(tag)
        signals.modes = [r.signal for r in MODE_RULES if r.interpret(text)]
        signals.caution_flags = [r.signal for r in CAUTION_RULES if r.interpret(text)]
        if not re.search(NO_REASON_PATTERN, text):
            signals.caution_flags.append("CLEAR_CAUSE")  # 원인이 분명한 고민 → '이유 없음' 공감 문구 제외
        signals.crisis = detect_crisis(text)
        is_concern = bool(signals.topic_hints or signals.modes or set(signals.caution_flags) - {"CLEAR_CAUSE"})
        asks_other = any(re.search(p, text) for p in OUT_OF_SCOPE_PATTERNS)
        signals.out_of_scope = (not is_concern) or (asks_other and not signals.modes and not signals.caution_flags)
        return signals
    except Exception:
        logger.exception("맥락 분석 실패 — 빈 신호 반환")
        return ContextSignals(out_of_scope=False)
