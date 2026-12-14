"""무슨 그림일까? 대화 평가 — 실제 아이 그림으로 '말 주고받기'가 잘 되는지 봅니다(정확도가 목적이 아님).

구성
    import_drawings.py  아이 그림 폴더 → evaluation/private/drawings/D01.jpg …(파일 이름은 AI 에 보내지 않음)
    rubric.py           6가지 기준 규칙 점수 + LLM-as-a-Judge(gpt-6-luna, 키가 있을 때만)
    run.py              아이 역할 흉내(맞았어/아니야/힌트/정답/마무리 대답) → 보고서·사람 검수표

실제 아이 그림과 결과는 테스트 목적으로만 씁니다. 모두 ``evaluation/private/`` (git·도커 제외)에만 둡니다.
"""
