# 사고 보고 — `deploy.sh build` 가 403(Compute Engine 기본 계정이 소스 버킷을 못 읽음) (2026-12-16 오후)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(배포 도구) 관점으로 씁니다.
> 화면 메시지의 프로젝트 번호·이메일은 예시 값으로 바꿔 적었습니다(`123456789012`).

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — 이미지가 만들어지지 않았을 뿐, 데이터·보안 영향 없음. 그 전 `setup` 으로 만든 Cloud SQL·Memorystore·VPC 커넥터는 켜져 있어 **기다리는 동안 과금은 계속됨** |
| 발견 | 프로젝트 리더가 Ubuntu(WSL)에서 `doctor → setup → build` 를 처음 실행하던 중 |
| 영향 범위 | 2024년 5~6월 이후 Cloud Build 를 처음 쓰는 모든 새 프로젝트의 `deploy.sh build`·`crawler_job.sh build`(같은 방식) |

## 타임라인(KST)

| 시각 | 일 |
|---|---|
| 11:00 | `install-gcloud`(이미 설치) → `gcloud auth login` 성공 |
| 11:0x | `doctor`(12-16 오전 패치): 1/8~8/8 끝까지, `△ 아직 꺼진 API 8개` · `다음: setup` — 정상 |
| 11:03~11:2x | `setup`: API 8개 켜기 → `default` 네트워크 확인 → Artifact Registry · 실행 계정 · Cloud SQL · Redis · VPC 커넥터 · 버킷 · 비밀값 7개 — 모두 성공 |
| 11:25 | `build`: 소스 404개(42.2 MiB)를 `gs://aidul-agent_cloudbuild/source/…` 에 올린 직후 `ERROR: (gcloud.builds.submit) INVALID_ARGUMENT: could not resolve source: googleapi: Error 403: 123456789012-compute@developer.gserviceaccount.com does not have storage.objects.get access …` |
| 11:46 | 로그 공유, 분석 시작 |

## 원인

**기술 원인.** 2024년 5~6월에 Cloud Build 의 기본 동작이 바뀌어, 그 뒤 처음 빌드하는 프로젝트는 계정을 지정하지 않으면 **Compute Engine 기본 계정**(`PROJECT_NUMBER-compute@developer.gserviceaccount.com`)으로 빌드합니다(조직이 없는 프로젝트는 예전 Cloud Build 전용 계정을 고를 수도 없음). `deploy.sh build` 는 계정을 지정하지 않았고, gcloud 는 소스를 기본 버킷 `gs://PROJECT_ID_cloudbuild` 에 올렸는데, 이 프로젝트의 Compute Engine 기본 계정에는 그 버킷을 읽을 권한이 없었습니다. 그래서 '업로드는 성공(사람 계정) → 빌드 시작 시 읽기 실패(기본 계정)'가 됐습니다.

- 작업 환경에서 진짜 gcloud(570)로 예전 `deploy.sh build` 를 가짜 Storage·Cloud Build 서버에 보내 확인: 빌드 요청에 `serviceAccount` 가 **없고**(= 서버가 기본 계정을 고름) 소스 버킷은 `aidul-agent_cloudbuild` — 사용자 화면과 같음.
- 왜 그 계정에 권한이 없었는지는 이 프로젝트의 IAM 을 볼 수 없어 단정하지 않습니다(기본 계정에 자동으로 붙던 편집자 역할이 정책상 없을 수 있음). 고친 방법은 그 계정의 권한과 상관없이 동작합니다.

**왜 '기본 계정에 권한 추가'가 아니라 '빌드 전용 계정'인가.** 구글 안내는 세 가지(기본 계정에 `roles/cloudbuild.builds.builder` 추가 · 예전 계정으로 되돌리기 · 사용자 지정 계정)를 듭니다. 기본 계정은 VM 등 여러 서비스가 함께 쓰는 계정이라 권한을 넓히면 빌드와 상관없는 곳까지 넓어지고(구글도 기본 계정 권한이 필요 이상으로 넓을 수 있다고 안내), 조직이 없는 이 프로젝트는 되돌리기도 안 됩니다. 이 프로젝트는 이미 실행 계정(`aidul-run`)을 최소 권한으로 따로 두고 있어, 빌드도 같은 원칙을 따릅니다.

**절차 원인.** ① 이전 재현은 가짜 gcloud 로 `builds submit` 의 '호출'만 확인했고, 빌드가 **어떤 계정으로** 도는지는 확인 항목이 아니었음. ② `doctor` 가 빌드 쪽 권한을 점검하지 않음. ③ `crawler_job.sh build` 도 같은 방식이라 같은 사고가 예정돼 있었음.

## 재현·확인(작업 환경 — 실제 GCP 접속 불가)

| 조건 | 결과 |
|---|---|
| 예전 `deploy.sh build` + 진짜 gcloud → 가짜 Storage·Cloud Build | 요청 `serviceAccount: 없음` · 소스 `gs://aidul-agent_cloudbuild/source/…`(사용자 화면과 같은 버킷) |
| 새 `deploy.sh build` + 진짜 gcloud → 같은 가짜 서버 | 요청 `serviceAccount: projects/aidul-agent/serviceAccounts/aidul-build@…` · `logsBucket: gs://aidul-agent-aidul-build/logs` · 소스 `gs://aidul-agent-aidul-build/source/…` · 종료 코드 0 · `.last_image` 기록 · 업로드에 `.env` 없음 |
| gcloud 코드로 로그 꼬리 읽기 주소 확인 | `https://storage.googleapis.com/aidul-agent-aidul-build/logs/log-<빌드ID>.txt`(사람 계정으로 읽음 → 빌드 로그가 화면에 실시간으로 나옴) |

## 즉시 조치(사용자)

이 패치의 `deploy.sh` 로 바꾼 뒤 `./deploy/gcp/deploy.sh build` 를 다시 실행합니다. 처음 한 번은 빌드 계정·버킷을 만들고 권한이 퍼지기를 2분 기다린 뒤 빌드합니다(그 사이 Ctrl+C 를 눌러도 다음 `build` 가 이어서 함). `setup` 을 다시 할 필요는 없습니다.

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| 빌드 전용 계정 `aidul-build` — 그 버킷에만 Storage Admin, 그 저장소에만 Artifact Registry Writer, 로그 쓰기만. 편집자·기본 계정에는 아무것도 주지 않음 | 리더 | 완료 | `test_build_uses_dedicated_account_with_resource_level_roles`(요청 인자·권한 범위·순서, `roles/editor`·`-compute@` 0번) |
| 소스·로그 버킷 `PROJECT_ID-aidul-build`(서울 리전·공개 차단·보존 정책 없음·소스 7일/로그 30일 자동 삭제) | 리더 | 완료 | 같은 시험 + 진짜 gcloud 요청 확인 |
| 새로 준 권한은 2분 기다린 뒤 빌드, 그래도 권한 오류면 **한 번만** 다시, 오래된 권한이면 다시 하지 않고 원인별 한 줄 안내 | 리더 | 완료 | `test_build_retries_once_only_while_new_permissions_propagate`, `test_build_does_not_retry_when_permissions_are_old`, `test_build_failure_hint_names_compute_default_account` |
| `build` 는 빌드에 필요한 API(Cloud Build·Artifact Registry·Storage·IAM·Resource Manager·Logging) 중 꺼진 것만 켬 — setup 을 다시 하지 않아도 됨 | 리더 | 완료 | `test_build_turns_on_only_the_apis_it_needs` |
| `doctor` 6/8 에 빌드 계정 점검(바꾸지 않음), `setup` 도 빌드 계정 준비, `build-account` 명령 | 리더 | 완료 | `test_doctor_reports_build_account_and_cloud_sql_networks`, `test_setup_prepares_build_account_without_waiting`, `test_build_account_command_is_idempotent` |
| `crawler_job.sh build` 도 같은 계정·버킷(빌드 호출만 바꿈, 수집 기능은 그대로) | 리더 | 완료 | `test_crawler_job_build_uses_the_same_build_account` |
| 리뷰 체크리스트·DoD: '새 GCP 실행 주체는 기본 계정 금지 — 전용 계정 + 자원 단위 권한' | 리더 | 완료 | 다음 PR 부터 |
| CI(Cloud Build 트리거)용 계정은 배포 권한이 더 필요 — 트리거를 만들 때 별도 계정으로(이번 범위 밖) | 리더 | 다음 단계 | PROJECT_LEADER_GUIDE §6 |

## 배운 것

- **"누가 실행하는가"도 설정이다.** 클라우드 작업은 사람 계정과 실행 계정이 다를 수 있고(업로드는 사람, 빌드는 서비스 계정), 오류 메시지의 이메일이 그 실행 주체를 알려 준다.
- **기본값은 바뀐다.** 2024년의 기본 계정 변경처럼, 기본값에 기대는 스크립트는 언젠가 다른 계정으로 돈다. 실행 계정은 명시한다.
- **권한은 '필요한 자원에만'.** DB 에서 `GRANT ALL ON *.*` 대신 필요한 표에만 주듯, 버킷·저장소 단위로 준다.
- **IAM 변경은 바로 반영되지 않는다**(보통 2분, 길면 7분 이상). 새 권한 직후의 실패와 진짜 권한 부족을 구분해 다르게 대응한다.
