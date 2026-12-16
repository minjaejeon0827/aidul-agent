# 사고 보고 — `deploy.sh doctor` 가 '결제 계정 연결' 뒤 무출력 멈춤 (2026-12-16)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(배포 도구) 관점으로 씁니다.

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — GCP 자원은 만들어지지 않음. 비용·데이터 영향 없음 |
| 발견 | 프로젝트 리더가 Ubuntu(WSL)에서 처음 `doctor` 를 실행하던 중 |
| 영향 범위 | 새 GCP 프로젝트로 처음 배포하는 모든 사람. 같은 원인이 `setup`(서비스 계정·Redis·VPC 커넥터 확인)·`status`·`deploy` 의 확인 명령에도 있었음 |

## 타임라인(KST)

| 시각 | 일 |
|---|---|
| 09:10 | `install-gcloud` → `이미 설치돼 있어요: ~/google-cloud-sdk/bin/gcloud`(Ubuntu 용, 정상) |
| 09:1x | `gcloud auth login` — `gio: … Operation not supported`(브라우저 자동 열기 실패, 무해) 뒤 로그인 성공, 프로젝트 `aidul-agent` |
| 09:1x | `export PROJECT_ID=aidul-agent` → `doctor`: `○ 결제 계정 연결` 까지 나오고 그 뒤 아무 출력 없이 멈춤 |
| 10:26 | 로그 공유, 분석 시작 |
| 10:30~ | gcloud 소스 확인 → 진짜 gcloud + 가짜 API 서버로 재현 → 수정·시험 |

## 원인

**기술 원인.** 새 프로젝트는 Secret Manager·Cloud Run 등 대부분의 API 가 **꺼져** 있습니다(그것을 켜는 것이 `doctor` 다음 단계인 `setup`). `doctor` 의 비밀값 확인은 `gcloud secrets describe … >/dev/null 2>&1` 였습니다. 꺼진 API 를 부르면 gcloud 는 403 응답을 보고 `API [secretmanager.googleapis.com] not enabled on project […]. Would you like to enable and retry (this will take a few minutes)? (y/N)?` 를 **표준 오류(stderr)** 에 쓴 뒤 키보드 입력(`input()`)을 기다립니다(gcloud 소스 `console_io.PromptContinue`, 이 질문은 `core/should_prompt_to_enable_api` 기본값 True 일 때). 그런데 stderr 를 `/dev/null` 로 보냈으므로 질문은 화면에 나오지 않고, 키보드는 그대로 연결돼 있어 gcloud 는 영원히 답을 기다렸습니다. 운영체제 관점으로는 프로세스가 '입력 이벤트를 기다리는 대기(block) 상태'에 머문 것입니다.

**같은 원인의 다음 함정(재현 전 예방).** `setup` 은 API 를 켜지만 목록에 Compute Engine·IAM·Resource Manager 가 빠져 있어, 서비스 계정 확인(`gcloud iam service-accounts describe … >/dev/null 2>&1`)에서 같은 방식으로 다시 멈출 수 있었고, Redis·VPC 커넥터는 Compute Engine API 가 켜져야 쓸 수 있는 `default` 네트워크가 필요합니다.

**절차 원인.** ① 출력을 숨기는 확인 명령이 '입력을 기다릴 수 있는지'를 검토하지 않음. ② 시험이 표준 입력을 닫은 채(`/dev/null`) 돌아, 사람이 터미널에서 실행할 때(입력 열림)만 생기는 멈춤을 잡지 못함. ③ `doctor` 가 단계 표시 없이 줄을 찍어 어디서 멈췄는지 추측해야 했음.

## 재현(작업 환경)

| 조건 | 결과 |
|---|---|
| 사용자가 받은 `deploy.sh` 의 `doctor`, 로그인·프로젝트·결제는 정상 답, Secret Manager·Cloud Run 은 **진짜 gcloud(570)** 가 'API 꺼짐'을 돌려주는 가짜 서버로, 키보드는 열어 둠 | 화면 출력이 사용자 로그와 **같은 줄에서**(`○ 결제 계정 연결`) 멈춤, 40초 제한에서 종료 코드 124, 마지막 호출 `gcloud secrets describe aidul-mysql-password` |
| 같은 명령을 stderr 를 보이게 실행 | 숨어 있던 `… Would you like to enable and retry …? (y/N)?` 가 보임 |
| `CLOUDSDK_CORE_DISABLE_PROMPTS=1` | 1초 안에 실패(멈춤 없음) |

## 즉시 조치(사용자)

멈춘 창은 `Ctrl+C`. 이 패치의 `deploy.sh` 로 바꾼 뒤 `doctor` → `setup` 순서로 진행합니다(RUN_GUIDE §5.2).

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| 스크립트 전체 `export CLOUDSDK_CORE_DISABLE_PROMPTS=1`(질문 대신 기본값으로 바로 실패) | 리더 | 완료 | `test_every_gcloud_call_has_prompts_off_and_queries_close_keyboard` |
| 읽기 조회는 `gq`(입력 `/dev/null`·60초 제한) 한 곳으로 — 비밀값 파이프가 확인 명령의 '답'이 되지 않게 | 리더 | 완료 | 같은 시험(모든 조회의 표준 입력이 `/dev/null`) |
| `REQUIRED_APIS` 한 목록(compute·iam·cloudresourcemanager 추가), `doctor` 5/8 API 단계(꺼진 API 는 부르지 않음), `setup` 은 꺼진 것만 켜고 30초 대기 → `default` 네트워크 확인 | 리더 | 완료 | `test_doctor_finishes_when_secret_manager_and_run_are_off`(입력을 연 채 30초 안에 끝남), `test_setup_enables_only_missing_apis_then_checks_network`, `test_required_apis_cover_every_service_the_script_uses` |
| `doctor` 단계 번호(1/8…8/8)와 '다음: setup' 결과 줄 | 리더 | 완료 | 실행 화면 |
| 리뷰 체크리스트·DoD 에 '질문 끄기·입력 닫기·시간 제한' 항목 | 리더 | 완료 | 다음 PR 부터 |

## 배운 것

- **오류 메시지가 없는 멈춤은 '무엇을 기다리는가'부터 찾는다.** 마지막으로 찍힌 줄 다음 명령, 그 명령이 숨긴 출력, 그리고 표준 입력.
- **스크립트에서 부르는 CLI 는 사람과 대화하지 않게 한다**(질문 끄기·입력 닫기·시간 제한). 사람의 입력은 스크립트가 직접(`read -s`) 받는다.
- **시험은 사람이 쓰는 조건(입력이 열린 터미널)으로도 돌린다.** 입력을 닫은 시험만으로는 이런 멈춤이 보이지 않는다.
