# 내 PC ↔ GCP Cloud Run 차이 점검표

> 언제 쓰나요: 새 기능이 **설정·비밀값·파일·주소(URL 경로)·외부 연결·라이브러리** 중 하나라도 더하거나 바꿀 때, 코드 리뷰와 첫 배포 전에.
> 왜: 2026-12-15 ~ 12-18 운영 사고 9건이 모두 '내 PC 에서는 되는데 운영에서는 안 됨'이었고, 원인은 코드가 아니라 아래 차이였습니다.
> 표의 '확인'은 사람이 기억하지 않아도 되도록 명령이나 시험으로 적었습니다. 체크하지 못한 줄은 리뷰 댓글로 남기세요.

기능/변경: ____________________ · 작성자: ________ · 리뷰어: ________ · 날짜: ____-__-__

| # | 차이 | 내 PC | Cloud Run(운영) | 확인(명령·시험) | 사고 보고 | 체크 |
|---|---|---|---|---|---|---|
| 1 | 설정 파일 | `backend/.env` 를 읽음 | **읽지 않음**(업로드·이미지에서 제외). 설정은 `deploy.sh` 환경 변수 + Secret Manager 뿐 | 새 설정을 `deploy.sh` 에 넣었나? 키는 `deploy.sh keys` | [12-17](../incidents/2026-12-17_integration_check_cloud_run.md) | [ ] |
| 2 | 비밀값 모양 | 직접 입력 | 시크릿 끝 줄바꿈이 그대로 값이 됨 | 만들 때 `printf '%s'`, 비교는 공백 제거 규칙을 양쪽 같게 | [12-17 오후](../incidents/2026-12-17_pm_mcp_key_newline_and_egress.md) | [ ] |
| 3 | 나가는 IP | 국내 통신사 IP | 기본은 Google 공유 IP 풀 — 일부 기관이 막아 시간 초과 | `deploy.sh doctor` 의 '나가는 IP' ○(서비스도 고정 IP), 아니면 `egress` | [12-17 오후](../incidents/2026-12-17_pm_mcp_key_newline_and_egress.md) | [ ] |
| 4 | 디스크 | 파일이 남음 | Job·인스턴스 디스크는 메모리 — **실행이 끝나면 사라짐** | 다음 실행이 읽는 파일은 DB 나 버킷(`/app/reports`)에? 지우고 다시 도는 시험이 있나? | [12-18 오전](../incidents/2026-12-18_crawler_discovery_starved.md) | [ ] |
| 5 | URL 경로 | 모든 경로가 앱에 닿음 | **`/healthz` 처럼 z 로 끝나는 일부 경로·`/_ah/`·`/eventlog` 는 예약** — Google 이 404 로 답하고 앱에 닿지 않음 | 새 공개 경로가 z 로 끝나지 않나? 운영 확인은 `/health` | [12-18 오후](../incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) | [ ] |
| 6 | 이미지별 라이브러리 | 개발 의존성 전부 | 수집 Job 은 `requirements-crawler.txt` 만(최소) | 수집기에서 새 모듈·라이브러리를 가져오면 `tests/test_crawler_image.py` 통과 + 빌드 끝 `○ 수집 이미지 점검 통과` | [12-18 오후](../incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) | [ ] |
| 7 | 실행 사용자·권한 | 내 계정(관리자) | 앱 uid 10001, 버킷 마운트 기본 root 소유 · 빌드는 빌드 전용 계정 | 마운트 옵션 `uid=10001;gid=10001`, 새 권한은 '자원 단위'로 | [12-16 오후](../incidents/2026-12-16_build_default_service_account.md) · [12-16 저녁](../incidents/2026-12-16_deploy_container_failed_to_start.md) | [ ] |
| 8 | 시작 조건 | 기다려 줌 | 포트를 정해진 시간 안에 열어야 함 · 워커 수 × 메모리가 한도 안 | 같은 환경 변수·CPU 수로 시작 명령을 로컬에서 한 번 | [12-16 저녁](../incidents/2026-12-16_deploy_container_failed_to_start.md) | [ ] |
| 9 | 인스턴스 수 | 1개 | 0~10개(동시에 여러 개, 배포 중 옛·새 리비전 공존) | 시작 때 DB 를 바꾸면 잠금·세대(`GET_LOCK`), 같은 일을 한 번만(`slot_key`) | [데모 계정](../DEMO_ACCOUNTS.md) | [ ] |
| 10 | 콜드 스타트 | 항상 켜짐 | demo 프로필은 0대 — 첫 요청이 수십 초 | 확인 도구는 첫 요청을 넉넉히(120초) 기다림 | [12-15 저녁](../incidents/2026-12-15_gcp_windows_shell.md) | [ ] |
| 11 | 명령 실행 위치 | 윈도 cmd·PowerShell | 배포 스크립트는 bash(WSL Ubuntu·Cloud Shell) | `deploy.sh doctor` 1/8 | [12-15 저녁](../incidents/2026-12-15_gcp_windows_shell.md) | [ ] |
| 12 | 숨은 질문 | 화면에 보임 | 스크립트 안 gcloud 질문은 안 보인 채 멈춤 | 스크립트의 gcloud 는 `CLOUDSDK_CORE_DISABLE_PROMPTS=1`, 읽기는 `gq` | [12-16](../incidents/2026-12-16_doctor_hidden_prompt.md) | [ ] |
| 13 | 클라이언트 IP | 접속 주소 그대로 | `X-Forwarded-For` 맨 오른쪽(왼쪽은 위조 가능) | 속도 제한 키는 `TRUSTED_PROXY_HOPS=1` | [데모 계정](../DEMO_ACCOUNTS.md) | [ ] |
| 14 | 로그 | 터미널에 다 보임 | 자식 프로세스 출력(run.log)은 버킷에만 — 콘솔 로그에 없음 | 실패 이유가 화면(「연동 상태」)·`crawler_job.sh logs` 에 보이나? | [12-18 오후](../incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) | [ ] |

## 시험의 가짜(Fake)도 운영처럼

| 가짜 | 운영에서 하는 '이상한 일' | 가짜가 흉내 내나? |
|---|---|---|
| 가짜 gcloud(`tests/test_deploy_gcp.py`) | 꺼진 API 에서 숨은 질문 · 빌드 기본 계정 403 · 시크릿 끝 줄바꿈 | [ ] |
| 가짜 Cloud Run 서비스(`health_server`) | z 로 끝나는 경로 404 · 새 리비전 직후 잠깐 503 | [ ] |
| 가짜 Open API(`FixtureTransport`) | 시간 초과 · XML 응답 · maxlag | [ ] |
| 이미지 폴더 구성(`tests/test_crawler_image.py`) | 이미지에 없는 파일·라이브러리 | [ ] |

새 가짜를 만들면 '운영과 다른 점'을 이 표에 한 줄 더하세요. 가짜가 운영보다 친절하면 시험은 통과하고 운영은 실패합니다.

## 결과

- [ ] 모든 줄 체크(해당 없음은 '해당 없음'이라고 적고 체크)
- [ ] 체크하지 못한 줄의 위험과 담당·기한: ____________________
