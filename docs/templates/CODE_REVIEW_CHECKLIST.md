# 코드 리뷰 체크리스트

## 공통(필수)
- [ ] 클래스·함수에 docstring, 의미 있는 로그, try-except-finally(예외를 삼키지 않고 기록)
- [ ] 금지 기술(AWS·SQLAlchemy·SQLite·NoSQL·Flask·Django·Gradio·Streamlit·ONNX·TensorRT·Triton)을 직접·간접으로 들이지 않음
- [ ] 새 의존성은 버전 고정 + `pip-audit` 통과 + 의존성 트리에 금지 기술 없음
- [ ] 테스트 추가(성공·실패·경계값), `pytest -q` 통과

## 보안
- [ ] SQL 은 `%s` 바인딩만. f-string/`+` 로 SQL 을 만들지 않음
- [ ] 외부 URL 호출은 허용 호스트 목록을 거침
- [ ] 파일 경로는 기준 디렉터리 하위인지 `resolve()` 후 확인
- [ ] 비밀값을 코드·로그·응답에 넣지 않음(`SecretStr`)
- [ ] 오류 응답에 스택·SQL·입력 원문을 넣지 않음
- [ ] 소스에 보이지 않는 제어문자 없음(Bandit B613)
- [ ] (2026-12-15) `.env.example` 에 새 키를 넣을 때 값이 빈 줄 뒤 같은 줄에 주석을 달지 않음(주석 글자가 값이 됨) — `python3 deploy/local/env_check.py --env-file backend/.env.example --target local` 의 E01 이 ○
- [ ] (2026-12-15) 셸 스크립트는 LF 줄바꿈·`shellcheck` 통과, 비밀번호를 명령줄 인자로 넘기지 않음
- [ ] (2026-12-15 오후) 문서의 실행 예시는 한 줄에 명령 하나 — `cmd a | b` 처럼 '또는'을 `|` 로 쓰지 않음(셸 파이프)
- [ ] (2026-12-15 오후) `OPS_USERNAMES`(운영 정보 탭)에 0000 같은 약한 비밀번호 계정이 없음
- [ ] (2026-12-15 저녁) 배포 문서의 명령 블록 위에 '어느 창에서'(Ubuntu·cmd·PowerShell)가 있고, 복사해 실행하는 줄에 `<자리표시>` 가 없음(실제 예시 값). 배포 스크립트는 gcloud 를 부르기 전에 입력 형식을 확인
- [ ] (2026-12-16) 스크립트의 gcloud 읽기 조회는 `gq`(질문 끄기·입력 닫기·시간 제한), 새 gcloud 서비스를 쓰면 `REQUIRED_APIS` 에 API 추가(`test_required_apis_cover_every_service_the_script_uses`)
- [ ] (2026-12-16 오후) `gcloud builds submit`·Cloud Run Job·트리거처럼 GCP 가 '대신 실행'하는 명령은 실행 계정을 명시(`--service-account`)했는가? 기본 계정(`…-compute@developer…`)·`roles/editor`·프로젝트 전체 Storage Admin 을 주지 않았는가? 권한은 그 버킷·그 저장소 단위인가?
- [ ] (2026-12-16 저녁) 배포 설정(시크릿·환경 변수·마운트·워커 수·메모리)을 바꿨다면: 자리표시 값(`unset`·`none`)이 진짜 설정으로 들어가지 않는가? 마운트 경로를 실행 사용자(uid 10001)가 쓸 수 있는가? `워커 수 × 약 1.1 GiB` 가 메모리 한도의 70% 아래인가? 같은 값으로 이미지 시작 명령을 로컬에서 한 번 켜 봤는가(TEST_RESULTS §12 방법)?

- [ ] (2026-12-17) 새 환경 변수·외부 키를 추가했다면 **운영에도 들어가는가?**(Cloud Run 은 `.env` 를 읽지 않음) — `deploy.sh` 의 `--set-env-vars`·`OPTIONAL_KEY_SECRETS` 에 추가하고 `test_deploy_gcp.py` 에 기대값. 「연동 상태」 같은 운영 화면의 '고치는 방법'이 운영에서도 맞는 명령인가(`K_SERVICE` 로 구분)
- [ ] (2026-12-17) 컨테이너 안에 프로세스를 더 띄우는 변경(워커 등)은 웹이 먼저 뜬 뒤 시작, 실패해도 웹을 멈추지 않음, SIGTERM 에 함께 정리, 메모리 측정값을 PR 에

- [ ] (2026-12-17 오후) 비밀값을 만드는 명령은 끝 줄바꿈 없이(`printf '%s'`, `echo -n`) — `cmd | gcloud secrets … --data-file=-` 에서 `cmd` 가 줄바꿈을 붙이지 않는가? 같은 값을 비교하는 두 곳(앱·MCP 등)의 공백 처리가 같은가?
- [ ] (2026-12-17 오후) 새 외부 호스트를 부르는 기능은 운영의 나가는 IP(공유 풀 / 서울 고정 IP)에서 닿는지 「연동 상태」로 확인했는가?
- [ ] (2026-12-18) 자동 작업의 '쉬는(건너뛰는) 조건'이 **시간이 지나면 저절로 풀리는가?** 누적 숫자만 보는 조건은 줄이는 기능이 있어야 함. 운영 규모(책 한 권 = 수천 문장)로 계산해 봤는가? 쉼도 언제·왜를 남기는가?([자동 작업 설계 점검표](SCHEDULED_JOB_DESIGN_CHECKLIST.md))
- [ ] (2026-12-18) Cloud Run Job·서버리스 실행 사이에 넘기는 파일은 DB·버킷 마운트에 있는가?(컨테이너 디스크는 다음 실행이 못 봄) '칸마다 디스크를 지우는' 시험이 있는가?
- [ ] (2026-12-18 오후) 새 공개 URL 경로가 **z 로 끝나지 않는가?**(Cloud Run 은 `/healthz` 같은 일부 경로를 예약 — 앱에 닿지 않음). 운영 확인은 `/health`
- [ ] (2026-12-18 오후) 수집기(`backend/crawler`)에서 새 모듈·라이브러리를 가져오면 `tests/test_crawler_image.py` 통과 + Dockerfile.crawler COPY·`requirements-crawler.txt` 갱신. 시험의 가짜가 운영의 이상한 동작까지 흉내 내는가?([차이 점검표](CLOUD_RUN_DIFFERENCES_CHECKLIST.md))

## AI
- [ ] LLM 출력은 검증 노드를 거친 뒤에만 사용자에게 나감
- [ ] 사용자 입력은 프롬프트의 데이터 영역에만
- [ ] 아동·청소년 대상 문구: 진단·평가·훈계 표현 없음
- [ ] 위기 신호 경로를 우회하는 코드 경로가 없음
- [ ] 골든셋·보안 스위트 지표가 떨어지지 않음(PR 에 before/after)
