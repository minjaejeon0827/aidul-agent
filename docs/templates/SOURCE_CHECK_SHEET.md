# 원문 대조 사람 확인 시트 — YYYY-MM-DD

> 자동 원문 대조(`crawler.verify_sources`)가 '불일치'·'확인 못 함'으로 남긴 문구와, 출처 주소가 없는 문구를 사람이 확인합니다.
> 근거: PROJECT_PROPOSAL §1 '인용문은 임의로 쉽게 고쳐 쓰지 않습니다' · docs/E2E_ROUND2_FIXES.md F-02 · docs/DESIGN.md D37
> 「연동 상태」의 '최근 자동 원문 대조' 줄에 '주의'가 보이면 이 시트를 씁니다.

| 항목 | 내용 |
|---|---|
| 확인자 · 시각 | |
| 대조 결과 파일 | `reports/source_verification.json`(또는 MySQL `quote_source_checks`) |
| 이번 일치율 | 일치 ( ) / 대조한 문구 ( ) — 출처 주소 없음 ( )건은 따로 |

## 1. 불일치·확인 못 함(문구마다)

| quote_id | 데이터 원문(앞 30자) | 대조 주소 | 점수 | 원인(하나 고름) | 조치 | 확인자 |
|---|---|---|---|---|---|---|
| | | | | ① 표기 차이(띄어쓰기·문장부호·이체자) ② 판본 차이(번역·교정본) ③ 주소가 본문이 아님 ④ 데이터 원문 오타 ⑤ 출처에 없음 | ①②: 그대로 두고 메모 / ③: 대조 주소 수정 요청 / ④: 데이터 수정(사람 검수 표시) / ⑤: `servable=false` 요청 | |

## 2. 출처 주소 없음(속담·고전 등)

| quote_id | 문장(앞 20자) | 공신력 있는 판본(사전·원전 이름) | 확인한 쪽·위치 | 결과(확인/교체 필요) |
|---|---|---|---|---|
| | | 예: 표준국어대사전 표제어 | | |

## 3. 데이터 반영

| 요청 | 명령·파일 | 시험 |
|---|---|---|
| 원문 오타 수정 | `scripts/build_quote_dataset.py` 항목 고침 → 실행(quotes.json·csv 함께) | `pytest tests/test_quote_flow.py` |
| 서비스 제외 | 같은 스크립트에서 servable False | 같음 |
| 대조 주소 변경 | `crawler/verify_sources.py` 의 `verification_url` 규칙(화면 출처 주소는 바꾸지 않음) | `pytest tests/test_e2e_round2_fixes.py -k f02` |
