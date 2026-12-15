# 사고 보고 — GCP 배포 명령을 윈도 'Google Cloud SDK Shell'(cmd)에서 실행 (2026-12-15)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(문서·배포 도구) 관점으로 씁니다.

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — GCP 에 아무것도 만들어지지 않음. 사용자 데이터·비용 영향 없음 |
| 발견 | 프로젝트 리더가 RUN_GUIDE §5 명령을 실행하던 중 |
| 영향 범위 | 윈도 PC 에서 GCP 배포를 처음 하는 모든 팀원. 다음 단계(WSL)에서도 윈도용 gcloud 가 잡혀 같은 사람이 다시 막힐 수 있었음 |

## 타임라인(KST)

| 시각 | 일 |
|---|---|
| 17:3x | 'Google Cloud SDK Shell' 창에서 `gcloud auth login && gcloud config set project aidul-agent` — 성공(gcloud 단독 명령이라 됨). 로그인 직후 기본 프로젝트는 다른 자동 생성 ID(실제 값은 문서에 남기지 않음) |
| 17:3x | `export PROJECT_ID=<PROJECT_ID> CORS_ORIGINS=…` → `지정된 파일을 찾을 수 없습니다`(cmd 가 `<PROJECT_ID` 를 '파일 PROJECT_ID 에서 입력'으로 해석) |
| 17:3x | `export PROJECT_ID=aidul-agent …` → `'export'은(는) 내부 또는 외부 명령 … 아닙니다` |
| 17:3x | `set PROJECT_ID=aidul-agent CORS_ORIGINS=…` → 오류 없이 지나감(실제로는 `PROJECT_ID` 하나에 뒤 글자가 모두 들어감) |
| 17:3x | `./deploy/gcp/deploy.sh doctor`·`call deploy/gcp/deploy.sh doctor`·`call /deploy/…`·`call ./deploy/…` → 모두 실패(`'.'은(는) …`, `'deploy'은(는) …`, `지정된 경로를 찾을 수 없습니다`) |
| 17:36 | 로그 공유, 분석 시작 |
| 17:50~18:30 | `deploy.sh`·문서·시험 수정, 가짜 gcloud 와 운영 모드 API 로 전체 흐름 확인 |

## 원인

**기술 원인 1 — 실행 창.** 'Google Cloud SDK Shell' 은 gcloud 경로가 잡힌 **윈도 명령 프롬프트(cmd)** 입니다. `export`(bash 명령), `./`(bash 의 현재 폴더 표기), `.sh`(bash 스크립트)를 모릅니다. cmd 에서 `/` 는 옵션 기호라 `call deploy/gcp/…` 도 `deploy` 라는 명령으로 읽힙니다. `deploy.sh` 는 bash 전용이라 cmd·PowerShell 에서는 어떤 방법으로도 실행되지 않습니다.

**기술 원인 2 — 자리표시 `< >`.** 안내문의 `<PROJECT_ID>` 는 '실제 값으로 바꾸라'는 표시인데, cmd·bash 모두 `<`·`>` 를 파일 입출력 기호로 해석합니다.

**기술 원인 3 — cmd `set`.** `set A=1 B=2` 는 변수 A 하나에 `1 B=2` 를 넣습니다. 오류가 나지 않아 더 위험합니다(Ubuntu 로 넘어가지도 않음).

**다음 함정(재현 전 예방) — WSL 의 윈도용 gcloud.** Ubuntu(WSL)는 윈도 PATH 를 뒤에 붙여, Ubuntu 에 gcloud 가 없으면 `/mnt/c/Program Files (x86)/Google/Cloud SDK/google-cloud-sdk/bin/gcloud`(사용자 로그의 설치 위치)가 잡힙니다. 이 경우 매우 느리거나 멈추는 것으로 알려져 있고(Google 커뮤니티 보고, Ubuntu 에 따로 설치해 해결), 이전 `doctor` 는 'gcloud 있음 ○' 으로 통과시켰습니다.

**절차 원인.** ① RUN_GUIDE §5·DEMO_ACCOUNTS §5.1 에 '어느 창에서'가 없었음(§4 Compose 에만 'WSL Ubuntu' 라고 적음). ② 첫 줄(`gcloud auth login`)이 윈도 창에서도 성공해 맞는 창이라고 믿게 됨. ③ 복사해 실행하는 줄에 `<자리표시>` 를 씀. ④ 스크립트가 입력 형식을 gcloud 를 부른 뒤에야 알게 되는 구조.

## 즉시 조치(사용자)

시작 메뉴 → **Ubuntu** → `cd /mnt/d/minjae/aidul-agent` → `./deploy/gcp/deploy.sh install-gcloud` → `gcloud auth login` → `export PROJECT_ID=aidul-agent` → `./deploy/gcp/deploy.sh doctor`(RUN_GUIDE §5.1·§5.2).

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| RUN_GUIDE §5 첫머리 '어느 창에서' 표(프롬프트 모양), §5.1 설치·로그인, 실행 줄에 실제 예시 값 | 리더 | 완료 | `test_deploy_docs_have_no_placeholder_brackets_in_runnable_lines` |
| `deploy.sh install-gcloud`(공식 apt 저장소·서명 확인) | 리더 | 완료 | 가짜 sudo·curl 로 순서·서명 줄·중복 없음 확인 |
| `deploy.sh` 가 gcloud 를 부르기 전에 실행 위치·gcloud 종류·`PROJECT_ID`/`CORS_ORIGINS`/`PROFILE` 형식 확인 | 리더 | 완료 | 실수 7가지에서 종료 코드 2·gcloud 호출 0번 |
| `doctor` 가 프로젝트 '이름'을 ID 로 쓴 경우 맞는 ID 를 안내 | 리더 | 완료 | `test_doctor_explains_project_name_vs_id` |
| 배포 프로필(`demo` 기본)·`scale`, 첫 `/healthz` 120초 대기, `ALLOWED_HOSTS` 유지, CI 의 예시 CORS 덮어쓰기 제거 | 리더 | 완료 | `tests/test_deploy_gcp.py` 23개, 운영 모드 API + 가짜 gcloud 전체 흐름 |
| 팀원 첫 배포 짝 작업 | 리더 → 팀원 | 첫 배포 때 | [GCP 첫 배포 체크리스트](../templates/GCP_FIRST_DEPLOY_CHECKLIST.md) |

## 배운 것

- 안내문에는 **명령만이 아니라 '어디서'** 를 적는다. 같은 PC 에 창이 여러 개(cmd·PowerShell·Ubuntu)면 첫 줄이 성공해도 맞는 창이라는 보장이 없다.
- 스크립트는 **비싼 호출(gcloud) 전에 싼 확인(형식·환경)** 부터 한다. 실패 메시지는 '무엇이 틀렸나 + 고칠 한 줄'.
- '다음에 막힐 곳'까지 같은 수정에서 막는다(WSL 의 윈도용 gcloud).
