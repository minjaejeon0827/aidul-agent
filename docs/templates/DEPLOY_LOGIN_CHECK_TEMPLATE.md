# 배포 뒤 로그인 확인 기록

> 배포(`deploy.sh deploy`)·계정 변경(`demo-accounts`)·기간 변경(`demo-expiry`) 뒤마다 한 장. 비밀번호·토큰은 적지 않습니다.
> 배포 전에 내 PC 에서 먼저 확인한 기록은 [배포 전 리허설 기록](PRE_DEPLOY_REHEARSAL_TEMPLATE.md)(2026-12-15)에 남깁니다.

| 항목 | 값 |
|---|---|
| 날짜·시각 / 작성자 | 2026-__-__ __:__ / |
| 한 일 | ☐ deploy ☐ demo-accounts ☐ demo-expiry ☐ Cloud Build 자동 배포 |
| 커밋(이미지 태그) | `./deploy/gcp/deploy.sh status` 의 '이미지' 줄 → |
| Cloud Run 리비전 | `gcloud run services describe aidul-agent --region asia-northeast3 --format='value(status.latestReadyRevisionName)'` → |
| 시크릿 버전(DEMO_ACCOUNTS_VERSION) | |
| 사용 기한(DEMO_ACCOUNTS_EXPIRE_AT) | |
| 약한 비밀번호 허용(DEMO_ALLOW_WEAK_PASSWORD) | true / false — true 면 이유: |

## 1. 결과(verify-login 출력 붙여 넣기)

```text
서비스 https://…run.app /health → 200
  ○ demo   200  로그인 성공
  ○ demo1  200  로그인 성공
  ○ demo2  200  로그인 성공
  ○ demo3  200  로그인 성공
```

## 2. 확인 목록

- [ ] `/health` 200, `/docs` 404(운영) — `/healthz → 404` 는 Cloud Run 예약 경로라 정상(2026-12-18 오후, 이 패치 전 도구)
- [ ] 계정 수가 의도와 같음(늘어난·빠진 계정 확인)
- [ ] Cloud Logging 에 "데모 계정 동기화 세대=N 로그인 가능=[…]" 1줄 이상, "약한 비밀번호라 … 만들지 않았어요" 없음
- [ ] "OPS_USERNAMES 에도 있어요" 오류 없음(데모 계정에 운영 권한 없음)
- [ ] 화면에서 한 계정으로 직접 로그인 → 오늘의 문장 1회·그림 놀이 1회
- [ ] (실패 시) [데모 계정 문서 §6 문제 해결](../DEMO_ACCOUNTS.md) 대로 조치하고 아래에 기록

## 3. 문제와 조치

| 계정 | 증상(상태 코드) | 원인 | 조치 | 다시 확인 |
|---|---|---|---|---|
| | | | | |
