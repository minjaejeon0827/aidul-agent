"""수집 문장 활용(2026-12-20) — 후보 문장 AI 1차 선별 → '오늘의 문장' 추천 후보.

흐름(파이프라인 — 각 단계가 걸러 다음 단계로 넘김):
    ① 규칙 검사(``screen.RuleScreen``): 길이·언어·이용 확인 상태·옛한글·민감 표현·개인정보·위기 표현
    ② LLM-as-a-Judge + 라벨 초안(``judges``): 쉬움·위로·홀로 읽힘·안전 점수, 주제·메시지·뜻·어울리는 상황 — 한 번 호출에 함께
    ③ 추천 후보 등록(``store.CurationRepository.promote``): quotes 표 ID Q10001~, review_status=ai_screened
    ④ 사람 검토(``python -m crawler.curate approve|reject|export``): human_reviewed · rejected

원칙(PROJECT_PROPOSAL.md):
    - 문장은 수집한 원문 그대로(고쳐 쓰지 않음) — AI 는 판정·라벨 초안만 씁니다.
    - 요청 시점에 문장을 만들거나 웹에서 찾지 않습니다(실시간 인용문 생성 제외) — 밤 시간대 일괄 처리.
    - 라벨 초안은 AI, 최종 목록은 사람이 검토(ai_screened → human_reviewed).
"""
