# 데모 계정과 Cloud Run 로그인 — 설계·운영(2026-12-15)

> 범위: 로그인 데모 계정과 그 계정이 GCP Cloud Run 에서 로그인되게 하는 배포만 바꿨습니다. 오늘의 문장·무슨 그림일까?·웹크롤러·공공 데이터·Redis+Celery 작업 경로는 그대로입니다.

## 1. 한눈에

| 아이디 | 비밀번호 | 쓰는 사람(권장) |
|---|---|---|
| `demo` | `0000` | 발표·시연하는 사람 |
| `demo1` | `0000` | 팀원 1 |
| `demo2` | `0000` | 팀원 2 |
| `demo3` | `0000` | 팀원 3 |

- 예전 `demo / demo-pass-1234` 는 더 이상 로그인되지 않습니다(테스트 코드 안의 가짜 값만 남아 있음).
- 계정 목록·비밀번호의 **원본은 설정**입니다. 로컬은 `backend/.env`, 운영(GCP)은 Secret Manager `aidul-demo-accounts` 에 있습니다. 코드·Docker 이미지·저장소에는 비밀번호가 없습니다.
- 서버가 켜질 때 설정을 `users` 표에 맞춥니다. 설정에서 뺀 계정은 꺼지고, 다시 넣으면 켜집니다.

## 2. 왜 지금은 운영에서 로그인이 안 되나 — 원인과 개선

| 지금(요청 전) | 그대로 두면 | 개선(구현) | 근거 |
|---|---|---|---|
| `deploy.sh` 가 `DEMO_PASSWORD=` 로 **비워서** 배포 | 운영 DB 에 계정이 하나도 없음 → 팀원 누구도 로그인 불가 | 계정을 Secret Manager `aidul-demo-accounts` 에 넣고 Cloud Run 에 연결 | 이번 문제의 직접 원인 |
| 비밀번호를 `--set-env-vars` 로 넘기는 방법 | Cloud Run 설정 화면에 평문으로 보임 | `--set-secrets`(Secret Manager)만 사용 | Part 4 12.4 '환경변수 vs Secret Manager', 시큐어코딩 '하드코드된 중요정보' |
| 계정 하나(demo)를 여럿이 같이 씀 | 한 명이 5번 틀리면 **모두** 10분 잠김(계정 잠금은 계정 단위) | 사람마다 계정(demo1~3), 한 명이 잠겨도 다른 사람은 로그인 | 요청 + 시험으로 확인 |
| `:latest` 로 시크릿 연결 | 환경 변수 시크릿은 **인스턴스가 켜질 때** 읽혀 인스턴스마다 다른 값을 가질 수 있음 | 시크릿 **버전 번호를 고정**하고, 계정을 바꿀 때마다 새 리비전 | Google Cloud 문서: 환경 변수는 인스턴스 시작 때 해석 → 특정 버전 고정 권장 |
| 서버가 켜질 때마다 계정 덮어쓰기 | 배포 중 옛 리비전 인스턴스가 늦게 켜지면 **옛 목록으로 새 계정을 끔** | `account_sync_state` 에 세대(시크릿 버전 번호)를 두고 MySQL `GET_LOCK` 안에서 **더 새 세대만** 반영 | 로컬에서 옛·새 리비전 동시 실행으로 재현·확인(§7) |
| `0000` 은 약한 비밀번호 | 공개 주소(`--allow-unauthenticated`)라 주소를 아는 누구나 로그인 가능 | 운영은 기본 **거부**, `DEMO_ALLOW_WEAK_PASSWORD=true` 로 명시할 때만 허용 + **사용 기한**(기본 30일) + 데모 역할(「연동 상태」 등 운영 정보 없음) + 켜질 때 경고 로그 | 시큐어코딩 '취약한 패스워드 허용'(조합 규칙 검증). 요청이 0000 이라 '예외를 명시적으로 남기는' 방식 |
| 로그인 속도 제한이 `X-Forwarded-For` **왼쪽 값** 기준 | 공격자가 그 값을 바꿔 보내면 IP 당 제한을 우회 | Cloud Run 이 맨 오른쪽에 붙이는 실제 접속 IP 사용(`TRUSTED_PROXY_HOPS=1`) | 시큐어코딩 '보안기능 결정에 사용되는 부적절한 입력값', 시험으로 확인(§7) |
| 로그인 IP 당 5/분 | 같은 사무실(같은 공인 IP) 팀원 6명이 1분 안에 로그인하면 6번째는 429 | 운영 10/분(`RATE_LIMIT_LOGIN`), 무차별 대입은 계정 잠금(5번 실패 → 10분)이 먼저 막음 | 실제 사용 모습 |
| 배포 성공(`/health` 200 — 12-18 오후, 예전 `/healthz`) = 끝 | 계정이 안 붙었거나 기한이 지나도 팀원이 열어 봐야 앎 | 배포·계정 변경 뒤 **계정마다 실제 로그인 확인**(`verify_login.py`, 비밀번호는 출력하지 않음) | — |

> 더 안전한 방법(참고): 팀원이 모두 Google 계정을 쓴다면 Cloud Run 을 `--no-allow-unauthenticated` 로 두고 IAP(Identity-Aware Proxy)로 팀원만 들어오게 할 수 있습니다. 설정이 더 필요해서 이번에는 요청대로 '데모 계정 + 기한' 방식으로 구현했습니다.

## 3. 구조

```mermaid
flowchart LR
  subgraph Source["계정 원본(비밀번호 있음)"]
    ENV["로컬: backend/.env<br/>DEMO_USERNAME·DEMO_PASSWORD<br/>DEMO_ACCOUNTS"]
    SM["운영: Secret Manager<br/>aidul-demo-accounts(버전 N)"]
  end
  DEP["deploy.sh demo-accounts<br/>새 버전 → 버전 N 고정 새 리비전"] --> SM
  SM -->|"--set-secrets DEMO_ACCOUNTS=…:N<br/>DEMO_ACCOUNTS_VERSION=N"| CR["Cloud Run 인스턴스 1~10개"]
  ENV --> LOCAL["로컬 uvicorn / Compose"]
  CR --> PROV
  LOCAL --> PROV
  PROV["DemoAccountProvisioner.sync()<br/>읽기 → 비밀번호 규칙 → 잠금·세대 확인<br/>→ 만들기·변경·켜기 → 빠진 계정 끄기 → 기록"]
  PROV -->|"GET_LOCK · 세대 N 이상만"| DB[("MySQL<br/>users(role=demo)<br/>account_sync_state")]
  LOGIN["POST /api/v1/auth/token<br/>잠김 → 비밀번호·사용 여부 → 사용 기한 → JWT"] --> DB
  VL["verify_login.py<br/>계정마다 로그인 → /me"] --> LOGIN
```

### 3.1 시퀀스 — 계정 넣기·바꾸기(운영)

```mermaid
sequenceDiagram
  autonumber
  actor O as 담당자
  participant D as deploy.sh demo-accounts
  participant SM as Secret Manager
  participant CR as Cloud Run(새 리비전)
  participant P as 계정 동기화(인스턴스마다)
  participant DB as Cloud SQL(MySQL)
  participant V as verify_login.py

  O->>D: DEMO_ACCOUNTS 입력(화면에 안 보임) · 사용 기한(기본 30일)
  D->>D: 형식 검사(틀리면 아무것도 바꾸지 않음) · 약한 비밀번호 개수 경고
  D->>SM: versions add → 버전 N
  D->>CR: services update --update-secrets DEMO_ACCOUNTS=…:N, DEMO_ACCOUNTS_VERSION=N …
  CR->>P: 인스턴스가 켜질 때(1~10개 동시)
  P->>DB: GET_LOCK('aidul_account_sync')
  alt DB 세대 ≤ N
    P->>DB: users 만들기·비밀번호 변경·켜기 / 빠진 demo 계정 끄기
    P->>DB: account_sync_state(세대 N, 아이디 지문, 기한, 리비전)
  else DB 세대 > N(배포 중 옛 리비전이 늦게 켜짐)
    P-->>P: 아무것도 바꾸지 않음(로그 경고)
  end
  P->>DB: RELEASE_LOCK
  D->>V: 시크릿 버전 N 값을 표준 입력으로
  V->>CR: 계정마다 POST /auth/token → GET /auth/me
  V-->>O: ○ demo ○ demo1 ○ demo2 ○ demo3 (비밀번호·토큰 출력 없음)
```

### 3.2 시퀀스 — 팀원 로그인(Cloud Run)

```mermaid
sequenceDiagram
  autonumber
  actor T as 팀원(demo2)
  participant G as Google 프런트엔드
  participant A as FastAPI(아무 인스턴스)
  participant L as SlowAPI(Redis)
  participant DB as MySQL users

  T->>G: https://…run.app 로그인(demo2 / 0000)
  G->>A: X-Forwarded-For: <사용자가 보낸 값>, <실제 접속 IP>
  A->>L: 키 = ip:<맨 오른쪽 실제 IP>(TRUSTED_PROXY_HOPS=1), 운영 10/분
  A->>DB: get_user(demo2)
  alt 잠김(5번 실패 → 10분)
    A-->>T: 423 "잠시 잠겼어요"(demo1·demo3 는 영향 없음)
  else 비밀번호 틀림·꺼진 계정
    A->>DB: 실패 +1
    A-->>T: 401
  else 맞음 + 데모 사용 기한 지남
    A-->>T: 403 "데모 계정 사용 기간이 끝났어요"
  else 맞음
    A->>DB: 실패 0
    A-->>T: JWT(60분) — 화면이 /auth/me 로 확인
  end
  Note over A: 로그: 결과·데모 아이디·IP 해시 8자만(비밀번호·토큰 없음)
```

## 4. 설정

| 변수 | 로컬 `.env`(예시) | 운영(Cloud Run) | 설명 |
|---|---|---|---|
| `DEMO_USERNAME` / `DEMO_PASSWORD` | `demo` / `0000` | `DEMO_PASSWORD=`(비움) | 예전 방식(계정 하나). 계속 읽음 |
| `DEMO_ACCOUNTS` | `demo1:0000,demo2:0000,demo3:0000` | Secret Manager `aidul-demo-accounts:N`(예: `demo:0000,demo1:0000,demo2:0000,demo3:0000`) | `아이디:비밀번호` 콤마·줄바꿈 구분. 같은 아이디면 이쪽이 우선. `none` = 계정 없음 |
| `DEMO_ACCOUNTS_VERSION` | (없음 = 0) | `N`(deploy.sh 가 시크릿 버전과 같게) | 더 새 설정만 DB 에 반영 |
| `DEMO_ALLOW_WEAK_PASSWORD` | `true` | `true`(deploy.sh 첫 배포 기본, 이후 이어받음) | 비우면 개발·테스트 허용, 운영 거부 |
| `DEMO_ACCOUNTS_EXPIRE_AT` | (비움 = 기한 없음) | 첫 배포 +30일, `none` = 기한 없음 | 그날 한국 시각 23:59:59 까지. 형식이 틀리면 데모 로그인 거부(서버는 뜸) |
| `TRUSTED_PROXY_HOPS` | `0` | `1` | 로그인 속도 제한용 실제 접속 IP |
| `RATE_LIMIT_LOGIN` | `5/minute` | `10/minute` | IP 당 로그인 시도 |
| `OPS_USERNAMES` | (비움) 또는 `ops` | (비움, 이어받음) 또는 `ops` | 운영 모드에서 운영 정보 탭(「연동 상태」·「웹크롤러」·「공공 데이터」)을 볼 계정. **0000 같은 약한 비밀번호 계정은 넣지 마세요**(켜질 때 오류 로그). 강한 비밀번호 전용 계정(`ops`)은 됩니다 — 2026-12-15 오후 |

## 5. 운영 절차(바로 쓰기)

### 5.1 처음 한 번 — 운영에 계정 넣기

**Ubuntu(WSL) 터미널**에서 실행합니다. 윈도의 Google Cloud SDK Shell·명령 프롬프트·PowerShell 에서는 `export`·`./deploy/…sh` 가 실행되지 않습니다(2026-12-15 저녁). Ubuntu 에 gcloud 가 없으면 먼저 `./deploy/gcp/deploy.sh install-gcloud` → `gcloud auth login`([RUN_GUIDE §5.1](RUN_GUIDE.md#51-처음-한-번--ubuntu-에-gcloud-설치로그인)).

```bash
export PROJECT_ID=aidul-agent                      # 내 프로젝트 ID(이름 아님) — gcloud projects list 의 PROJECT_ID 열
./deploy/gcp/deploy.sh doctor                      # 실행 위치·gcloud·프로젝트 ID·결제·API 점검(아무것도 바꾸지 않음) — 처음엔 '다음: setup'
./deploy/gcp/deploy.sh setup                       # (처음 한 번) API 켜기·DB·Redis·비밀값 — 10~20분
./deploy/gcp/deploy.sh build                       # (코드가 바뀐 뒤 한 번) 빌드 전용 계정으로 — 처음이면 계정을 만들고 2분 더 걸림
./deploy/gcp/deploy.sh deploy                      # 시크릿이 없으면 '계정 없음(none)'으로 만들고 배포 → "데모 계정이 아직 없어요" 안내
./deploy/gcp/deploy.sh demo-accounts               # 입력: demo:0000,demo1:0000,demo2:0000,demo3:0000 (화면에 안 보임)
#   사용 기한(YYYY-MM-DD, 'none'=기한 없음) [30일 뒤]: Enter
#   → 새 리비전 → ○ demo ○ demo1 ○ demo2 ○ demo3
```

`CORS_ORIGINS` 는 정하지 않습니다(기본 `…run.app` 주소, 서울 리전은 Cloud Run 도메인 매핑 미지원 — [RUN_GUIDE §5.4](RUN_GUIDE.md#54-직접-도메인예-test-aidul-agentcokr을-쓰려면)). 처음 배포는 쓸 때만 과금되는 `demo` 프로필(0~3대)이라 한동안 아무도 안 쓰다 처음 로그인하면 수십 초 걸릴 수 있습니다 — 발표 전에는 `PROFILE=prod ./deploy/gcp/deploy.sh scale`.

비대화형(스크립트·CI)으로는 `DEMO_ACCOUNTS='demo:0000,…' DEMO_ACCOUNTS_EXPIRE_AT=2027-01-31 ./deploy/gcp/deploy.sh demo-accounts < /dev/null`. 이 경우 비밀번호가 셸 기록에 남을 수 있으니 `history -d` 로 지우거나 대화형을 쓰세요.

### 5.2 자주 하는 일

| 하고 싶은 일 | 명령 | 결과 |
|---|---|---|
| 팀원 추가(demo4) | `deploy.sh demo-accounts` 에 전체 목록 다시 입력(`…,demo4:0000`) | 새 리비전, demo4 생성, 나머지 그대로 |
| 팀원 빼기(demo3) | 목록에서 빼고 `demo-accounts` | demo3 꺼짐(기록은 남음). 다시 넣으면 켜짐 |
| 비밀번호 바꾸기 | 바뀐 목록으로 `demo-accounts` | 해시 새로 만들고 잠김도 풂 |
| 기간 연장 | `DEMO_ACCOUNTS_EXPIRE_AT=2027-03-31 ./deploy/gcp/deploy.sh demo-expiry` | 새 리비전, 로그인 확인 |
| 지금 되는지만 확인 | `./deploy/gcp/deploy.sh verify-login` | 계정마다 ○/× |
| 모두 끄기 | `DEMO_ACCOUNTS=none ./deploy/gcp/deploy.sh demo-accounts` | demo 역할 계정 모두 꺼짐 |
| 잠긴 계정 바로 풀기 | 같은 목록으로 `demo-accounts` 를 다시 하면 비밀번호가 그대로라 풀리지 않음 → 10분 기다리거나, 그 계정을 뺐다가 다시 넣기 | |
| 로컬에서 확인 | 서버 켠 뒤 `make login-check PY=python` | `.env` 계정마다 ○/× |
| 운영 정보 탭 계정 주기(로컬 Compose) | `./deploy/local/compose.sh ops-account` → `./deploy/local/compose.sh up` | `.env` 백업 → `DEMO_ACCOUNTS` 에 `ops:<무작위 20자>`, `OPS_USERNAMES=ops`(0000 계정은 뺌). 비밀번호는 `.env` 에서 확인 |
| 운영 정보 탭 계정 주기(GCP) | 목록에 `ops:<무작위>`(만들기: `python3 -c "import secrets;print(secrets.token_urlsafe(15))"`)를 넣고 `OPS_USERNAMES=ops ./deploy/gcp/deploy.sh demo-accounts` | 새 리비전, `status` 에 '운영 탭 계정: ops'. 0000 계정을 넣으면 실행 중 ⚠ 경고 |

### 5.3 배포 전에 내 PC 에서 먼저(Docker Compose 운영 모드, 2026-12-15)

Cloud Run 과 같은 이미지·`ENV=production` 으로 내 PC 에서 4계정 로그인을 먼저 확인합니다. 운영 모드라 약한 비밀번호(0000)는 `.env` 의 `DEMO_ALLOW_WEAK_PASSWORD=true` 가 있어야 만들어집니다(`.env.example` 에 들어 있음).

```bash
cp backend/.env.example backend/.env
export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호>
./deploy/local/compose.sh fix     # 줄 끝 주석 정리·JWT_SECRET·API_KEYS 무작위(운영 모드는 예시 키를 거부)
./deploy/local/compose.sh up      # → ○ demo ○ demo1 ○ demo2 ○ demo3
```

사전 점검(`check`)이 데모 계정에 대해 미리 알려 주는 것: 로그인 가능한 계정 수(D00), 운영 모드에서 약한 비밀번호가 거부될지(D02), 사용 기한 형식·지남(D03), 0000 계정이 `OPS_USERNAMES`(운영 정보 탭)에 있는지(D04 — 강한 비밀번호 계정이면 ○), `OPS_USERNAMES` 에 없는 아이디(D05). 명령은 한 줄에 하나씩 실행하세요(`a | b` 는 셸 파이프). 기록 양식: [배포 전 리허설 기록](templates/PRE_DEPLOY_REHEARSAL_TEMPLATE.md).

### 5.4 팀원에게 알리기

[팀원 데모 계정 안내](templates/TEAM_ACCOUNT_HANDOVER_TEMPLATE.md) 양식을 씁니다. **주소와 아이디는 문서로, 비밀번호는 다른 채널(메신저 1:1)로** 따로 보냅니다. 배포 직후에는 [배포 뒤 로그인 확인 기록](templates/DEPLOY_LOGIN_CHECK_TEMPLATE.md)에 `verify-login` 결과를 붙입니다.

## 6. 문제 해결(`verify-login` 결과별)

| 결과 | 원인 | 조치 |
|---|---|---|
| × 401(모든 계정) | 시크릿이 연결되지 않음 / 운영에서 약한 비밀번호 거부(`DEMO_ALLOW_WEAK_PASSWORD` 비어 있음) | Cloud Logging 에서 "약한 비밀번호라 데모 계정을 만들지 않았어요" 확인 → `demo-accounts` 다시(허용 true) |
| × 401(한 계정) | 목록에서 빠짐·비밀번호 다름 | `verify-login` 은 배포에 연결된 시크릿 버전으로 확인 — 목록 다시 확인 |
| × 403 "기간이 끝났어요" | 사용 기한 지남 | `demo-expiry` 로 연장 |
| × 423 | 5번 틀려 10분 잠김 | 10분 기다리기(다른 계정은 영향 없음) |
| × 429(재시도 뒤에도) | 같은 IP 에서 1분에 10번 넘게 로그인 | 1분 뒤 다시, 사무실 인원이 많으면 `RATE_LIMIT_LOGIN` 상향 |
| 로그 "동기화 건너뜀(NEWER_IN_DB:N)" | 배포 중 옛 리비전 인스턴스 — 정상 | 없음(로그인은 DB 상태를 따름) |
| 로그 "동기화 건너뜀(LOCK_TIMEOUT)" | 다른 인스턴스가 10초 넘게 동기화 중 | 보통 그 인스턴스가 끝냄. 계속되면 `SELECT IS_USED_LOCK('aidul_account_sync')` |
| 로그 "약한 비밀번호 데모 계정 … OPS_USERNAMES 에도 있어요" | 0000 계정에 운영 정보 탭 권한 | 강한 비밀번호 `ops` 계정을 따로 만들고 `OPS_USERNAMES=ops`(위 §5.2). 강한 비밀번호 계정이면 오류가 아니라 정보 로그 |
| `doctor` 가 `○ 결제 계정 연결` 뒤 멈춤(2026-12-16) | 예전 `deploy.sh` 가 꺼진 API(Secret Manager)에 대한 gcloud 의 숨은 질문 'API 를 켤까요? (y/N)' 를 기다림 | 이 패치로 바꾸면 1초 안에 끝나고 '다음: setup' 안내([RUN_GUIDE §9](RUN_GUIDE.md#9-자주-겪는-문제)) |
| `build` 가 `403 … -compute@developer.gserviceaccount.com does not have storage.objects.get access`(2026-12-16 오후) | 예전 `deploy.sh` 가 빌드 계정을 지정하지 않아 Compute Engine 기본 계정으로 빌드 — 새 프로젝트에서는 그 계정이 소스 버킷을 못 읽음 | 이 패치로 바꾸고 `build` 다시(빌드 전용 계정 `aidul-build`, [RUN_GUIDE §9](RUN_GUIDE.md#9-자주-겪는-문제)). 데모 계정과는 무관 |
| `verify-login` 이 오래 걸린 뒤 ○ | `demo` 프로필(0대)에서 서버가 켜지는 중 — 첫 `/health` 를 최대 120초 기다림 | 정상(2026-12-15 저녁) |
| `/health` 실패 | 배포 자체 문제 | 기존 런북(RUN_GUIDE §9) |
| (2026-12-18 오후) `서비스 … /healthz → 404` 인데 계정은 모두 ○ | 로그인 문제 아님 — Cloud Run 이 `/healthz` 같은 z 로 끝나는 일부 경로를 예약(앱에 닿지 않음). 이 패치 전 이미지 | 새 `verify_login.py` 는 `/health` 먼저(없으면 `/healthz`). `build` → `deploy` 뒤 `/health → 200` |
| (2026-12-17) ops 로 로그인했는데 「연동 상태」 Celery·MCP·웹크롤러·키 3개가 '사용 안 함·문제 있음' | 로그인·권한 문제가 아님 — 운영 서버는 `.env` 를 읽지 않아 그 설정이 운영에 없었음 | `./deploy/gcp/deploy.sh keys` → `build` → `deploy` → `crawler`([RUN_GUIDE §9](RUN_GUIDE.md#9-자주-겪는-문제)). `deploy` 는 데모 계정 시크릿 버전·`OPS_USERNAMES` 를 그대로 이어받음 |
| (2026-12-17 오후) ops 로그인은 되는데 「연동 상태」 MCP·공공 Open API 만 문제 | 로그인·권한 문제가 아님 — `API_KEYS` 시크릿 끝 줄바꿈, 운영 서버의 나가는 IP | `./deploy/gcp/deploy.sh deploy` → `./deploy/gcp/deploy.sh egress`([RUN_GUIDE §9](RUN_GUIDE.md#9-자주-겪는-문제)). 데모 계정 시크릿·`OPS_USERNAMES` 는 그대로 |
| (2026-12-18) ops 로그인·「연동 상태」 모두 정상인데 「웹크롤러 수집 조회」가 00:10 뒤로 멈춘 것처럼 보임 | 로그인·권한 문제가 아님 — 수집 스케줄러가 작품 찾기 기준(검토 대기 문장 500건) 때문에 밤새 쉼 | `./deploy/gcp/deploy.sh build` → `deploy` → `crawler`([CRAWLER_AUTOMATION §16](CRAWLER_AUTOMATION.md#16-작품-찾기가-밤새-쉰-문제--기아-상태job-디스크마지막-자동-확인2026-12-18-개선)). 데모 계정 시크릿·`OPS_USERNAMES` 는 그대로 |
| (2026-12-18 오후) ops 로그인·「연동 상태」는 열리는데 공공데이터포털·KOSIS·생활법령·열린국회정보 시간 초과 + 웹크롤러 '작품 찾기 종료 코드 1' | 로그인·권한 문제 아님 — `egress` 가 Cloud Run 예약 주소(`/healthz`)로 확인해 늘 되돌림, 수집 이미지에 라이브러리 없음 | `./deploy/gcp/deploy.sh build` → `deploy` → `egress` → `crawler`([사고 보고](incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md)). 데모 계정 시크릿·`OPS_USERNAMES` 는 그대로 |
| (Compose) 4계정 모두 401 | 운영 모드인데 `DEMO_ALLOW_WEAK_PASSWORD` 가 비어 0000 거부 | `compose.sh check` 의 D02 → `.env` 에 `DEMO_ALLOW_WEAK_PASSWORD=true` |
| (Compose) API 가 켜지지 않음(`Errno 2`·`1045`·`JWT_SECRET`) | `.env` 줄 끝 주석·MySQL 비밀번호 두 곳·예시 JWT 키(2026-12-15) | `compose.sh fix` → `up`([사고 보고](incidents/2026-12-15_compose_mysql_socket.md)) |
| (2026-12-16 저녁) `deploy` 가 `failed to start and listen on the port … PORT=8080` 으로 끝나 로그인 확인까지 가지 못함 | 계정 문제가 아니라 앱이 켜지지 못함(외부 키 자리표시 `unset`·워커 2개 메모리) — 화면의 '원인 안내' 참고 | `./deploy/gcp/deploy.sh build` 한 번 다시 → `deploy` → `demo-accounts`(`demo:0000,demo1:0000,demo2:0000,demo3:0000`) → ○ 4개. 원인 다시 보기: `./deploy/gcp/deploy.sh logs` |

## 7. 확인한 것(작업 환경)

| 시험 | 방법 | 결과 |
|---|---|---|
| 요청한 4계정 로그인 | pytest(앱 + 메모리 저장소), 계정마다 `/auth/token` → `/auth/me` | 4/4 성공, 예전 `demo-pass-1234` 는 401 |
| 운영 비슷한 2개 인스턴스 동시 시작 | `ENV=production` + MySQL + `--proxy-headers` 로 uvicorn 2개를 동시에 | 하나가 계정 4개 생성, 다른 하나는 잠금 뒤 '그대로' — 중복·충돌 없음 |
| 배포 중 옛 리비전 | 세대 4(demo3 빼고 demo4 추가) 뒤 세대 3 인스턴스 시작 | 옛 인스턴스는 건너뜀, demo3 꺼짐 유지, demo4 는 옛 인스턴스에서도 로그인 성공 |
| 운영 약한 비밀번호 거부 | `DEMO_ALLOW_WEAK_PASSWORD=false` | 0000 계정 거부·꺼짐, 강한 비밀번호 계정만 로그인 |
| 사용 기한 | 지난 날짜 | 맞는 비밀번호 → 403 안내, 틀린 비밀번호 → 401(기한 노출 없음) |
| `X-Forwarded-For` 위조 | 왼쪽 값을 매번 바꿔 7번 시도(오른쪽 실제 IP 고정) | 6번째부터 429(우회 안 됨), 다른 실제 IP 는 200 |
| 한 명이 잠겨도 | demo1 5번 실패 | demo1 423, demo2 200 |
| `deploy.sh` 흐름 | 가짜 `gcloud`(호출 기록·응답 흉내)로 `demo-accounts`·`deploy`·`demo-expiry`·형식 오류 | 시크릿 버전 고정·설정 이어받기·로그인 확인 동작, 비밀번호가 gcloud 명령줄에 0번 등장 |
| MySQL | `tests/test_demo_accounts_mysql.py` | 만들기·끄기·세대 보호·잠금 해제·`GET_LOCK` 배타 4/4 |
| (2026-12-15 오후) Docker Compose 운영 모드 | 사용자 로그와 같은 `.env`(주석이 값)·같은 환경 변수 순서로 API 기동 → 같은 오류 재현, 고친 뒤 API·Celery 워커 기동 | 재현 2건(`Errno 2`, `1045`) → 고친 뒤 4/4 로그인, Celery 카드 작업 성공 |
| (2026-12-15 16시) 운영 정보 탭 계정 | 운영 모드 동기화 로그·사전 점검·`ops-account`·가짜 gcloud `demo-accounts` | 0000 계정 + `OPS_USERNAMES` → 오류 로그·D04 경고·⚠, 강한 `ops` 계정 → 정보 로그·D04 ○, 비밀번호는 화면·gcloud 호출 기록에 0번 |
| (2026-12-15 저녁) 배포 스크립트 | `tests/test_deploy_gcp.py`(가짜 gcloud·sudo·curl) + 운영 모드 API 에 가짜 gcloud 로 build → deploy → demo-accounts → status → scale | 입력 실수·윈도용 gcloud 는 gcloud 호출 0번으로 멈춤, 처음 배포 demo(0~3대)·scale prod, 4/4 로그인, 비밀번호는 gcloud 호출 기록에 0번, 18초 걸리는 첫 `/healthz` 도 기다림 |
| `X-Forwarded-For` 위조(Compose) | 바깥 주소에서 왼쪽 값을 바꿔 7번 | 새 설정(`FORWARDED_ALLOW_IPS=127.0.0.1`) 6번째부터 429, 예전 설정(`*`)은 7번 모두 통과 |

**실제 GCP 에는 배포하지 못했습니다.** 작업 환경에서는 GCP 에 접속할 수 없어, 위처럼 같은 코드·같은 명령 순서를 로컬 MySQL 과 가짜 `gcloud` 로 확인했습니다. 스테이징에서 §5.1 을 그대로 실행하고 결과를 [배포 뒤 로그인 확인 기록](templates/DEPLOY_LOGIN_CHECK_TEMPLATE.md)에 남겨 주세요.

## 8. 한계

1. `0000` 은 누구나 짐작할 수 있습니다. 운영 주소를 저장소·공개 문서에 적지 말고, 시연이 끝나면 `DEMO_ACCOUNTS=none` 으로 끄거나 기한을 짧게 두세요.
2. 계정 잠금은 계정 단위라, 아이디를 아는 누군가가 일부러 5번 틀려 그 계정을 10분 잠글 수 있습니다(다른 팀원 계정은 영향 없음).
3. 이미 받은 JWT 는 기한·계정 끄기 뒤에도 만료(60분)까지 쓸 수 있습니다.
4. Cloud Build 의 로그인 확인 단계는 Cloud Build 서비스 계정에 `aidul-demo-accounts` 읽기 권한이 있어야 하고, 실패해도 빌드는 성공으로 둡니다(`allowFailure`).
