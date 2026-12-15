# 사고 보고 — Docker Compose(운영 모드) 기동 실패: MySQL 소켓·비밀번호 설정 (2026-12-15)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(설정 양식·배포 도구) 관점으로 씁니다.

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — 로컬 리허설이 뜨지 않음. 운영(Cloud Run)·사용자 데이터 영향 없음. 단, 같은 설정으로 운영 모드를 띄웠다면 JWT 예시 키(보안 2등급 위험)가 쓰였을 것 |
| 발견 | 프로젝트 리더가 WSL Ubuntu 에서 RUN_GUIDE §4 명령 실행 중 |
| 영향 범위 | `cp backend/.env.example backend/.env` 로 새로 만든 `.env` 로 Docker Compose 를 띄우는 모든 사람. 로컬 uvicorn(개발 모드)은 MySQL 실패 시 메모리 저장소로 조용히 넘어가 드러나지 않았음 |

## 타임라인(KST)

| 시각 | 일 |
|---|---|
| 14:09 | `export MYSQL_PASSWORD=0000 …` → `docker compose up --build` — 이미지 빌드 156초 뒤 api 기동 |
| 14:09 | `MySQL 초기화 실패 … Can't connect to MySQL server on 'localhost' ([Errno 2] No such file or directory)` → `RuntimeError: 운영 환경에서 MySQL 연결은 필수입니다` → api 종료(worker·mysql·redis 는 정상) |
| 14:28 | 로그 공유, 분석 시작 |
| 14:39 | 작업 환경에서 Compose 와 같은 환경 변수(Dockerfile ENV → env_file → environment)로 API 를 띄워 **같은 오류 재현** |
| 14:40 | 소켓만 고치면 `1045 Access denied` 가 다음에 나는 것도 재현 |
| 14:45~15:00 | 수정(.env.example·docker-compose.yml·Dockerfile·config.py·deploy/local) → 운영 모드로 API·Celery 워커 기동, 데모 계정 4개 로그인, 카드 작업(Celery) 성공 |

## 원인

**기술 원인 1 — 주석이 값이 됨.** `.env.example` 에 `MYSQL_UNIX_SOCKET=              # Cloud SQL: /cloudsql/…` 처럼 값이 빈 줄 뒤에 주석을 달았습니다. Docker Compose(compose-go `dotenv/parser.go`)와 python-dotenv 는 둘 다 `=` 뒤 공백을 **먼저 지운 다음** `" #"`(공백+#)만 주석으로 봅니다. 공백이 이미 지워져 `#` 가 맨 앞에 오므로 `# Cloud SQL: …` 전체가 값이 됩니다. 앱은 소켓 값이 있으면 TCP 대신 유닉스 소켓으로 접속하므로(PyMySQL 이 이때 host 를 'localhost' 로 표시) 없는 파일을 찾다 실패했습니다. 같은 줄이 8개였습니다(`OPS_USERNAMES`·`TOPIC_CLASSIFIER_PATH`·`EASYLAW_API_KEY`·`NL_CERT_KEY`·`ASSEMBLY_API_KEY`·`PUBLIC_DATA_DAILY_LIMITS`·`AIDUL_MCP_ACCESS_TOKENS` 포함). 특히 MCP 접속 토큰은 **공개된 주석 글자가 토큰**이 되는 보안 문제였습니다.

**기술 원인 2 — 비밀번호 두 곳.** mysql 서비스는 셸의 `MYSQL_PASSWORD` 로 계정을 만들고, api·worker 는 `env_file`(backend/.env)의 `MYSQL_PASSWORD=change-me` 를 받았습니다. 원인 1을 고쳐도 `1045` 로 다시 멈춥니다.

**기술 원인 3(잠재) — 운영 모드의 예시 비밀값.** 운영 검사는 `JWT_SECRET`·`API_KEYS` 가 '비어 있는지'만 봐서, 저장소에 공개된 `change-me…` 값으로도 켜졌습니다(누구나 토큰 위조 가능).

**절차 원인.** ① RUN_GUIDE §4 가 '값 채우기'만 적고 무엇을 어떻게 맞춰야 하는지 검사 수단이 없었음. ② Compose 명령이 GCP 배포 명령과 같은 문서 흐름에 있어 'GCP 배포'로 오해하기 쉬웠음. ③ 개발 모드는 MySQL 실패를 메모리 저장소로 감춰 문제가 늦게 드러남. ④ 빌드(2~3분) 뒤에야 실패를 알 수 있었음.

## 즉시 조치

`./deploy/local/compose.sh fix`(주석 줄 정리·JWT/API 키 무작위 생성, 백업 남김) → `./deploy/local/compose.sh up`.

## 후속(16:00) — 리허설은 성공, 안내문의 `|` 표기로 'command not found'

`compose.sh fix` → `up` → `up --mcp` 는 모두 성공했습니다(오류 0, 워커 pong, demo·demo1~3 로그인 4/4, MCP 컨테이너 healthy). 이어서 RUN_GUIDE §4.1 의 `./deploy/local/compose.sh status | logs | verify | down` 을 그대로 실행하자(셸에서 `|` 는 파이프) `logs`·`verify`·`down` 이 'command not found' 였고, 우분투 안내대로 무관한 외부 snap 앱 `logs` 가 설치·실행되어 GTK·GPU 오류가 났습니다.

- **원인(문서):** 표에서 '이 중 하나'를 뜻하려고 쓴 `|` 를 실행 예시 코드 블록에 넣음. 셸에서 `|` 는 파이프라 왼쪽 출력을 `logs` 라는 다른 프로그램으로 넘깁니다.
- **즉시 조치:** `sudo snap remove logs`, 명령은 한 줄에 하나.
- **재발 방지:** 실행 예시는 한 줄에 명령 하나(대안은 표·문장으로), `compose.sh` 가 여러 명령을 띄어 쓰기로 받음(`status verify`), `help` 로 목록, 문서에 명령을 `|` 로 이은 실행 예시가 다시 들어가면 테스트(`test_docs_have_no_pipe_between_subcommands`)가 실패, 코드 리뷰 체크리스트에 항목 추가.
- **같이 본 경고 D04:** 0000 계정이 `OPS_USERNAMES` 에 있어 운영 정보 탭이 0000 으로 열림 → `compose.sh ops-account`(강한 비밀번호 `ops` 계정 분리). 앱도 '약한 비밀번호 + 운영 탭'일 때만 오류 로그를 남기도록 다듬음.

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| `.env.example` 의 같은 줄 주석 8개를 윗줄로(값은 원래 뜻대로 빈 값), 맨 위에 주의 문구 | 리더 | 2026-12-15 완료 | `test_env_example_has_no_comment_values` |
| `docker-compose.yml`: api·worker 가 mysql 과 같은 셸 변수, `MYSQL_UNIX_SOCKET` 항상 빈 값, 포트 127.0.0.1, 워커 헬스체크 정리 | 리더 | 완료 | `test_compose_wiring` + Compose 와 같은 환경으로 기동·로그인 4/4·Celery 작업 |
| 운영 모드에서 예시·32자 미만 `JWT_SECRET` 거부 | 리더 | 완료 | `test_production_rejects_example_or_short_jwt` |
| 사전 점검(`deploy/local/env_check.py`) — 빌드 전에 줄 번호와 고치는 방법 | 리더 | 완료 | `test_env_check_reproduces_compose_failure`·`test_env_check_fix_then_clean` |
| 한 번에 실행(`compose.sh up`) — 점검 → 기동 → 로그인 확인, 실패 시 원인 한 줄 | 리더 | 완료 | 가짜 docker 로 흐름 확인(점검 실패 → fix → up 4/4) |
| 로그인 확인 스크립트가 앱과 같은 규칙으로 `.env` 를 읽음(`deploy/envfile.py`) | 리더 | 완료 | `test_verify_login_reads_env_like_app` |
| 팀원 PC 에서 `compose.sh up` 1회씩 | 팀원 | 다음 회의 전 | [배포 전 리허설 기록](../templates/PRE_DEPLOY_REHEARSAL_TEMPLATE.md) |
