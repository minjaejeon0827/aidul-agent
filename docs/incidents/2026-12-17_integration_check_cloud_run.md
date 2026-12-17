# 사고 보고 — 운영 「연동 상태」 6줄이 '사용 안 함·문제 있음'(2026-12-17)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(배포 도구·화면 안내) 관점으로 씁니다.
> 서비스 주소·프로젝트 번호·계정은 적지 않았습니다.

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — 서비스는 응답했고(FastAPI·MySQL·Redis ○), 사용자 데이터·보안 영향 없음. 카드 작업은 BackgroundTasks 로 처리됨 |
| 발견 | 프로젝트 리더가 ops 계정으로 로그인해 「연동 상태 → 연동 점검하기」를 처음 실행(데모 영상 12-17 11:15) |
| 영향 범위 | Cloud Run 운영 서버 전체. 로컬 PC·Docker Compose 는 영향 없음 |
| 증상 | Celery 작업 워커 '사용 안 함(JOB_RUNNER=background)' · MCP 서버 '문제 있음(AIDUL_MCP_API_KEY 비어 있음, stdio 점검 개발 환경에서만)' · 웹크롤러 '사용 안 함(이 서버에는 수집기가 없어요)' · 생활법령·국립중앙도서관·열린국회정보 '키 비어 있음' |
| 사용자 설명 | `backend/.env` 에는 `JOB_RUNNER=auto`·`AIDUL_MCP_API_KEY`·세 키가 모두 있음 |

## 타임라인(KST)

| 시각 | 일 |
|---|---|
| 12-17 10:33 | ops 로그인이 안 되고 운영 탭이 안 보임 → `OPS_USERNAMES=ops ./deploy/gcp/deploy.sh demo-accounts` 안내(설정은 `.env` 가 아니라 Secret Manager·서비스 환경 변수) |
| 12-17 11:15 | ops 로그인·운영 탭 정상. 「연동 상태」 점검 결과 '문제 있음 1곳' + 사용 안 함 5줄 |
| 12-17 11:58 | 영상 공유, 분석 시작 |

## 원인

**공통 원인 — Cloud Run 은 `backend/.env` 를 읽지 않는다.** `.gcloudignore`·`.dockerignore` 가 `.env` 를 업로드·이미지에서 뺍니다(비밀값이 빌드 버킷·이미지 저장소에 남지 않게 — 의도). 그래서 운영 설정은 `deploy.sh` 가 넣는 환경 변수와 Secret Manager 뿐입니다. 10:33 의 ops 로그인 문제와 뿌리가 같습니다.

| 줄 | 기술 원인 |
|---|---|
| Celery | 예전 `deploy.sh` 가 `JOB_RUNNER=background` 를 고정으로 넣었고, Cloud Run 에는 Compose 의 `worker` 같은 두 번째 서버가 없었음 |
| MCP | MCP 서비스 키(`AIDUL_MCP_API_KEY`)·`MCP_CHECK` 를 운영에 넣지 않음. MCP 가 부를 FastAPI 주소도 운영 기준으로 정해지지 않음 |
| 웹크롤러 | 운영 웹 이미지에 수집기·크롬이 없는 것은 의도([ARCHITECTURE §4.6](../ARCHITECTURE.md#46-운영-설정은-어디서-오나--연동-상태-오류-6개2026-12-17)). 하지만 수집 전용 Job 을 만드는 `crawler_job.sh` 가 배포 순서 밖에 있어 실행되지 않았고, 화면은 Job 을 몰라 '사용 안 함'만 보여 줌 |
| 키 3개 | `.env` 를 읽지 않음 + `deploy.sh` 가 다루는 외부 키가 4개(OpenAI·공공데이터·KOSIS·커리어넷)뿐 |

**절차 원인.** ① 「연동 상태」의 '고치는 방법'이 로컬 기준(`.env` 수정 → FastAPI 재시작)이라 운영에서 그대로 따라 하면 아무것도 바뀌지 않음 ② 새 기능(Celery·MCP·키 14~18)을 추가할 때 '운영에도 들어가는가'를 확인하는 칸이 DoD·리뷰 체크리스트에 없었음 ③ 배포 확인이 `/healthz`·로그인까지만이고 「연동 상태」는 확인 순서에 없었음.

## 즉시 조치(사용자, Ubuntu)

```bash
export PROJECT_ID=aidul-agent
./deploy/gcp/deploy.sh keys
./deploy/gcp/deploy.sh build
./deploy/gcp/deploy.sh deploy
./deploy/gcp/deploy.sh crawler
```

그 뒤 브라우저에서 로그아웃 → ops 로그인 → 「연동 상태」 → 연동 점검하기.

## 재현·확인(작업 환경 — 실제 GCP 접속 불가)

| 조건 | 결과 |
|---|---|
| 예전 값(`JOB_RUNNER=background`, MCP 키 없음, 수집기 없음) | 영상과 같은 6줄 |
| 새 값(같은 컨테이너 워커·MCP 점검·Job 기록) — uid 10001·CPU 1 | Celery ○ · MCP ○(도구 12개·왕복) · 웹크롤러 ○ · 키 줄은 운영용 안내 |
| 메모리 | 첫 카드 작업 뒤 약 1.6 GiB(최고 1.66) → demo 3 GiB |
| 회귀 시험 | 새 42개 포함 539 통과 |

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| 시작 프로그램 `serve.py`: 웹 → 같은 컨테이너 Celery 워커(재시작 한도, 실패해도 웹 유지) | 리더 | 완료 | `test_serve.py` |
| `deploy` 가 `JOB_RUNNER=auto`·브로커·`RUN_CELERY_WORKER`·MCP 키·`MCP_CHECK`·127.0.0.1 Host·`CRAWLER_JOB` 을 넣음 | 리더 | 완료 | `test_deploy_turns_on_in_container_celery_and_mcp_check` |
| 외부 키 7개 + `keys` 명령(허용 목록·표준 입력·값 미노출), `.env` 에만 있는 키는 `deploy` 가 알려 줌 | 리더 | 완료 | `test_keys_moves_env_values_to_secret_manager_via_stdin_only` 외 |
| `deploy.sh crawler` 한 줄, Job 버킷 마운트 uid, Job 에도 외부 키 | 리더 | 완료 | `test_crawler_builds_job_schedules_runs_once_and_links_service` |
| 「연동 상태」가 운영이면 배포 명령으로 안내, 웹크롤러는 Job 기록 표시, 시각은 한국 시각 | 리더 | 완료 | `test_integrations.py` 의 `cloud_run` 시험 11개 |
| DoD '운영 설정' 칸, 코드 리뷰 체크리스트 2줄, GCP 첫 배포 체크리스트 10-1·13-1·13-2 | 리더 | 완료 | 문서 |
| 실제 GCP 에서 6줄 해소 확인 | 리더 | 다음 배포 | 체크리스트 13-2 캡처를 이 문서 아래에 |

## 배운 것

- **설정은 '어디서 오는가'를 먼저 본다.** 로컬에서 되는 설정이 운영에서 안 되면 코드보다 설정 경로(`.env` → ? → 서버)를 따라갑니다.
- **화면의 '고치는 방법'은 그 화면이 도는 곳 기준이어야 한다.** 같은 증상이라도 내 PC 와 운영의 고칠 곳이 다릅니다.
- **'사용 안 함'도 결과다.** 의도한 '사용 안 함'(운영 HTTP MCP)과 빠뜨린 '사용 안 함'(Celery)을 화면이 구분해 알려 줘야 합니다.

## 검증(배포 뒤 기록)

| 줄 | 결과(○/△/×) | 메모 |
|---|---|---|
| Celery 작업 워커 | ○ | 12-17 14:27 점검: 워커 2개(인스턴스 2대) |
| MCP 서버 | × | 키가 연결됐지만 시크릿 끝 줄바꿈 → [오후 사고 보고](2026-12-17_pm_mcp_key_newline_and_egress.md) |
| 웹크롤러(Selenium·BS4) | ○ | 수집 Job 12-17 14:12 · 소스 2/2 성공 |
| 생활법령 공동활용 인증키 | × | 키는 연결됨(오전 원인 해결) — 응답 시간 초과(운영 나가는 IP) → 오후 사고 보고 |
| 국립중앙도서관 인증키 | ○ | 427ms |
| 열린국회정보 인증키 | × | 키는 연결됨 — 응답 시간 초과 → 오후 사고 보고 |
