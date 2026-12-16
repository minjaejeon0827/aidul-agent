# 사고 보고 — `deploy.sh deploy` 가 `container failed to start and listen on the port … PORT=8080` (2026-12-16 저녁)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(배포 도구) 관점으로 씁니다.
> 화면 메시지의 프로젝트 번호·이메일은 예시 값으로 바꿔 적었습니다(`123456789012`).

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — 새 리비전이 뜨지 못했을 뿐, 사용자 데이터·보안 영향 없음. 처음 배포라 이전에 서비스하던 리비전도 없음 |
| 발견 | 프로젝트 리더가 Ubuntu(WSL)에서 `doctor → setup → build → deploy` 를 처음 끝까지 실행하던 중 |
| 영향 범위 | `setup` 에서 외부 키(OpenAI·공공데이터·커리어넷·KOSIS)를 Enter 로 넘긴 모든 프로젝트의 `deploy`. 키를 넣었더라도 demo 프로필(1 vCPU·2 GiB)에서는 워커 2개 메모리·재시작 문제가 남음 |

## 타임라인(KST)

| 시각 | 일 |
|---|---|
| 12:24 | `doctor`(12-16 오후 패치): API 12개 ○ · 비밀값 4개 ○ · `△ 빌드 전용 계정 aidul-build 준비 전` · `다음: build` — 정상 |
| 12:25 | `setup`: 빌드 계정·버킷·권한 3개 만듦, 비밀값은 모두 Enter(= 유지) |
| 12:26~12:29 | `build` **성공**(2분 43초, 빌드 계정 `aidul-build`). 빌드 로그에 경고 5종(아래 '빌드 경고') |
| 12:29~12:31 | `deploy`: 리비전 `aidul-agent-00001-gnd`(demo 프로필, 데모 시크릿 버전 1) → `ERROR: (gcloud.run.deploy) The user-provided container failed to start and listen on the port defined provided by the PORT=8080 environment variable within the allocated timeout.` |
| 13:25 | 로그 공유, 분석 시작 |

## 원인

**화면 문장의 뜻.** Cloud Run 은 컨테이너가 정해진 시간 안에 8080 포트를 열면 '켜짐'으로 봅니다. 이 문장은 '앱이 포트를 열기 전에 멈췄다'는 **결과**만 말하고, 이유는 리비전 로그(Cloud Logging)에 있습니다. 예전 `deploy.sh` 는 그 로그를 보여 주지 않았습니다.

**기술 원인(작업 환경에서 재현).** 이미지 안 구조·실행 사용자(uid 10001)·CPU 1개·예전 `deploy.sh` 와 같은 환경 변수와 비밀값으로 이미지 시작 명령을 그대로 실행했습니다.

1. **외부 키 자리표시 `unset`.** `setup` 은 키를 Enter 로 넘기면 시크릿에 `unset` 을 넣고, 예전 `deploy` 는 그것을 그대로 `OPENAI_API_KEY` 로 연결했습니다. 앱 설정은 '키가 비어 있지 않으면 OpenAI 사용'이라 `unset` 을 진짜 키로 보고, 시작 단계에서 문구 임베딩을 OpenAI 에 요청 → 401 → 시작 실패. uvicorn(0.54)은 워커 하나가 시작에 실패하면 `Child process … failed to start, stopping the parent process` 로 **부모 프로세스까지** 멈춥니다 → 컨테이너 종료 → 위 문장.
2. **워커 2개 고정.** 이미지 시작 명령이 `--workers 2` 였습니다. 워커마다 문구 색인·모델·라이브러리를 따로 올려 1개 약 1.1 GiB, 2개 약 2.0 GiB(측정 PSS 2,035~2,049 MiB)로 demo 한도 2 GiB 에 닿습니다. 1 vCPU 에서는 무거운 import 중 부모의 워커 상태 확인(기본 5초)에 늦어 워커가 4번 다시 시작됐습니다.
3. **다음 함정(아직 사용자 화면에는 안 나옴).** Cloud Storage 볼륨은 기본으로 root 소유라, 1·2 를 고쳐도 카드 이미지 저장(`/app/reports/jobs`)이 `Permission denied` 로 실패합니다(재현 확인).

**절차 원인.** ① 이전 재현은 가짜 gcloud 로 '배포 명령'까지만 보고, 그 설정으로 **이미지가 실제로 켜지는지**(같은 환경 변수·비밀값·사용자·CPU 수)는 확인 항목이 아니었음. ② 로컬 Compose 리허설은 키를 빈 값으로 두고 메모리 제한이 없어 두 문제가 드러나지 않았음. ③ 실패 화면이 원인을 보여 주지 않아 사용자가 콘솔 로그를 따로 찾아야 했음.

## 빌드 경고(빌드는 성공 — 고칠 필요 없음)

| 경고 | 뜻 | 조치 |
|---|---|---|
| `DEPRECATED: The legacy builder is deprecated … Install the buildx component` | Cloud Build 기본 Docker 빌더 안내 | 그대로(이미지 결과와 무관) |
| `npm notice New major version of npm available` | npm 새 버전 안내 | Dockerfile `--no-update-notifier` |
| `debconf: unable to initialize frontend: Dialog … Readline … Teletype` | 빌드에는 키보드 화면이 없어 질문 없이 기본값으로 설치 | 빌드 단계에서만 `DEBIAN_FRONTEND=noninteractive` |
| `WARNING: Running pip as the 'root' user …` | 빌드 단계는 root 로 설치(실행은 uid 10001 그대로) | 빌드 단계에서만 `PIP_ROOT_USER_ACTION=ignore` |
| `[notice] A new release of pip is available` | pip 새 버전 안내 | `PIP_DISABLE_PIP_VERSION_CHECK=1` |

## 재현·확인(작업 환경 — 실제 GCP 접속 불가)

| 조건 | 결과 |
|---|---|
| 예전 값(키 `unset`·워커 2·CPU 1) | 워커 재시작 4번 → `OpenAI 문서 임베딩 실패` → `Application startup failed` → 부모 종료(78초) = 사용자 실패 재현 |
| 키 빈 값·워커 2·CPU 1 | 12초에 `/healthz` 200, 메모리 약 2.0 GiB(한도 근처) |
| 새 값 demo(키 빈 값·워커 1·CPU 1) | 6.9초, 1,143 MiB(2 GiB 의 56%), 재시작 0 |
| 새 값 prod(워커 2·CPU 2) | 7.0초, 2,049 MiB(4 GiB 의 50%) |
| 새 `deploy.sh` + 진짜 gcloud(570) → 가짜 Cloud Run | `mountOptions: uid=10001,gid=10001` · `startup-cpu-boost: True` · `UVICORN_WORKERS=1` · 값 있는 키만 시크릿 연결 |

## 즉시 조치(사용자)

이 패치로 바꾼 뒤 **`build` 를 한 번 다시**(이미지 시작 명령이 바뀜) → `deploy` → `demo-accounts` → `status`. `setup` 은 다시 하지 않아도 됩니다. 예전 이미지로 `deploy` 하면 스크립트가 `build 다시` 를 안내하고 멈춥니다.

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| 외부 키는 값이 있을 때만 시크릿 연결, 자리표시는 빈 값(앱 기능 변경 없이 '키 없음' 동작) | 리더 | 완료 | `test_placeholder_keys_are_not_connected_as_secrets`·`test_real_key_is_connected_and_its_value_never_printed` |
| 워커 수를 배포 프로필로(demo 1·prod 2), prod 4 GiB, 시작 CPU 부스트, 워커 상태 확인 30초 | 리더 | 완료 | `test_deploy_sizes_workers_to_profile_and_mounts_bucket_for_app_user`·`test_dockerfile_start_command_matches_deploy_assumptions`, 실측 |
| 버킷 마운트 uid/gid = 실행 사용자 | 리더 | 완료 | 같은 시험 + Dockerfile uid 일치 시험 |
| 실패하면 그 리비전 로그 + 원인 안내 자동, `logs` 명령, 키·토큰 가림 | 리더 | 완료 | `test_failed_deploy_prints_revision_logs_with_cause`·`test_logs_command_shows_latest_revision`·`test_deploy_run_logs.py` |
| 예전 시작 명령의 이미지 기록이면 deploy 전에 멈추고 `doctor` 도 안내 | 리더 | 완료 | `test_old_build_record_asks_for_rebuild_before_deploy` |
| DoD·리뷰 체크리스트: '배포 설정을 바꾸면 같은 값으로 이미지 시작 명령을 로컬에서 한 번 켜 보기' | 리더 | 완료 | 다음 PR 부터 |
| HTTP 시작 확인(`/healthz`) — Host 검사와 맞물리는지 실제 GCP 에서 확인 뒤 켜기 | 리더 | 다음 단계 | 스테이징 리비전에서 확인 |

## 배운 것

- **'켜짐'은 배포 명령이 아니라 앱이 정한다.** 배포 명령이 맞아도 그 설정으로 앱이 켜지는지는 따로 확인해야 합니다. 리눅스에서 `docker logs`·`ps aux` 로 컨테이너가 왜 죽었는지 보듯, Cloud Run 에서는 리비전 로그가 답입니다(`deploy.sh logs`).
- **자리표시 값은 값이다.** `unset`·`none` 같은 글자는 사람에게는 '없음'이지만 프로그램에는 '있음'입니다. 경계(배포 스크립트)에서 진짜 값인지 판정해 넘깁니다.
- **크기는 곱셈으로 생각한다.** 인스턴스 메모리 = 워커 수 × 워커 하나의 메모리 + 요청 여유. 워커는 vCPU 수에 맞추고, 사용자가 늘면 인스턴스를 늘립니다.
- **실패 화면은 다음 행동을 말해야 한다.** 원인 문장 + 고칠 명령 한 줄을 같은 화면에 둡니다.
