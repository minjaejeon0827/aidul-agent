"""문구 데이터셋(JSON/CSV) 생성 스크립트.

선별 원칙 (docs/LABEL_GUIDELINE.md 와 동일):
    1) 저작권: 국내 보호기간이 끝난 저작물(저작자 사망 1962년 이전), 고전 원문, 전래 속담만 서비스 후보로 둡니다.
       → usage_status = "pd_expired_candidate". 최종 이용 판단은 회사 담당자가 합니다.
    2) 번역: 외국어·한문 원문은 ``original_text`` 에 원문을 그대로 두고, 화면 문장은 "자체 번역"으로 표시합니다.
       출간된 한국어 번역문(저작권 있음)은 쓰지 않습니다.
    3) 원문 수정 금지: 쉬운 말로 고쳐 쓰지 않습니다. 어려운 문장은 다른 후보로 교체합니다.
    4) 라벨 초안: AI 보조로 작성 → review_status="ai_draft", 사람 검수 후 human_reviewed 로 바꿉니다.
    5) PROJECT 문서의 조사 예시 6건은 이용허락 미확보 → servable=False 로 분리 보관(시연·추천 제외).

실행:
    python scripts/build_quote_dataset.py
"""

from __future__ import annotations

import csv
import json
import logging
import sys
from collections import Counter
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("build_quote_dataset")

OUT_DIR = Path(__file__).resolve().parents[1] / "data" / "quotes"
COLLECTED_AT = "2026-12-01"
SELF_TR = "자체 번역(아이들 에이전트 팀, 사람 검수 필요)"

GUT = "https://www.gutenberg.org/ebooks/"
CTEXT = "https://ctext.org/"

PD_KO = "저작자 사망 {y}년 → 국내 저작재산권 보호기간 만료 추정(사망 1962년 이전). 담당자 최종 확인 필요"
PD_FOREIGN = "저작자 사망 {y}년 → 국내 보호기간 만료 추정. 원문 기반 자체 번역(출간 번역문 미사용)"
PD_CLASSIC = "고전 원문(퍼블릭 도메인). 화면 문장은 자체 번역"
PD_PROVERB = "전래 속담(저작자 없음)"

# (text, original_text, lang, author, death_year, work, source_type, detail, url, translator,
#  topics, messages, cautions, meaning, situations, caution_note, difficulty, rights)
RAW: list[dict] = [
    # ── 한국 근대 시·산문 ──────────────────────────────────────────
    dict(text="그리고 나한테 주어진 길을\n걸어가야겠다.", author="윤동주", y=1945, work="서시", st="시",
         detail="유고시집 『하늘과 바람과 별과 시』(정음사, 1948) 수록 — 일부 발췌",
         topics=["CAREER", "SELF"], msgs=["BE_YOURSELF", "SMALL_START"], cautions=[],
         meaning="남과 견주지 않고 내 앞에 놓인 길을 묵묵히 걸어가겠다는 다짐.",
         sit=["진로가 막막하지만 내 속도로 가고 싶을 때", "남의 길과 자꾸 비교될 때"],
         note="'주어진 길'이 정해진 운명처럼 들리지 않게, 스스로 걸어가는 길이라는 맥락에서 사용.", diff="easy"),
    dict(text="나의 길은 언제나 새로운 길\n오늘도…… 내일도……", author="윤동주", y=1945, work="새로운 길", st="시",
         detail="유고시집 『하늘과 바람과 별과 시』 계열 판본 수록 — 일부 발췌",
         topics=["CAREER", "EMOTION"], msgs=["HOPE", "GROWTH"], cautions=[],
         meaning="매일 걷는 같은 길도 날마다 새롭게 시작할 수 있다는 마음.",
         sit=["새 학기·새 출발을 앞두고 있을 때", "똑같은 하루가 지루하게 느껴질 때"], note=None, diff="easy"),
    dict(text="내가 사는 것은, 다만,\n잃은 것을 찾는 까닭입니다.", author="윤동주", y=1945, work="길", st="시",
         detail="유고시집 『하늘과 바람과 별과 시』 계열 판본 수록 — 일부 발췌",
         topics=["CAREER", "SELF"], msgs=["SELF_ACCEPT", "GROWTH"], cautions=[],
         meaning="아직 찾지 못한 것을 찾아가는 과정 자체가 삶이라는 생각.",
         sit=["내가 무엇을 좋아하는지 아직 모를 때", "길을 잃은 것 같아 불안할 때"], note=None, diff="medium"),
    dict(text="가진 바 씨앗을\n뿌리면서 가거라.", author="윤동주", y=1945, work="눈 감고 간다", st="시",
         detail="윤동주 시 「눈 감고 간다」 — 일부 발췌",
         topics=["CAREER", "STUDY"], msgs=["SMALL_START", "HOPE"], cautions=["EXHAUSTION"],
         meaning="지금 가진 작은 재능과 노력을 아끼지 말고 하나씩 심어 나가라는 격려.",
         sit=["내가 가진 것이 하찮아 보일 때", "작게라도 시작해 보고 싶을 때"],
         note="몹시 지친 상태에서는 '계속 가라'는 재촉으로 들릴 수 있음.", diff="medium"),
    dict(text="바람이 부는데\n내 괴로움에는 이유가 없다.", author="윤동주", y=1945, work="바람이 불어", st="시",
         detail="유고시집 『하늘과 바람과 별과 시』 계열 판본 수록 — 일부 발췌",
         topics=["EMOTION"], msgs=["COMFORT", "SELF_ACCEPT"], cautions=["CLEAR_CAUSE"],
         meaning="이유를 설명할 수 없는 답답함도 있을 수 있다는 공감.",
         sit=["딱히 이유 없이 답답하고 짜증이 날 때", "왜 힘든지 설명하라는 말이 부담스러울 때"],
         note="사용자가 '이유 없이' 힘들다고 말한 경우에만. 감정을 단정해 붙이지 않음.", diff="easy"),
    dict(text="돌아가다 생각하니 그 사나이가 그리워집니다.", author="윤동주", y=1945, work="자화상", st="시",
         detail="유고시집 『하늘과 바람과 별과 시』(1948) 수록 — 일부 발췌",
         topics=["SELF", "EMOTION"], msgs=["SELF_ACCEPT"], cautions=[],
         meaning="내가 미웠다가도 결국 다시 나를 아끼게 되는 마음.",
         sit=["스스로가 밉다가도 다시 나를 받아들이고 싶을 때"],
         note="앞 구절(우물 속 사나이가 미워졌다 가엾어짐) 맥락이 있어야 잘 읽힘 — 리포트에 시 제목을 함께 표시.",
         diff="medium"),
    dict(text="가자 가자 가자\n숲으로 가자\n달 조각을 주우러\n숲으로 가자.", author="윤동주", y=1945, work="반딧불", st="시",
         detail="윤동주 동시 「반딧불」 — 일부 발췌",
         topics=["EMOTION"], msgs=["REST"], cautions=[],
         meaning="잠시 일을 내려놓고 바깥 바람을 쐬러 가자는 가벼운 마음.",
         sit=["잠깐 쉬면서 기분을 바꾸고 싶을 때", "쉬는 것도 괜찮다는 말이 필요할 때"], note=None, diff="easy"),
    dict(text="엄마야 누나야 강변 살자,\n뜰에는 반짝이는 금모래 빛,\n뒷문 밖에는 갈잎의 노래\n엄마야 누나야 강변 살자.",
         author="김소월", y=1934, work="엄마야 누나야", st="시", detail="시집 『진달래꽃』(매문사, 1925) 수록",
         topics=["FAMILY", "EMOTION"], msgs=["REST", "RELATION"], cautions=["GRIEF", "UNSAFE_HOME"],
         meaning="가족과 함께 평화로운 곳에서 살고 싶은 소박한 바람.",
         sit=["가족과 편안하게 지내고 싶은 마음이 들 때", "조용한 곳에서 쉬고 싶을 때"],
         note="가족을 잃었거나 집이 안전하지 않은 상황에서는 아픔을 건드릴 수 있어 제외.", diff="easy"),
    dict(text="날개야 다시 돋아라.\n날자. 날자. 날자. 한 번만 더 날자꾸나.\n한 번만 더 날아 보자꾸나.", author="이상", y=1937,
         work="날개", st="소설", detail="『조광』(1936) 발표 — 결말부 발췌",
         topics=["STUDY", "CAREER", "EMOTION"], msgs=["GROWTH", "HOPE"], cautions=["EXHAUSTION"],
         meaning="실패 뒤에도 한 번만 더 해 보자고 스스로를 일으키는 마음.",
         sit=["실패한 뒤 다시 도전해 보고 싶을 때"],
         note="원작 전체는 어두운 분위기 — 문장만 쓰고, 지친 학생에게는 재촉으로 들리지 않게 주의.", diff="medium"),
    dict(text="얼굴 하나야\n손바닥 둘로\n폭 가리지만,\n\n보고 싶은 마음\n호수만 하니\n눈 감을밖에.", author="정지용",
         y=1950, work="호수 1", st="시", detail="『정지용 시집』(시문학사, 1935) 계열 판본 수록",
         topics=["FAMILY", "FRIEND"], msgs=["RELATION", "COMFORT"], cautions=[],
         meaning="손으로는 가릴 수 없을 만큼 큰 그리움.",
         sit=["전학 간 친구나 멀리 있는 가족이 보고 싶을 때"], note=None, diff="easy"),
    dict(text="오직 한없이 가지고 싶은 것은 높은 문화의 힘이다. 문화의 힘은 우리 자신을 행복되게 하고, 나아가서 남에게 행복을 주겠기 때문이다.",
         author="김구", y=1949, work="나의 소원", st="에세이", detail="『백범일지』(국사원, 1947) 부록 「나의 소원」 — 일부",
         topics=["CAREER"], msgs=["HOPE", "BE_YOURSELF"], cautions=[],
         meaning="내가 좋아하는 일(문화·예술)이 나와 다른 사람을 함께 행복하게 할 수 있다는 생각.",
         sit=["좋아하는 예술·문화 분야를 진로로 고민할 때"],
         note="원문은 나라에 대한 소원 — 개인 진로에 쓸 때는 '문화의 힘'에 초점을 둠.", diff="medium"),
    dict(text="우리는 만날 때에 떠날 것을 염려하는 것과 같이 떠날 때에 다시 만날 것을 믿습니다.", author="한용운", y=1944,
         work="님의 침묵", st="시", detail="시집 『님의 침묵』(회동서관, 1926) 수록 — 일부 발췌",
         topics=["FRIEND", "FAMILY"], msgs=["RELATION", "HOPE"], cautions=["GRIEF"],
         meaning="헤어짐 속에서도 다시 만날 날을 믿는 마음.",
         sit=["친한 친구와 반이 갈리거나 전학으로 헤어질 때"],
         note="사별·상실 상황에서는 '다시 만난다'가 섣부른 위로가 될 수 있어 제외.", diff="medium"),
    dict(text="하루라도 책을 읽지 않으면 입 안에 가시가 돋는다.", original="一日不讀書 口中生荊棘", lang="lzh",
         author="안중근", y=1910, work="안중근 유묵", st="글씨(유묵)", detail="뤼순 옥중 유묵(1910) — 자체 번역",
         translator=SELF_TR, topics=["STUDY"], msgs=["GROWTH"], cautions=["PRESSURE", "SELF_BLAME", "EXHAUSTION"],
         meaning="책 읽기를 날마다 이어 가는 습관의 중요함.",
         sit=["스스로 독서 습관을 만들고 싶다고 말할 때"],
         note="공부 부담·자책·지침이 있는 학생에게는 훈계로 들림 — 스스로 원할 때만.", diff="easy"),
    # ── 논어 (원문 + 자체 번역) ────────────────────────────────────
    dict(text="배우고 때때로 익히면 또한 기쁘지 아니한가.", original="學而時習之 不亦說乎", lang="lzh", author="공자(제자 편찬)",
         y=None, work="논어 · 학이", st="경전", detail="『논어』 학이(學而) 제1장", url=CTEXT + "analects/xue-er",
         translator=SELF_TR, topics=["STUDY"], msgs=["GROWTH"], cautions=["PRESSURE"],
         meaning="점수보다 배우고 익히는 과정 자체에서 오는 기쁨.",
         sit=["공부가 점수만을 위한 것처럼 느껴질 때"],
         note="시험 압박이 큰 직후에는 '기쁘다'는 말이 공허하게 들릴 수 있음.", diff="easy"),
    dict(text="남이 알아주지 않아도 성내지 않으면 또한 군자가 아니겠는가.", original="人不知而不慍 不亦君子乎", lang="lzh",
         author="공자(제자 편찬)", y=None, work="논어 · 학이", st="경전", detail="『논어』 학이(學而) 제1장",
         url=CTEXT + "analects/xue-er", translator=SELF_TR, topics=["SELF", "FRIEND"],
         msgs=["SELF_ACCEPT", "BE_YOURSELF"], cautions=["TOXIC_POSITIVITY"],
         meaning="남의 인정보다 스스로의 기준을 지키는 사람의 단단함.",
         sit=["노력을 아무도 알아주지 않아 서운할 때"],
         note="서운한 감정을 참으라는 말로 들리지 않게 — 위로를 원하는 경우 제외.", diff="medium"),
    dict(text="아는 것을 안다 하고, 모르는 것을 모른다 하는 것, 이것이 아는 것이다.", original="知之爲知之 不知爲不知 是知也",
         lang="lzh", author="공자(제자 편찬)", y=None, work="논어 · 위정", st="경전", detail="『논어』 위정(爲政) 제17장",
         url=CTEXT + "analects/wei-zheng", translator=SELF_TR, topics=["STUDY"], msgs=["HELP", "SELF_ACCEPT"],
         cautions=[], meaning="모른다고 말하는 것이 오히려 진짜 배움의 시작이라는 생각.",
         sit=["모르는 것을 질문하기가 창피할 때", "수업을 따라가지 못해 도움을 청하고 싶을 때"], note=None, diff="easy"),
    dict(text="덕은 외롭지 않으니, 반드시 이웃이 있다.", original="德不孤 必有隣", lang="lzh", author="공자(제자 편찬)", y=None,
         work="논어 · 이인", st="경전", detail="『논어』 이인(里仁) 제25장", url=CTEXT + "analects/li-ren",
         translator=SELF_TR, topics=["FRIEND", "SELF"], msgs=["RELATION", "HOPE", "COMFORT"], cautions=[],
         meaning="바르게 행동하는 사람 곁에는 결국 마음이 통하는 사람이 생긴다는 믿음.",
         sit=["옳은 일을 했는데 혼자가 된 것 같을 때", "새 친구를 사귈 수 있을지 걱정될 때"], note=None, diff="medium"),
    dict(text="아는 사람은 좋아하는 사람만 못하고, 좋아하는 사람은 즐기는 사람만 못하다.",
         original="知之者不如好之者 好之者不如樂之者", lang="lzh", author="공자(제자 편찬)", y=None, work="논어 · 옹야",
         st="경전", detail="『논어』 옹야(雍也) 제18장", url=CTEXT + "analects/yong-ye", translator=SELF_TR,
         topics=["STUDY", "CAREER"], msgs=["BE_YOURSELF", "GROWTH"], cautions=["PRESSURE"],
         meaning="좋아하고 즐길 수 있는 것을 찾는 일이 오래 가는 힘이 된다는 생각.",
         sit=["좋아하는 것을 진로로 이어 가고 싶을 때"],
         note="공부를 즐기지 못하는 것이 문제라는 비교로 들리지 않게 — 압박 상황 제외.", diff="easy"),
    dict(text="세 사람이 함께 길을 가면 그 가운데 반드시 나의 스승이 있다.", original="三人行 必有我師焉", lang="lzh",
         author="공자(제자 편찬)", y=None, work="논어 · 술이", st="경전", detail="『논어』 술이(述而) 제21장",
         url=CTEXT + "analects/shu-er", translator=SELF_TR, topics=["FRIEND", "STUDY"],
         msgs=["RELATION", "GROWTH", "HELP"], cautions=[],
         meaning="곁에 있는 친구에게서도 배울 점을 찾을 수 있다는 열린 마음.",
         sit=["친구에게 도움받는 것이 자존심 상할 때", "함께 공부하며 배우고 싶을 때"], note=None, diff="easy"),
    dict(text="날이 추워진 뒤에야 소나무와 잣나무가 늦게 시든다는 것을 안다.", original="歲寒然後知松柏之後彫也", lang="lzh",
         author="공자(제자 편찬)", y=None, work="논어 · 자한", st="경전", detail="『논어』 자한(子罕) 제27장",
         url=CTEXT + "analects/zi-han", translator=SELF_TR, topics=["EMOTION", "FRIEND"], msgs=["HOPE", "RELATION"],
         cautions=["TOXIC_POSITIVITY"],
         meaning="힘든 시기에야 비로소 곁에 남는 사람과 내 안의 단단함을 알게 된다는 말.",
         sit=["힘든 일을 겪으며 곁에 남은 친구가 고마울 때"],
         note="고난을 미화하는 말로 들릴 수 있어 위로를 원할 때는 제외.", diff="medium"),
    dict(text="뒤에 태어난 사람이 두려울 만하다. 앞으로 올 사람들이 지금 사람만 못하리라고 어찌 알겠는가.",
         original="後生可畏 焉知來者之不如今也", lang="lzh", author="공자(제자 편찬)", y=None, work="논어 · 자한", st="경전",
         detail="『논어』 자한(子罕) 제22장", url=CTEXT + "analects/zi-han", translator=SELF_TR, topics=["CAREER"],
         msgs=["HOPE", "GROWTH"], cautions=[],
         meaning="젊은 사람에게는 아직 아무도 모르는 큰 가능성이 있다는 믿음.",
         sit=["미래가 막막하고 내 가능성을 의심할 때"], note=None, diff="medium"),
    dict(text="지나친 것은 미치지 못한 것과 같다.", original="過猶不及", lang="lzh", author="공자(제자 편찬)", y=None,
         work="논어 · 선진", st="경전", detail="『논어』 선진(先進) 제15장", url=CTEXT + "analects/xian-jin",
         translator=SELF_TR, topics=["STUDY", "EMOTION"], msgs=["REST"], cautions=["TOXIC_POSITIVITY"],
         meaning="무리해서 넘치는 것도 모자란 것만큼 좋지 않다는 균형의 지혜.",
         sit=["쉬지 않고 무리하고 있을 때", "쉬는 것에 죄책감이 들 때"],
         # E2E 2차 F-01(2026-12-22): '조언보다 위로'에 감정 주제를 더하면 이 문장이 나와 훈계처럼 읽혔음
         note="위로만 원하거나 속상·실망한 이야기에는 훈계처럼 읽힐 수 있어 고르지 않음", diff="easy"),
    dict(text="내가 원하지 않는 일은 남에게 하지 말라.", original="己所不欲 勿施於人", lang="lzh", author="공자(제자 편찬)",
         y=None, work="논어 · 안연", st="경전", detail="『논어』 안연(顏淵) 제2장 · 위령공(衛靈公) 제23장",
         url=CTEXT + "analects/yan-yuan", translator=SELF_TR, topics=["FRIEND"], msgs=["RELATION"],
         cautions=["BULLYING"],
         meaning="상대 입장에서 한 번 더 생각해 보는 배려.",
         sit=["친구와 다툰 뒤 스스로 관계를 돌아보고 싶을 때"],
         note="괴롭힘·따돌림 피해 학생에게는 탓하는 말로 들리므로 제외.", diff="easy"),
    dict(text="빨리 하려고 서두르면 오히려 이르지 못한다.", original="欲速則不達", lang="lzh", author="공자(제자 편찬)",
         y=None, work="논어 · 자로", st="경전", detail="『논어』 자로(子路) 제17장", url=CTEXT + "analects/zi-lu",
         translator=SELF_TR, topics=["STUDY", "CAREER"], msgs=["REST", "SELF_ACCEPT"], cautions=[],
         meaning="조급함을 내려놓아야 오히려 멀리 갈 수 있다는 지혜.",
         sit=["결과를 빨리 내고 싶어 마음이 급할 때"], note=None, diff="easy"),
    dict(text="군자는 어울리되 똑같아지지는 않는다.", original="君子和而不同", lang="lzh", author="공자(제자 편찬)", y=None,
         work="논어 · 자로", st="경전", detail="『논어』 자로(子路) 제23장", url=CTEXT + "analects/zi-lu",
         translator=SELF_TR, topics=["FRIEND", "SELF"], msgs=["BE_YOURSELF", "RELATION"], cautions=[],
         meaning="친구들과 잘 어울리면서도 나다움을 지킬 수 있다는 생각.",
         sit=["단톡방·무리에서 눈치 보며 다 맞춰야 할 것 같을 때"], note=None, diff="medium"),
    dict(text="부모는 오직 자식이 아플까 그것을 걱정한다.", original="父母唯其疾之憂", lang="lzh", author="공자(제자 편찬)",
         y=None, work="논어 · 위정", st="경전", detail="『논어』 위정(爲政) 제6장 (해석에 이설 있음)",
         url=CTEXT + "analects/wei-zheng", translator=SELF_TR, topics=["FAMILY"], msgs=["RELATION"],
         cautions=["FAMILY_CONFLICT", "UNSAFE_HOME"],
         meaning="잔소리 뒤에 숨은 부모님의 걱정하는 마음.",
         sit=["부모님의 걱정과 잔소리 속 마음을 스스로 헤아려 보고 싶을 때"],
         note="다툰 직후나 집이 안전하지 않은 경우 부모 편들기·훈계로 들림 — 제외.", diff="easy"),
    dict(text="부모님의 나이는 알지 않으면 안 된다. 한편으로는 기쁘고, 한편으로는 걱정되기 때문이다.",
         original="父母之年 不可不知也 一則以喜 一則以懼", lang="lzh", author="공자(제자 편찬)", y=None, work="논어 · 이인",
         st="경전", detail="『논어』 이인(里仁) 제21장", url=CTEXT + "analects/li-ren", translator=SELF_TR,
         topics=["FAMILY"], msgs=["RELATION"], cautions=["FAMILY_CONFLICT", "GRIEF"],
         meaning="부모님이 나이 들어 가심을 보며 드는 고마움과 걱정이 함께하는 마음.",
         sit=["부모님께 고마운 마음을 표현하고 싶을 때"],
         note="갈등 직후·상실 상황에서는 제외.", diff="medium"),
    # ── 도덕경·장자 ─────────────────────────────────────────────
    dict(text="천 리 길도 발밑에서 시작된다.", original="千里之行 始於足下", lang="lzh", author="노자", y=None,
         work="도덕경 64장", st="경전", detail="『도덕경』 제64장", url=CTEXT + "dao-de-jing", translator=SELF_TR,
         topics=["STUDY", "CAREER"], msgs=["SMALL_START"], cautions=[],
         meaning="아무리 큰일도 지금 내딛는 한 걸음에서 시작한다는 말.",
         sit=["할 일이 너무 많아 시작을 망설일 때", "계획만 세우고 미루고 있을 때"], note=None, diff="easy"),
    dict(text="아름드리나무도 털끝만 한 싹에서 자란다.", original="合抱之木 生於毫末", lang="lzh", author="노자", y=None,
         work="도덕경 64장", st="경전", detail="『도덕경』 제64장", url=CTEXT + "dao-de-jing", translator=SELF_TR,
         topics=["STUDY", "SELF"], msgs=["SMALL_START", "GROWTH"], cautions=[],
         meaning="지금의 작은 노력이 나중에 큰 성장이 된다는 믿음.",
         sit=["내 노력이 너무 작아 보일 때"], note=None, diff="medium"),
    dict(text="가장 좋은 것은 물과 같다.", original="上善若水", lang="lzh", author="노자", y=None, work="도덕경 8장",
         st="경전", detail="『도덕경』 제8장", url=CTEXT + "dao-de-jing", translator=SELF_TR,
         topics=["EMOTION", "FRIEND"], msgs=["REST", "RELATION"], cautions=[],
         meaning="물처럼 힘을 빼고 부드럽게 흐르는 태도가 갈등을 줄인다는 지혜.",
         sit=["다툼 속에서 힘을 빼고 유연해지고 싶을 때"],
         note="짧지만 뜻이 추상적 — 선정 이유에 의미를 함께 보여 줄 것.", diff="medium"),
    dict(text="남을 아는 사람은 지혜롭고, 자기를 아는 사람은 밝다.", original="知人者智 自知者明", lang="lzh", author="노자",
         y=None, work="도덕경 33장", st="경전", detail="『도덕경』 제33장", url=CTEXT + "dao-de-jing", translator=SELF_TR,
         topics=["SELF", "CAREER"], msgs=["BE_YOURSELF", "SELF_ACCEPT"], cautions=[],
         meaning="남과 비교하기보다 나를 아는 것이 더 밝은 길이라는 생각.",
         sit=["남과 비교하느라 정작 나를 잘 모를 때", "나에게 맞는 적성을 찾고 싶을 때"], note=None, diff="easy"),
    dict(text="큰 그릇은 늦게 이루어진다.", original="大器晩成", lang="lzh", author="노자", y=None, work="도덕경 41장",
         st="경전", detail="『도덕경』 제41장", url=CTEXT + "dao-de-jing", translator=SELF_TR,
         topics=["CAREER", "SELF", "STUDY"], msgs=["HOPE", "SELF_ACCEPT"], cautions=[],
         meaning="남보다 늦어 보여도 천천히 자라는 사람에게는 그만의 때가 있다는 말.",
         sit=["친구들보다 늦는 것 같아 조급할 때"],
         note="'지금은 부족하다'는 전제로 들리지 않게 선정 이유를 쓸 것.", diff="easy"),
    dict(text="사람들은 모두 쓸모 있는 것의 쓸모는 알면서, 쓸모없어 보이는 것의 쓸모는 알지 못한다.",
         original="人皆知有用之用 而莫知無用之用也", lang="lzh", author="장자", y=None, work="장자 · 인간세", st="경전",
         detail="『장자』 내편 인간세(人間世)", url=CTEXT + "zhuangzi/man-in-the-world", translator=SELF_TR,
         topics=["SELF", "EMOTION", "CAREER"], msgs=["SELF_ACCEPT", "REST", "BE_YOURSELF"], cautions=[],
         meaning="당장 쓸모없어 보이는 시간과 나에게도 저마다의 쓸모가 있다는 생각.",
         sit=["쓸모 있는 사람이 되어야 한다는 압박을 느낄 때", "쉬는 시간이 아깝게 느껴질 때"], note=None, diff="medium"),
    dict(text="그대는 물고기가 아닌데, 물고기의 즐거움을 어찌 아는가?", original="子非魚 安知魚之樂", lang="lzh",
         author="장자", y=None, work="장자 · 추수", st="경전", detail="『장자』 외편 추수(秋水) — 혜자의 물음",
         url=CTEXT + "zhuangzi/floods-of-autumn", translator=SELF_TR, topics=["SELF", "FAMILY"], msgs=["BE_YOURSELF"],
         cautions=[], meaning="내가 좋아하는 것의 즐거움은 남이 함부로 판단할 수 없다는 생각.",
         sit=["내가 좋아하는 것을 남들이 이해하지 못할 때"], note="원문은 장자와 혜자의 대화 — 출처에 대화임을 표시.",
         diff="medium"),
    # ── 어린 왕자 (프랑스어 원문 + 자체 번역) ──────────────────────
    dict(text="마음으로 보아야 잘 보여. 가장 중요한 것은 눈에 보이지 않아.",
         original="On ne voit bien qu'avec le cœur. L'essentiel est invisible pour les yeux.", lang="fr",
         author="앙투안 드 생텍쥐페리", y=1944, work="어린 왕자", st="동화", detail="『Le Petit Prince』(1943) 21장",
         translator=SELF_TR, topics=["SELF", "FRIEND"], msgs=["SELF_ACCEPT", "RELATION"], cautions=[],
         meaning="겉모습보다 마음으로 알아보는 것이 더 중요하다는 말.",
         sit=["외모나 겉모습으로 평가받는 것 같을 때", "SNS 속 모습과 나를 비교할 때"], note=None, diff="easy"),
    dict(text="네 장미를 그토록 소중하게 만든 건, 네가 장미에게 들인 시간이야.",
         original="C'est le temps que tu as perdu pour ta rose qui fait ta rose si importante.", lang="fr",
         author="앙투안 드 생텍쥐페리", y=1944, work="어린 왕자", st="동화", detail="『Le Petit Prince』(1943) 21장",
         translator=SELF_TR, topics=["FRIEND", "FAMILY"], msgs=["RELATION", "EFFORT"], cautions=[],
         meaning="함께 쌓아 온 시간과 정성이 관계를 특별하게 만든다는 말.",
         sit=["오래된 친구와의 관계가 소중하게 느껴질 때", "공들인 일이 의미 있다고 느끼고 싶을 때"], note=None, diff="easy"),
    dict(text="나비를 알고 싶으면 애벌레 두세 마리쯤은 견뎌야 해.",
         original="Il faut bien que je supporte deux ou trois chenilles si je veux connaître les papillons.", lang="fr",
         author="앙투안 드 생텍쥐페리", y=1944, work="어린 왕자", st="동화", detail="『Le Petit Prince』(1943) 9장",
         translator=SELF_TR, topics=["STUDY", "FRIEND", "EMOTION"], msgs=["GROWTH"],
         cautions=["TOXIC_POSITIVITY", "BULLYING"],
         meaning="좋은 것을 만나기까지 거쳐야 하는 불편한 시간도 있다는 말.",
         sit=["지금의 불편함이 더 나은 것으로 가는 과정이라 느낄 때"],
         note="괴롭힘 피해·위로가 필요한 상황에서는 '견뎌라'로 들리므로 제외.", diff="easy"),
    dict(text="사막이 아름다운 건 어딘가에 우물을 숨기고 있어서야.",
         original="Ce qui embellit le désert, […] c'est qu'il cache un puits quelque part...", lang="fr",
         author="앙투안 드 생텍쥐페리", y=1944, work="어린 왕자", st="동화", detail="『Le Petit Prince』(1943) 24장",
         translator=SELF_TR, topics=["CAREER", "EMOTION"], msgs=["HOPE"], cautions=[],
         meaning="막막해 보이는 시간에도 어딘가 희망이 숨어 있다는 말.",
         sit=["미래가 막막하고 아무것도 보이지 않는 것 같을 때"], note=None, diff="easy"),
    dict(text="어른들은 혼자서는 아무것도 이해하지 못해. 그래서 아이들은 늘 설명해 줘야 하니 피곤하지.",
         original="Les grandes personnes ne comprennent jamais rien toutes seules, et c'est fatigant, pour les enfants, de toujours et toujours leur donner des explications.",
         lang="fr", author="앙투안 드 생텍쥐페리", y=1944, work="어린 왕자", st="동화", detail="『Le Petit Prince』(1943) 1장",
         translator=SELF_TR, topics=["FAMILY"], msgs=["COMFORT"], cautions=[],
         meaning="내 마음을 어른에게 설명하느라 지친 마음에 대한 유쾌한 공감.",
         sit=["부모님께 내 생각을 설명하다 지쳤을 때"],
         note="부모를 비난하도록 부추기지 않게 '공감'으로만 사용.", diff="easy"),
    # ── 빨강머리 앤 (영어 원문 + 자체 번역) ──────────────────────────
    dict(text="내일은 아직 아무 실수도 하지 않은 새날이라고 생각하면 멋지지 않아요?",
         original="Marilla, isn't it nice to think that tomorrow is a new day with no mistakes in it yet?", lang="en",
         author="L. M. 몽고메리", y=1942, work="빨강머리 앤", st="소설", detail="『Anne of Green Gables』(1908) 21장",
         url=GUT + "45", translator=SELF_TR, topics=["STUDY", "EMOTION", "SELF"], msgs=["HOPE", "COMFORT"], cautions=[],
         meaning="오늘 실수했어도 내일은 새로 시작할 수 있다는 위로.",
         sit=["실수하고 속상한 날", "시험을 망쳐 오늘이 엉망처럼 느껴질 때"], note=None, diff="easy"),
    dict(text="10월이 있는 세상에 살고 있어서 정말 기뻐요.",
         original="I'm so glad I live in a world where there are Octobers.", lang="en", author="L. M. 몽고메리", y=1942,
         work="빨강머리 앤", st="소설", detail="『Anne of Green Gables』(1908) 16장", url=GUT + "45", translator=SELF_TR,
         topics=["EMOTION"], msgs=["REST", "HOPE"], cautions=["TOXIC_POSITIVITY"],
         meaning="계절 같은 작은 기쁨을 알아차리는 마음.", sit=["작은 기쁨을 찾아보고 싶을 때"],
         note="슬픔 직후에는 기쁨을 강요하는 말로 들릴 수 있어 제외.", diff="easy"),
    dict(text="마음이 통하는 친구는 생각했던 것만큼 드물지 않아요. 세상에 그런 친구가 이렇게 많다는 걸 알게 되니 정말 멋져요.",
         original="Kindred spirits are not so scarce as I used to think. It's splendid to find out there are so many of them in the world.",
         lang="en", author="L. M. 몽고메리", y=1942, work="빨강머리 앤", st="소설",
         detail="『Anne of Green Gables』(1908) 19장", url=GUT + "45", translator=SELF_TR, topics=["FRIEND"],
         msgs=["RELATION", "HOPE"], cautions=[],
         meaning="나와 통하는 친구를 만날 수 있다는 희망.",
         sit=["친구가 없다고 느낄 때", "새 학기에 친구를 사귈 수 있을지 걱정될 때"], note=None, diff="easy"),
    dict(text="내 안에는 서로 다른 앤이 아주 많이 있어요.", original="There's such a lot of different Annes in me.",
         lang="en", author="L. M. 몽고메리", y=1942, work="빨강머리 앤", st="소설",
         detail="『Anne of Green Gables』(1908) 20장 — 일부 발췌", url=GUT + "45", translator=SELF_TR,
         topics=["SELF", "EMOTION"], msgs=["SELF_ACCEPT", "BE_YOURSELF"], cautions=[],
         meaning="기분과 모습이 여러 가지인 나도 모두 나라는 생각.",
         sit=["기분이 자주 바뀌어 내가 이상한가 싶을 때"], note="원문 뒷문장(자신을 골칫거리라 부름)은 발췌하지 않음.",
         diff="easy"),
    dict(text="정다운 세상아, 너는 참 아름답구나. 네 안에 살아 있어서 기뻐.",
         original="Dear old world, you are very lovely, and I am glad to be alive in you.", lang="en",
         author="L. M. 몽고메리", y=1942, work="빨강머리 앤", st="소설", detail="『Anne of Green Gables』(1908) 33장",
         url=GUT + "45", translator=SELF_TR, topics=["EMOTION"], msgs=["HOPE"], cautions=["GRIEF", "TOXIC_POSITIVITY"],
         meaning="지금 여기 있는 세상의 아름다움을 느끼는 감사의 마음.", sit=["기분 좋은 날을 기억해 두고 싶을 때"],
         note="상실·슬픔 상황에서는 제외.", diff="easy"),
    # ── 기타 해외 고전 ───────────────────────────────────────────
    dict(text="누군가 친구들과 발을 맞추지 않는다면, 그건 그가 다른 북소리를 듣고 있기 때문일지도 몰라요. 그가 듣는 음악에 맞춰 걷게 두세요.",
         original="If a man does not keep pace with his companions, perhaps it is because he hears a different drummer. Let him step to the music which he hears, however measured or far away.",
         lang="en", author="헨리 데이비드 소로", y=1862, work="월든", st="에세이", detail="『Walden』(1854) 맺음말 — 일부 발췌",
         url=GUT + "205", translator=SELF_TR, topics=["CAREER", "SELF", "FRIEND"], msgs=["BE_YOURSELF", "SELF_ACCEPT"],
         cautions=[], meaning="남들과 다른 속도와 방향도 괜찮다는 생각.",
         sit=["친구들과 다른 진로·속도를 택해 불안할 때", "남의 기준에 맞추느라 지칠 때"], note=None, diff="medium"),
    dict(text="너 자신을 믿어라.", original="Trust thyself: every heart vibrates to that iron string.", lang="en",
         author="랠프 월도 에머슨", y=1882, work="자기신뢰", st="에세이", detail="「Self-Reliance」『Essays: First Series』(1841) — 앞 구절 발췌",
         url=GUT + "2944", translator=SELF_TR, topics=["SELF", "CAREER"], msgs=["BE_YOURSELF"], cautions=[],
         meaning="남의 평가보다 내 안의 목소리를 믿으라는 말.", sit=["자신감이 떨어져 내 선택을 믿기 어려울 때"],
         note=None, diff="easy"),
    dict(text="폭풍은 무섭지 않아요. 나는 내 배를 모는 법을 배우고 있으니까요.",
         original="I'm not afraid of storms, for I'm learning how to sail my ship.", lang="en", author="루이자 메이 올컷",
         y=1888, work="작은 아씨들", st="소설", detail="『Little Women』(1868–69) 44장", url=GUT + "514",
         translator=SELF_TR, topics=["EMOTION", "CAREER", "STUDY"], msgs=["GROWTH", "HOPE"], cautions=[],
         meaning="어려움 속에서도 스스로 헤쳐 가는 법을 배우고 있다는 믿음.",
         sit=["힘든 일을 겪으며 조금씩 배우고 있을 때"], note=None, diff="easy"),
    dict(text="그냥 배 위에서 느긋하게 노는 것만큼 해 볼 만한 일은 정말이지 아무것도 없어.",
         original="there is NOTHING—absolutely nothing—half so much worth doing as simply messing about in boats.",
         lang="en", author="케네스 그레이엄", y=1932, work="버드나무에 부는 바람", st="동화",
         detail="『The Wind in the Willows』(1908) 1장 — 일부 발췌", url=GUT + "289", translator=SELF_TR,
         topics=["EMOTION"], msgs=["REST"], cautions=[],
         meaning="아무것도 하지 않고 노는 시간도 충분히 가치 있다는 유쾌한 말.",
         sit=["쉬는 것에 죄책감이 들 때", "잠깐 아무 생각 없이 쉬고 싶을 때"], note=None, diff="easy"),
    dict(text="도대체 나는 누구지? 아, 그게 바로 큰 수수께끼야!", original="Who in the world am I? Ah, that's the great puzzle!",
         lang="en", author="루이스 캐럴", y=1898, work="이상한 나라의 앨리스", st="동화",
         detail="『Alice's Adventures in Wonderland』(1865) 2장", url=GUT + "11", translator=SELF_TR,
         topics=["CAREER", "SELF"], msgs=["SELF_ACCEPT", "GROWTH"], cautions=[],
         meaning="나를 아직 다 알지 못하는 것은 당연하고, 알아 가는 것 자체가 모험이라는 말.",
         sit=["내가 뭘 좋아하는지 모르겠을 때"], note=None, diff="easy"),
    dict(text="어제로 돌아가 봤자 소용없어. 그때의 나는 다른 사람이었으니까.",
         original="it's no use going back to yesterday, because I was a different person then.", lang="en",
         author="루이스 캐럴", y=1898, work="이상한 나라의 앨리스", st="동화",
         detail="『Alice's Adventures in Wonderland』(1865) 10장 — 일부 발췌", url=GUT + "11", translator=SELF_TR,
         topics=["SELF", "EMOTION"], msgs=["GROWTH", "SELF_ACCEPT"], cautions=[],
         meaning="지난 실수에 머물기보다 이미 달라진 나를 보자는 말.",
         sit=["지난 실수가 자꾸 떠오를 때"], note=None, diff="easy"),
    dict(text="무엇보다도, 너 자신에게 진실하라.", original="This above all: to thine own self be true", lang="en",
         author="윌리엄 셰익스피어", y=1616, work="햄릿", st="희곡", detail="『Hamlet』 1막 3장 — 폴로니어스의 대사",
         url=GUT + "1524", translator=SELF_TR, topics=["SELF", "CAREER"], msgs=["BE_YOURSELF"], cautions=[],
         meaning="남의 기준보다 나 자신에게 솔직한 것이 먼저라는 말.",
         sit=["남의 기준에 맞추느라 지칠 때"], note=None, diff="easy"),
    dict(text="의심은 배신자라서, 해 보기를 두려워하게 만들어 우리가 얻을 수도 있었던 좋은 것을 잃게 한다.",
         original="Our doubts are traitors, / And make us lose the good we oft might win / By fearing to attempt.",
         lang="en", author="윌리엄 셰익스피어", y=1616, work="자에는 자로", st="희곡", detail="『Measure for Measure』 1막 4장",
         url=GUT + "1530", translator=SELF_TR, topics=["STUDY", "CAREER"], msgs=["SMALL_START"],
         cautions=["EXHAUSTION", "SELF_BLAME"],
         meaning="실패가 두려워 시도조차 하지 않으면 얻을 기회를 놓친다는 말.",
         sit=["실패가 두려워 시작을 망설일 때"], note="자책이 심하거나 지친 학생에게는 재촉으로 들림.", diff="medium"),
    dict(text="해를 잃었다고 눈물 흘리면, 별들도 놓치게 된다.",
         original="If you shed tears when you miss the sun, you also miss the stars.", lang="en",
         author="라빈드라나트 타고르", y=1941, work="길 잃은 새들", st="시", detail="『Stray Birds』(1916) 6",
         url=GUT + "6524", translator=SELF_TR, topics=["EMOTION", "STUDY"], msgs=["HOPE"],
         cautions=["TOXIC_POSITIVITY", "GRIEF"],
         meaning="놓친 것에만 머물면 다른 기회를 보지 못할 수 있다는 말.",
         sit=["실망한 일 뒤에 다른 기회를 찾아보고 싶을 때"],
         note="'울지 말라'로 들릴 수 있어 위로를 원하거나 상실 중일 때 제외.", diff="easy"),
    dict(text="여러분의 아이는 여러분의 아이가 아닙니다. 그들은 스스로를 갈망하는 삶의 아들딸입니다.",
         original="Your children are not your children. They are the sons and daughters of Life's longing for itself.",
         lang="en", author="칼릴 지브란", y=1931, work="예언자", st="시", detail="『The Prophet』(1923) 「아이들에 대하여」",
         url=GUT + "58585", translator=SELF_TR, topics=["FAMILY", "CAREER"], msgs=["BE_YOURSELF"],
         cautions=["FAMILY_CONFLICT"],
         meaning="자녀의 삶은 부모의 기대가 아니라 그 자신의 삶이라는 생각.",
         sit=["부모님의 기대와 내가 원하는 진로가 다를 때"],
         note="부모와 대립을 부추기는 용도로 쓰지 않음 — 다툼 직후 제외.", diff="medium"),
    dict(text="아이들에게 사랑은 줄 수 있어도 생각까지 줄 수는 없습니다. 아이들에게는 자기만의 생각이 있으니까요.",
         original="You may give them your love but not your thoughts, For they have their own thoughts.", lang="en",
         author="칼릴 지브란", y=1931, work="예언자", st="시", detail="『The Prophet』(1923) 「아이들에 대하여」",
         url=GUT + "58585", translator=SELF_TR, topics=["FAMILY"], msgs=["BE_YOURSELF"], cautions=[],
         meaning="부모님의 사랑과 별개로 나만의 생각을 가질 수 있다는 말.",
         sit=["부모님의 간섭·기대가 부담스러울 때"], note=None, diff="easy"),
    dict(text="여러분은 활이고, 아이들은 살아 있는 화살이 되어 앞으로 날아갑니다.",
         original="You are the bows from which your children as living arrows are sent forth.", lang="en",
         author="칼릴 지브란", y=1931, work="예언자", st="시", detail="『The Prophet』(1923) 「아이들에 대하여」",
         url=GUT + "58585", translator=SELF_TR, topics=["FAMILY", "CAREER"], msgs=["BE_YOURSELF", "GROWTH"], cautions=[],
         meaning="가족은 나를 앞으로 나아가게 하는 활이고, 나는 나만의 방향으로 날아간다는 비유.",
         sit=["가족의 응원 속에서 내 길을 찾고 싶을 때"], note=None, diff="medium"),
    dict(text="가장 좋은 것은 친구를 위해 남겨 두세요.", original="And let your best be for your friend.", lang="en",
         author="칼릴 지브란", y=1931, work="예언자", st="시", detail="『The Prophet』(1923) 「우정에 대하여」",
         url=GUT + "58585", translator=SELF_TR, topics=["FRIEND"], msgs=["RELATION"], cautions=[],
         meaning="친구에게 내 가장 좋은 마음을 나누자는 말.", sit=["친구에게 마음을 다하고 싶을 때"], note=None, diff="easy"),
    dict(text="느리더라도 꾸준하면 경주에서 이긴다.", original="Slow but steady wins the race.", lang="en", author="이솝",
         y=None, work="토끼와 거북", st="우화", detail="『Aesop's Fables』 G. F. Townsend 영역(1867) 교훈문",
         url=GUT + "21", translator=SELF_TR, topics=["STUDY", "SELF"], msgs=["EFFORT", "HOPE"], cautions=[],
         meaning="남보다 느려도 꾸준히 해 온 노력은 결국 힘이 된다는 말.",
         sit=["남보다 느린 것 같지만 꾸준히 하고 있을 때"],
         note="경쟁·비교 프레임을 강화하지 않게 '꾸준함'에 초점을 둔 선정 이유를 쓸 것.", diff="easy"),
    dict(text="집만 한 곳은 없어.", original="There is no place like home.", lang="en", author="L. 프랭크 바움", y=1919,
         work="오즈의 마법사", st="동화", detail="『The Wonderful Wizard of Oz』(1900) 4장", url=GUT + "55",
         translator=SELF_TR, topics=["FAMILY"], msgs=["RELATION", "COMFORT"],
         cautions=["UNSAFE_HOME", "FAMILY_CONFLICT", "GRIEF"],
         meaning="편안히 돌아갈 곳이 있다는 안도감.", sit=["집과 가족이 그리울 때(수련회·기숙사 등)"],
         note="가정이 안전하지 않거나 갈등·상실 중인 학생에게는 상처가 될 수 있어 제외.", diff="easy"),
    # ── 전래 속담 ───────────────────────────────────────────────
    dict(text="천 리 길도 한 걸음부터", author="전래 속담", y=None, work="한국 속담", st="속담", detail="국립국어원 표준국어대사전 등재 속담",
         topics=["STUDY", "CAREER"], msgs=["SMALL_START"], cautions=[],
         meaning="큰일도 작은 한 걸음에서 시작한다는 말.", sit=["시작이 막막할 때"], note=None, diff="easy"),
    dict(text="백지장도 맞들면 낫다", author="전래 속담", y=None, work="한국 속담", st="속담", detail="국립국어원 표준국어대사전 등재 속담",
         topics=["STUDY", "FRIEND", "FAMILY"], msgs=["HELP", "RELATION"], cautions=[],
         meaning="쉬운 일도 함께하면 더 낫다는 말 — 도움을 청해도 괜찮다는 뜻.",
         sit=["혼자 끙끙대지 말고 도움을 청하고 싶을 때", "함께 해결하고 싶을 때"], note=None, diff="easy"),
    dict(text="쥐구멍에도 볕 들 날 있다", author="전래 속담", y=None, work="한국 속담", st="속담", detail="국립국어원 표준국어대사전 등재 속담",
         topics=["EMOTION", "CAREER"], msgs=["HOPE"], cautions=["TOXIC_POSITIVITY", "GRIEF"],
         meaning="지금 힘들어도 좋은 날이 올 수 있다는 말.", sit=["오랫동안 잘 안 풀려 지칠 때"],
         note="'쥐구멍' 표현이 자신을 낮춘다고 느낄 수 있고, 위로를 원할 때는 섣부른 낙관이 될 수 있음.", diff="easy"),
    dict(text="비 온 뒤에 땅이 굳어진다", author="전래 속담", y=None, work="한국 속담", st="속담", detail="국립국어원 표준국어대사전 등재 속담",
         topics=["FRIEND", "FAMILY"], msgs=["GROWTH", "RELATION"], cautions=["TOXIC_POSITIVITY", "BULLYING"],
         meaning="다툼이나 어려움을 지나고 나면 관계가 더 단단해질 수 있다는 말.",
         sit=["다툰 뒤 화해했을 때"], note="갈등·괴롭힘을 미화할 수 있어 진행 중인 갈등에는 사용하지 않음.", diff="easy"),
    dict(text="가는 말이 고와야 오는 말이 곱다", author="전래 속담", y=None, work="한국 속담", st="속담", detail="국립국어원 표준국어대사전 등재 속담",
         topics=["FRIEND", "FAMILY"], msgs=["RELATION"], cautions=["BULLYING", "FAMILY_CONFLICT"],
         meaning="내가 먼저 고운 말을 건네면 관계가 부드러워진다는 말.",
         sit=["스스로 말투를 돌아보고 싶을 때"], note="피해 학생에게는 탓하는 말로 들림 — 제외.", diff="easy"),
    dict(text="티끌 모아 태산", author="전래 속담", y=None, work="한국 속담", st="속담", detail="국립국어원 표준국어대사전 등재 속담",
         topics=["STUDY"], msgs=["EFFORT", "SMALL_START"], cautions=[],
         meaning="작은 노력도 쌓이면 큰 결과가 된다는 말.", sit=["매일 조금씩 하는 공부가 의미 있나 싶을 때"],
         note=None, diff="easy"),
]

# PROJECT 문서의 조사 예시 — 이용허락 미확보 → 추천·시연 제외(servable=False)
REVIEW_REQUIRED: list[dict] = [
    dict(text="자세히 보아야 / 예쁘다", author="나태주", work="풀꽃 1", st="시", detail="출판사 제공 본문(일부) — 조사 예시",
         topics=["SELF"], msgs=["SELF_ACCEPT"], meaning="나의 장점을 아직 찾지 못할 때", sit=["나의 장점을 아직 찾지 못할 때"]),
    dict(text="행복한 순간만이 유일하게 그리움을 이겨.", author="천선란", work="천 개의 파랑", st="소설",
         detail="출판사 소개 수록 문장 — 조사 예시", topics=["EMOTION"], msgs=["COMFORT"], meaning="지나간 좋은 시간이 그리울 때",
         sit=["지나간 좋은 시간이 그리울 때"]),
    dict(text="그렇지만 네가 이 세상에 있고 없고는 엄청난 차이야.", author="찰리 맥커시", work="소년과 두더지와 여우와 말",
         st="그림책", detail="이진경 옮김, 본문 발췌 — 조사 예시", translator="이진경", tr="published", topics=["SELF"],
         msgs=["SELF_ACCEPT"], meaning="내가 별로 중요하지 않은 사람처럼 느껴질 때", sit=["내가 중요하지 않게 느껴질 때"]),
    dict(text="혼자서는 할 수 있는 일이 적지만, 함께라면 많은 일을 할 수 있어요.", author="헬렌 켈러", work="공연 대본 속 발언",
         st="연설", detail="AFB 기록, 자체 번역 예시 — 저작자 사망 1968년(국내 보호기간 내)", translator=SELF_TR, tr="self",
         topics=["STUDY", "FRIEND", "FAMILY"], msgs=["HELP"], meaning="도움을 요청하거나 함께 해결하고 싶을 때",
         sit=["도움을 요청하고 싶을 때"]),
    dict(text="나답게 살 수 있다면, 나는 만족할 거야.", author="안네 프랑크", work="1944.4.11. 일기", st="일기",
         detail="안네 프랑크 하우스 자료, 자체 번역 예시 — 원문 판본 권리관계 확인 필요", translator=SELF_TR, tr="self",
         topics=["SELF"], msgs=["BE_YOURSELF"], meaning="남의 기준에 맞추느라 지칠 때", sit=["남의 기준에 맞추느라 지칠 때"]),
    dict(text="마음껏 제 실력을 발휘할 수 있도록 하는게 목표에요.", author="김연아", work="올림픽을 앞둔 인터뷰", st="인터뷰",
         detail="SBS 원문 — 조사 예시", topics=["STUDY"], msgs=["EFFORT"],
         meaning="결과에 대한 부담을 줄이고 준비한 것을 해보고 싶을 때", sit=["결과 부담을 줄이고 싶을 때"]),
]


def _rights(item: dict) -> str:
    """권리 근거 문자열을 만듭니다."""
    if item["author"] == "전래 속담":
        return PD_PROVERB
    if item.get("y") is None:
        return PD_CLASSIC
    if item.get("lang", "ko") == "ko":
        return PD_KO.format(y=item["y"])
    return PD_FOREIGN.format(y=item["y"])


def build() -> tuple[list[dict], list[dict]]:
    """원천 리스트를 저장 스키마로 변환합니다.

    Returns:
        (서비스 후보 목록, 검토 필요 목록)
    """
    quotes: list[dict] = []
    for idx, item in enumerate(RAW, start=1):
        if item.get("y") is not None and item["y"] >= 1963:
            raise ValueError(f"보호기간 내 저작자 포함: {item['author']}")
        lang = item.get("lang", "ko")
        quotes.append(
            {
                "quote_id": f"Q{idx:03d}",
                "text": item["text"],
                "original_text": item.get("original"),
                "original_language": lang,
                "author": item["author"],
                "author_death_year": item.get("y"),
                "work_title": item["work"],
                "source_type": item["st"],
                "source_detail": item.get("detail"),
                "source_url": item.get("url"),
                "translator": item.get("translator"),
                "translation_type": "self" if item.get("translator") else "none",
                "topic_tags": item["topics"],
                "message_tags": item["msgs"],
                "caution_tags": item["cautions"],
                "meaning": item["meaning"],
                "suitable_situations": item["sit"],
                "caution_note": item.get("note"),
                "difficulty": item.get("diff", "easy"),
                "rights_basis": _rights(item),
                "usage_status": "pd_expired_candidate",
                "review_status": "ai_draft",
                "servable": True,
                "collected_at": COLLECTED_AT,
            }
        )
    review: list[dict] = []
    for idx, item in enumerate(REVIEW_REQUIRED, start=1):
        review.append(
            {
                "quote_id": f"R{idx:03d}",
                "text": item["text"],
                "original_text": None,
                "original_language": "ko",
                "author": item["author"],
                "author_death_year": None,
                "work_title": item["work"],
                "source_type": item["st"],
                "source_detail": item["detail"],
                "source_url": None,
                "translator": item.get("translator"),
                "translation_type": item.get("tr", "none"),
                "topic_tags": item["topics"],
                "message_tags": item["msgs"],
                "caution_tags": [],
                "meaning": item["meaning"],
                "suitable_situations": item["sit"],
                "caution_note": "이용허락 미확보 — 서비스·시연 제외",
                "difficulty": "easy",
                "rights_basis": "보호기간 내 저작물 또는 권리관계 미확인 — 회사 담당자 검토 필요",
                "usage_status": "permission_needed",
                "review_status": "ai_draft",
                "servable": False,
                "collected_at": COLLECTED_AT,
            }
        )
    return quotes, review


def main() -> int:
    """JSON·CSV 파일과 라벨 분포 통계를 출력합니다."""
    try:
        quotes, review = build()
        everything = quotes + review
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "quotes.json").write_text(json.dumps(everything, ensure_ascii=False, indent=2), encoding="utf-8")
        with (OUT_DIR / "quotes.csv").open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(everything[0].keys()))
            writer.writeheader()
            for row in everything:
                flat = dict(row)
                for key in ("topic_tags", "message_tags", "caution_tags", "suitable_situations"):
                    flat[key] = "|".join(row[key])
                writer.writerow(flat)
        topic_counter = Counter(t for q in quotes for t in q["topic_tags"])
        msg_counter = Counter(m for q in quotes for m in q["message_tags"])
        stats = {
            "servable_quotes": len(quotes),
            "review_required": len(review),
            "topic_coverage(중복 집계 아님: 주제별 태그 수)": dict(topic_counter),
            "message_coverage": dict(msg_counter),
            "min_topic_count": min(topic_counter.values()),
            "self_translated": sum(1 for q in quotes if q["translation_type"] == "self"),
            "korean_original": sum(1 for q in quotes if q["translation_type"] == "none"),
        }
        (OUT_DIR / "dataset_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("문구 %d건(+검토필요 %d건) 저장 완료: %s", len(quotes), len(review), OUT_DIR)
        logger.info("주제별 태그 수: %s", dict(topic_counter))
        if stats["min_topic_count"] < 15:
            logger.warning("주제별 15개 목표 미달 주제가 있습니다.")
        return 0
    except Exception:
        logger.exception("데이터셋 생성 실패")
        return 1
    finally:
        logger.info("build_quote_dataset 종료")


if __name__ == "__main__":
    sys.exit(main())
