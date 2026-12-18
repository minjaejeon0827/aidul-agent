# 사고 보고 — egress 가 늘 '되돌렸어요'(Cloud Run 예약 주소 /healthz) · 수집 Job 작품 찾기 '종료 코드 1'(이미지에 fastapi 없음)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(배포 스크립트·이미지·시험) 관점으로 씁니다.
> 같은 날 오전 사고([작품 찾기가 밤새 쉼](2026-12-18_crawler_discovery_starved.md))의 후속입니다. 서비스 주소·IP·키는 적지 않았습니다.

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — 사용자 기능(오늘의 문장·그림 놀이·로그인)과 MySQL·Redis·Celery·MCP 는 정상. 운영 「연동 상태」에서 공공 Open API 4개 키 줄(13개 API)이 시간 초과, 웹크롤러 줄 × |
| 발견 | 프로젝트 리더가 오전 패치 뒤 `build → deploy → demo-accounts → crawler → egress` 를 실행(터미널 기록 12:00~12:17) → ops 로그인 → 「연동 상태」 연동 점검하기(데모 영상 `2026_12_18_demo2.mp4`, 13:05) |
| 사용자가 확인한 것 | `.env` 에 키가 모두 있음, `deploy` 를 다시 해도 같음, `config.py` 의 작품 찾기 기준(500편)·수동 기준(20,000건)을 올려도 같음 |
| 영향 범위 | 운영 Cloud Run 서비스(나가는 IP)·수집 Job(작품 찾기). 내 PC 는 정상 |

## 증상(터미널 기록·영상에서 읽은 그대로)

| 어디 | 값 |
|---|---|
| `doctor`(11:58) | `○ 나가는 IP: 서울 고정 IP …(Cloud NAT aidul-nat) — 서비스는 shared` — 고정 IP 는 있는데 서비스는 공유 풀 |
| `deploy`(12:06) | `ℹ 나가는 IP: Google 공유 풀 …` · `배포 완료` 바로 뒤 `curl: (22) … error: 404` · 로그인 확인 `/healthz → 404` 인데 5계정 로그인은 200 |
| `crawler`(12:12) | 수집 이미지 빌드 성공 → Job 배포(`나가는 IP: 공유 풀`) → '지금 한 번' `Task … failed with exit code: 1`(시작부터 실패까지 약 24초) |
| `egress`(12:13) | 1/6~6/6 → **`/healthz 확인 실패: HTTPError`** → `⚠ 고정 IP 로 바꾼 뒤 DB·Redis 확인 실패 — 공유 풀로 되돌립니다` → `× 되돌렸어요` |
| `logs`(12:15) | 되돌린 리비전: MySQL·Redis·Celery·OpenAI 모두 정상 시작(DB·Redis 경로 문제 아님) |
| `status`(12:15·12:16) | `나가는 IP: shared` · `curl: (22) … 404` · `/healthz 응답 없음` |
| 「연동 상태」(13:05, 20.4초) | 문제 있음 4곳. 공공데이터포털 △(9개 중 odcloud 1개만 응답, 나머지 8개 10초 시간 초과) · KOSIS × · 생활법령 × 3 · 열린국회정보 × 3 — 모두 '응답 시간 초과'. 커리어넷·국립중앙도서관 ○ |
| 「연동 상태」 웹크롤러 | `마지막 자동 확인 × 12-18 12:12 · 작품 찾기 실패 — 수집 대기열이 비어 새 작품을 찾아요(최근 7일 새 글 7편/기준 500편 · 검토 대기 문장 10205건)` · `최근 자동 작품 찾기 × 수집기 종료 코드 1: run.log 를 확인하세요` |
| 「웹크롤러」 | 하루·이번 달·올해 검색 API **0**(성공·실패·건너뜀 모두 0) — 작품 찾기가 API 를 한 번도 부르기 전에 끝남 |

## 원인

### A. egress 가 늘 되돌림 → 공공 Open API 시간 초과가 계속(CASE 2~5)

1. **Cloud Run 예약 주소.** Cloud Run 은 `/eventlog`, `/_ah/` 로 시작하는 주소, 그리고 **z 로 끝나는 주소 일부**를 예약해 두어, 그런 요청은 Google 프런트엔드가 404 로 답하고 컨테이너에 닿지 않습니다(Cloud Run 공식 문서 '알려진 문제 — 예약된 URL 경로', 같은 증상의 Google 개발자 포럼 글 다수). 우리 헬스체크 주소 `/healthz` 가 바로 그 경우입니다. 터미널 기록의 `deploy`·`status`·`verify-login` 이 모두 `/healthz → 404` 인데 로그인은 200 인 것이 증거입니다.
2. **egress 의 '바꾼 뒤 확인'이 그 주소를 씀.** `egress` 는 고정 IP 로 바꾼 뒤 `/healthz` 로 MySQL·Redis 를 확인하고, 실패하면 안전하게 공유 풀로 되돌립니다. 확인 주소가 늘 404 라 **바꾸자마자 늘 되돌렸습니다**(`HTTPError` 가 그 404).
3. **한 번 되돌리면 계속 공유 풀.** 되돌릴 때 서비스에 `EGRESS_MODE=shared` 가 남고, `deploy` 는 서비스의 지금 값을 이어받으므로 `deploy` 를 다시 해도 공유 풀 그대로였습니다(사용자 주의사항 1). 공유 풀 IP 는 공공데이터포털·KOSIS·생활법령·열린국회정보가 막아 10초 시간 초과가 납니다(12-17 오후 사고와 같은 원인).
4. **`.env`·키는 원인이 아님.** 운영 서버는 `.env` 를 읽지 않고, `keys` 출력이 7개 모두 '.env 와 GCP 가 같음'이며 화면도 '키 설정됨'입니다(사용자 주의사항 2·CASE 2~5 주의사항).

### B. 수집 Job 작품 찾기 '종료 코드 1'(CASE 1)

1. **수집 이미지에 FastAPI·SlowAPI 가 없음.** 작품 찾기(`crawler.discover`)는 공식 연설 Open API 를 웹과 같은 클라이언트로 부르려고 `app.openapi_clients` → `app.core.errors`(`ServiceError`)를 가져옵니다. 그 파일이 `fastapi`·`slowapi` 를 가져오는데 수집 이미지의 `requirements-crawler.txt` 에는 둘 다 없었습니다 → 파이썬이 파일을 읽는 단계에서 `ModuleNotFoundError: No module named 'fastapi'`, **0.5초 만에 종료 코드 1**. API 를 한 번도 부르기 전이라 「웹크롤러」 검색 API 가 0 입니다.
2. **12-10 부터 있던 문제가 오늘 처음 드러남.** 공식 연설 갈래는 12-10 에 들어왔지만, 운영 작품 찾기는 오전 사고(기아 상태) 때문에 한 번도 돌지 않았습니다. 오전 패치로 조건이 풀리자 처음 돌았고 바로 실패했습니다. `config.py` 의 기준(500편·20,000건)을 올려도 같았던 이유: 기준은 이미 통과했고(화면의 '작품 찾기 **실패**'가 그 뜻) 실패는 그 다음 단계였습니다.
3. **같은 경로의 조용한 빈틈.** 작품 찾기가 Open API 호출을 「공공 데이터」 표에도 남기는 기록기(`app/public_data`)도 이미지에 없었습니다. 오류 없이 건너뛰게 짜여 있어 드러나지 않았습니다.
4. **원인이 화면에 안 보임.** 자식 프로세스는 결과 파일을 쓰기 전에 죽어 화면에는 'run.log 를 확인하세요'만 남았고, 그 run.log 는 버킷 안이라 콘솔 로그(Cloud Logging)에도 보이지 않았습니다. '마지막 자동 확인' 줄은 실패인데도 계획 이유('대기열이 비어 새 작품을 찾아요')를 보여 줬습니다.

### 절차 원인(왜 시험이 못 잡았나)

- **가짜가 진짜와 달랐음.** `egress` 시험의 가짜 서비스는 `/healthz` 에 200 을 줬습니다. 진짜 Cloud Run 은 404 입니다 — 시험은 통과했고 운영은 늘 되돌렸습니다.
- **시험 환경이 이미지보다 넉넉했음.** 시험은 웹·개발 의존성을 모두 깐 환경에서 돌아 수집 이미지에서만 빠진 라이브러리를 볼 수 없었습니다. 12-08 '이미지와 같은 최소 의존성' 확인은 작품 찾기(12-09·12-10)가 들어오기 전이었습니다.
- **바꾼 뒤에야 확인.** `egress` 는 확인 도구가 동작하는지 바꾸기 전에 보지 않았습니다.

## 즉시 조치(사용자, Ubuntu — 한 줄씩, 이 순서)

```bash
export PROJECT_ID=aidul-agent
./deploy/gcp/deploy.sh build
./deploy/gcp/deploy.sh deploy
./deploy/gcp/deploy.sh egress
./deploy/gcp/deploy.sh crawler
./deploy/gcp/crawler_job.sh status
```

- `build → deploy`: 새 웹 이미지에 확인 주소 `/health`(`/healthz` 와 같은 응답)가 생깁니다. `egress` 는 이것이 있어야 동작합니다.
- `egress`: `0/6 지금 서비스 확인`(바꾸기 전) → 1/6~6/6 → `/health: status=ok · store=mysql · session_store=redis` → 수집 Job 도 고정 IP 로.
- `crawler`: 새 수집 이미지(빌드 마지막 단계 `python -m crawler.image_check` 가 `○ 수집 이미지 점검 통과`) → Job 배포(`나가는 IP: 고정 IP`) → '지금 한 번' = 작품 찾기.
- 실패하면 `./deploy/gcp/crawler_job.sh logs` 로 run.log 끝부분과 원인 안내를 봅니다.

## 재현·확인(작업 환경 — 실제 GCP 접속 불가)

| 조건 | 결과 |
|---|---|
| egress 시험의 가짜 서비스를 진짜 Cloud Run 처럼(`/healthz` 404) 바꾸고 예전 `deploy.sh` | `/healthz 확인 실패: HTTPError` → `⚠ … 되돌립니다` → `× 되돌렸어요` — 터미널 기록과 같은 문장 |
| 새 `deploy.sh` · 같은 가짜 | `0/6 지금 서비스 확인` → … → `/health: status=ok · store=mysql · session_store=redis` → 완료(요청은 모두 `/health`) |
| 새 `deploy.sh` · 이 패치 전 이미지(`/health` 없음) | `아무것도 바꾸지 않았어요` + `build → deploy 먼저`(종료 코드 2, 네트워크 자원 생성·서비스 변경 0) |
| 수집 이미지와 같은 파일 구성(Dockerfile 의 COPY 목록) + `requirements-crawler.txt` 만 깐 가상환경, 예전 파일 | 스케줄러 → 작품 찾기 0.5초 만에 실패, run.log 끝 `ModuleNotFoundError: No module named 'fastapi'` — 운영과 같음 |
| 같은 조건 + `python -m crawler.image_check`(예전 파일) | `× … 파일 없음: app.public_data.repository …` · `라이브러리 없음: fastapi (app/core/errors.py:12)` · `slowapi` |
| 새 Dockerfile·requirements 로 새 가상환경 · 빌드처럼 `ENV=production`·비밀값 없음 | `○ 수집 이미지 점검 통과: 모듈 49개 · 라이브러리 15개` |
| 새 구성 · 스케줄러 끝에서 끝까지(MySQL·고정 HTML·가짜 API) | 기본 수집처 → **작품 찾기 done(대기열 13쪽)** → 대기열 2쪽씩 수집. `openapi_calls` 에 `caller=crawler` 기록(「공공 데이터」 탭) |
| 예전 이미지 구성 + 새 스케줄러 | 실패 메시지가 `수집기 종료 코드 1: ModuleNotFoundError: No module named 'fastapi' — 수집 이미지에 라이브러리·파일이 빠졌어요 → 새 이미지로 ./deploy/gcp/deploy.sh crawler(…)` |
| 새 계약 시험을 예전 Dockerfile·requirements 에 | 4개 실패(파일 없음·fastapi 없음·빌드 점검 없음) — 다시는 같은 실수가 시험을 통과하지 못함 |
| 전체 시험 | 599 통과(새 시험 24) |

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| 확인 주소 `/health`(같은 응답) — 배포 스크립트는 z 로 끝나는 주소를 부르지 않음 | 리더 | 완료 | `test_egress_checks_with_health_not_the_reserved_healthz`, `test_health_alias_for_cloud_run_answers_the_same` |
| egress 는 바꾸기 '전에' 확인 도구부터, 바꾼 뒤 확인은 몇 번 다시, 실패하면 HTTP 상태까지 | 리더 | 완료 | `test_egress_changes_nothing_when_…`, `…_retries_a_momentary_failure…` |
| 가짜 서비스를 진짜 Cloud Run 처럼(예약 주소 404) | 리더 | 완료 | `health_server` 가짜 — 예전 `deploy.sh` 에 돌리면 운영과 같은 '되돌렸어요' |
| 수집 이미지 계약: 빌드 마지막 `python -m crawler.image_check` + 시험이 COPY 목록·requirements 를 정적으로 확인 | 리더 | 완료 | `tests/test_crawler_image.py`(예전 파일에서 4개 실패) |
| 자식 프로세스가 결과 없이 죽으면 run.log 마지막 예외를 가려서 화면에 + 고치는 방법, `crawler_job.sh logs` | 리더 | 완료 | `test_child_that_dies_on_import_reports_the_missing_module`, `test_crawler_job_logs_…` |
| 「내 PC ↔ Cloud Run 차이」 점검표를 리뷰·첫 배포에 | 리더 | 완료 | [점검표](../templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md), 코드 리뷰 체크리스트 2칸 |
| (다음) MCP `health` 도구가 운영 주소를 가리킬 때도 `/health` 를 쓰게 | 리더 | MCP 작업 때 | 지금은 컨테이너 안(127.0.0.1)에서만 써서 영향 없음 — MCP 기능 변경이라 이번 범위 밖 |

## 검증(배포 뒤 채우기)

| 확인 | 기대 | 실제 |
|---|---|---|
| `deploy` 끝 확인 줄 | `{"status":"ok", … "store":"mysql" …}`(404 아님) | |
| `egress` | `0/6` ○ → `6/6` → `/health: status=ok · store=mysql · session_store=redis` → `완료` | |
| `doctor` 나가는 IP 줄 | `○ … — 서비스도 고정 IP` | |
| `crawler` 빌드 끝 | `○ 수집 이미지 점검 통과` | |
| `crawler` '지금 한 번' | 성공, `status` 의 이유가 작품 찾기 결과(대기열 N쪽) | |
| 「연동 상태」 | 공공데이터포털·KOSIS·생활법령·열린국회정보 '응답', 웹크롤러 ○ | |
| 「웹크롤러」 하루 검색 API | > 0 | |
| 「공공 데이터」 | 호출 기록에 `crawler` | |

## 배운 점

- 시험의 가짜는 '진짜가 하는 이상한 일'까지 흉내 내야 합니다. 예약 주소처럼 플랫폼만의 규칙은 가짜에 적어 두지 않으면 시험이 운영과 반대로 말합니다.
- 이미지마다 의존성이 다르면, 시험도 그 이미지의 파일·의존성으로 한 번은 돌아야 합니다. 가장 싼 방법은 빌드 마지막에 '전부 가져와 보기'입니다.
- 되돌리는 안전장치는 좋지만, 확인 도구가 먼저 동작하는지 보지 않으면 '늘 되돌림'이 됩니다. 바꾸기 전에 확인하고, 바꾼 뒤에 다시 확인합니다.
- '종료 코드 1'은 이유가 아닙니다. 실패한 프로세스의 마지막 예외 한 줄을 화면에 올려야 운영자가 다음 행동을 고를 수 있습니다.
