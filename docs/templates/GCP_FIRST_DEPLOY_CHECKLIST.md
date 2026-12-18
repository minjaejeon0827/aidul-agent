# GCP 첫 배포 체크리스트(윈도 PC) — 2026-12-15

> 언제: 윈도 PC 에서 처음 Cloud Run 에 올릴 때, 팀원이 처음 배포를 따라 할 때(짝 작업 1회).
> 순서·이유: [RUN_GUIDE §5](../RUN_GUIDE.md#5-gcp-cloud-run-배포), 사고 예시: [2026-12-15 윈도 cmd 에서 실행](../incidents/2026-12-15_gcp_windows_shell.md).
> **비밀번호·키·토큰은 이 문서에 적지 않습니다**(아이디·결과만).

| 항목 | 값 |
|---|---|
| 날짜·작업자 | 2026-__-__ / |
| 프로젝트 ID(이름 아님) | |
| 리전·서비스 | asia-northeast3 / aidul-agent |
| 배포 프로필 | demo(처음 기본) / prod |
| 서비스 주소 | https://…run.app |

## 1. 창·도구(처음 한 번)

| # | 확인 | 명령(한 줄에 하나, Ubuntu 창) | 기대 결과 | ○/× |
|---|---|---|---|---|
| 1 | 맞는 창 | 시작 메뉴 → Ubuntu | 프롬프트가 `…$` 로 끝남(`D:\…>`·`PS …>` 가 아님) | |
| 2 | 저장소 폴더 | `cd /mnt/d/minjae/aidul-agent` | 오류 없음 | |
| 3 | Ubuntu 용 gcloud | `./deploy/gcp/deploy.sh install-gcloud` | `설치 완료` 또는 `이미 설치돼 있어요` | |
| 4 | gcloud 위치 | `command -v gcloud` | `/usr/bin/gcloud`(`/mnt/c/…` 가 아님) | |
| 5 | 로그인 | `gcloud auth login` | `You are now logged in as …` | |

## 2. 점검·자원

| # | 확인 | 명령 | 기대 결과 | ○/× |
|---|---|---|---|---|
| 6 | 프로젝트 ID | `export PROJECT_ID=aidul-agent` | (출력 없음) — 값은 `gcloud projects list` 의 PROJECT_ID 열 | |
| 7 | CORS 는 비움 | `unset CORS_ORIGINS` | (출력 없음) — 직접 도메인은 RUN_GUIDE §5.4 를 본 뒤 | |
| 8 | 배포 전 점검 | `./deploy/gcp/deploy.sh doctor` | 1/8~8/8 이 끝까지 나옴. 처음은 `△ 아직 꺼진 API 8~9개` · `결과: 오류(×) 없음 — 다음: … setup`(× 가 있으면 안내대로) | |
| 9 | 결제 예산 알림 | 콘솔 → 결제 → 예산 및 알림 | 월 $____ · 50/90/100% 알림 | |
| 10 | 자원 만들기 | `./deploy/gcp/deploy.sh setup` | 10~20분, 비밀값 입력은 Enter 로 건너뛰어도 됨 | |
| 10-1 | 다시 점검 | `./deploy/gcp/deploy.sh doctor` | `○ 필요한 API 12개 모두 켜짐` · `○ 비밀값 4개` · `○ 빌드 전용 계정 aidul-build`(setup 을 예전 스크립트로 했다면 `△ … 준비 전` · `다음: … build` 도 정상) · `○ Cloud SQL 직접 접속 막힘` | |

## 3. 배포·계정

| # | 확인 | 명령 | 기대 결과 | ○/× |
|---|---|---|---|---|
| 10-1 | 외부 키 옮기기(2026-12-17) | `./deploy/gcp/deploy.sh keys` | `.env` 에 넣은 키마다 `○ … GCP 에 넣음 … 완료` 또는 `○ 같음`. `△ .env 값을 쓸 수 없음` 이면 그 줄 확인. **값은 화면에 나오지 않아야 정상** | |
| 11 | 이미지 | `./deploy/gcp/deploy.sh build` | `빌드 계정 aidul-build@…(Compute Engine 기본 계정 아님)` → 빌드 로그 → `SUCCESS` · `다음: … deploy`. 처음 한 번은 `빌드 전용 계정 준비` · `퍼지기를 120초 기다립니다` 가 먼저 나옴. 콘솔 → Cloud Build → 기록의 서비스 계정이 `aidul-build` | |
| 11-1 | 이미지 기록(2026-12-17) | `cat deploy/gcp/.last_image` | 첫 줄 이미지 주소, 둘째 줄 `start-contract=3`(2 이하면 예전 이미지 → 11 다시) | |
| 12 | 배포 | `./deploy/gcp/deploy.sh deploy` | `배포 프로필 demo: …워커 1개` · `외부 키: OPENAI_API_KEY 없음 …`(키를 안 넣었다면 정상) · `/health` 200(12-18 오후 — `/healthz` 는 Cloud Run 예약 경로라 404) · `/docs` 404. 실패하면 화면의 `리비전 … 의 최근 로그`·`원인 안내:` 를 아래 '막힌 곳 기록'에 옮김 | |
| 12-1 | 시작 로그(선택) | `./deploy/gcp/deploy.sh logs` | `Application startup complete` 가 보이고 `원인 안내:` 없음 | |
| 13 | 데모 계정 | `./deploy/gcp/deploy.sh demo-accounts` | 입력(화면에 안 보임) 뒤 ○ demo ○ demo1 ○ demo2 ○ demo3 | |
| 12-2 | 나가는 IP(2026-12-17 오후) | `./deploy/gcp/deploy.sh egress` | (12-18 오후) `0/6 지금 서비스 확인` `/health: status=ok …` → 1/6~6/6 → `/health: status=ok · store=mysql · session_store=redis` → `완료: 나가는 IP = …(서울)`. '되돌렸어요'면 RUN_GUIDE §9 | |
| 13-1 | 웹크롤러 수집 작업(2026-12-17) | `./deploy/gcp/deploy.sh crawler` | 빌드 → `Cloud Run Job 배포` → `Cloud Scheduler 만들기` → `지금 한 번 실행` 성공 → `웹 서비스에 수집 작업 이름 연결`(10~15분) | |
| 13-2 | 연동 상태(2026-12-17, 오후 갱신) | 브라우저: ops 로그인 → 「연동 상태」 → 연동 점검하기 | Celery ○(워커 1개 이상) · MCP ○(도구 12개·FastAPI 왕복) · 웹크롤러 ○(수집 작업 줄) · 키를 넣은 Open API 줄 '응답'(시간 초과면 12-2 를 했는지, 했다면 화면 안내의 IP 등록 요청). 배포 직후 Celery '워커 응답 없음'이면 1분 뒤 다시 | |
| 13-3 | 웹크롤러 자동 수집(2026-12-18) | `./deploy/gcp/deploy.sh crawler` → `PROJECT_ID=aidul-agent ./deploy/gcp/crawler_job.sh status` | '지금 한 번'이 작품 찾기 done(대기열 N쪽) · 「웹크롤러」 하루 검색 API 호출 > 0 · 다음 날 「연동 상태」 '마지막 자동 확인' ○(쉼이면 이유) · `status` 끝에 시각(한국)·할 일·결과 | |
| 13-4 | 수집 이미지·나가는 길(2026-12-18 오후) | `./deploy/gcp/deploy.sh egress` → `./deploy/gcp/deploy.sh crawler` → 실패하면 `PROJECT_ID=aidul-agent ./deploy/gcp/crawler_job.sh logs` | egress 가 `crawler` 보다 먼저. 빌드 끝 `○ 수집 이미지 점검 통과` · Job 배포 줄 `나가는 IP: 고정 IP(…)` · '지금 한 번' 성공 · `doctor` 나가는 IP `○ … 서비스도 고정 IP` · 「연동 상태」 공공데이터포털·KOSIS·생활법령·열린국회정보 '응답' | |
| 14 | 상태 | `./deploy/gcp/deploy.sh status` | 주소·리비전·`배포 프로필: demo`·`/health`(JSON) | |
| 15 | 팀원 로그인 | 팀원 3명이 각자 브라우저로 | 3/3 로그인([팀원 데모 계정 안내](TEAM_ACCOUNT_HANDOVER_TEMPLATE.md), 비밀번호는 따로 전달) | |

## 4. 발표·마무리

| # | 확인 | 명령 | 기대 결과 | ○/× |
|---|---|---|---|---|
| 16 | 발표 전날 | `PROFILE=prod ./deploy/gcp/deploy.sh scale` | `배포 프로필: prod`(첫 접속도 바로 응답) | |
| 17 | 발표 뒤 | `PROFILE=demo ./deploy/gcp/deploy.sh scale` | `배포 프로필: demo` | |
| 18 | 시연 종료 | `DEMO_ACCOUNTS=none ./deploy/gcp/deploy.sh demo-accounts` | `verify-login` 전부 꺼짐 | |
| 19 | 자원 정리(프로젝트 끝) | RUN_GUIDE §5.3 목록 | 콘솔에서 Cloud SQL·Memorystore·VPC 커넥터·서비스·버킷 2개(`-aidul-reports`·`-aidul-build`)·서비스 계정 2개(`aidul-run`·`aidul-build`) 삭제 확인 | |

## 5. 막힌 곳 기록

| 단계 # | 화면 메시지(비밀값 지우고) | 원인 | 조치 | 문서·시험에 반영? |
|---|---|---|---|---|
| | | | | |
