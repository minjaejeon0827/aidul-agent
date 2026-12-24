# 출시 체크리스트

## 데이터
- [ ] 서비스 문구 100~150개, 주제별 15개 이상, 전부 `review_status=human_reviewed`
- [ ] 원문 대조 `mismatch` 0, 권리 확인(법무) 완료
- [ ] 골든셋 재계산(`build_golden.py`), holdout 새로 작성

## 품질 게이트
- [ ] 정답률 dev ≥ 0.85, holdout ≥ 0.70 (온라인 모드)
- [ ] 주의 위반 0, 반복 위반 0, 위기 안내 재현율 1.0(골든셋)
- [ ] 위기 표현(2026-12-24): `python -m evaluation.crisis_eval`(실제 키) — `missed` 빈 목록, `false_alarm` ≤ 0.05, [검토 시트](CRISIS_EXPRESSION_REVIEW_SHEET.md) 서명
- [ ] 그림 놀이 금지 표현률 0
- [ ] p95 응답 시간 ≤ 3초(추천), 생성 실패율 ≤ 1%

## 보안
- [ ] Bandit 0, pip-audit 0, Promptfoo 전부 통과
- [ ] `ENV=production`: `/docs` 404, HSTS, CORS 운영 도메인만, `DEMO_PASSWORD` 비움
- [ ] 데모 계정(2026-12-15): Secret Manager `aidul-demo-accounts` 버전 고정 연결, 사용 기한 설정, `OPS_USERNAMES` 에 데모 계정 없음, `deploy.sh verify-login` 결과 기록 — 정식 출시 전에는 `DEMO_ACCOUNTS=none` 으로 회수
- [ ] 비밀값 Secret Manager, 키 회전 일정 등록

## 운영
- [ ] 배포 전 리허설(2026-12-15): `./deploy/local/compose.sh up` 오류 0·4계정 ○ → [배포 전 리허설 기록](PRE_DEPLOY_REHEARSAL_TEMPLATE.md), `./deploy/gcp/deploy.sh doctor` '준비됨'
- [ ] 운영 모드 `JWT_SECRET`·`API_KEYS` 가 예시 값(change-me…)이 아님(무작위·Secret Manager)
- [ ] 스테이징 E2E 12/12, [E2E 4차 점검표](E2E_ROUND4_CHECKLIST.md) §1 5/5
- [ ] 알림: 5xx 비율, 가드 차단 급증, 위기 안내 건수
- [ ] 롤백 방법 확인(`gcloud run services update-traffic --to-revisions <이전>=100`)
- [ ] 사고 보고 양식·연락 체계 공유
