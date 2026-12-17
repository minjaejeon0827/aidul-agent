# 사고 보고 — 운영 「연동 상태」 MCP '문제 있음' + 공공 Open API 13개 '응답 시간 초과'(2026-12-17 오후)

> 양식: [사고 보고 양식](../templates/INCIDENT_REPORT_TEMPLATE.md). 사람 탓이 아니라 시스템(배포 도구) 관점으로 씁니다.
> 오전 사고([운영 「연동 상태」 6줄](2026-12-17_integration_check_cloud_run.md))의 후속입니다. 서비스 주소·IP·키는 적지 않았습니다.

| 항목 | 내용 |
|---|---|
| 심각도 | 3(경미) — 서비스 응답·로그인·DB·Redis·Celery·웹크롤러는 정상. 운영 서버에서 MCP 도구와 일부 공공 Open API('참고'·「공공 데이터」 새 수집)가 동작하지 않음 |
| 발견 | 프로젝트 리더가 오전 패치(`keys → build → deploy → crawler`)를 적용한 뒤 ops 로그인 → 「연동 상태」 → 연동 점검하기(데모 영상 14:27, 20.4초) |
| 비교 | 같은 코드·같은 키로 내 PC(로컬)에서는 14:48 점검 결과 **모두 정상**(7.4초) |
| 영향 범위 | Cloud Run 운영 서버만 |

## 증상(영상에서 읽은 그대로)

| 줄 | 운영(Cloud Run) | 내 PC |
|---|---|---|
| Celery 작업 워커 | ○ 워커 2개(리비전 00020, 인스턴스 2대) — 오전 사고 해결 확인 | ○ 1개 |
| MCP 서버 | × 서비스 키가 `API_KEYS` 에 없는 값 · stdio: 도구 12개는 보이지만 `[BACKEND_UNAVAILABLE]` | ○ 왕복 성공 |
| 웹크롤러 | ○ 수집 Job 기록(12-17 14:12 · 소스 2/2 성공) — 오전 사고 해결 확인 | ○ |
| 공공데이터포털(9) | △ 1개 응답(청소년1388 `api.odcloud.kr` 337ms) · 8개 응답 시간 초과 10초 | ○ 9개 |
| KOSIS(1) · 생활법령(3) · 열린국회정보(3) | × 모두 응답 시간 초과 10초 | ○ |
| 커리어넷(`career.go.kr`) · 국립중앙도서관(`nl.go.kr`) | ○ 177ms · 427ms | ○ |

## 원인

**CASE 1 — MCP: 시크릿 값 끝의 줄바꿈 한 글자.** 예전 `setup` 이 `openssl rand -hex 24 | gcloud secrets create … --data-file=-` 로 `API_KEYS` 시크릿을 만들었습니다. `openssl rand -hex` 는 끝에 줄바꿈을 붙이고(작업 환경에서 `od -c` 로 확인), Secret Manager 는 받은 바이트를 그대로 저장하며 Cloud Run 은 그 값을 그대로 환경 변수에 넣습니다(구글 문서도 `echo -n`·`printf` 로 만들라고 안내). 오전 패치로 `AIDUL_MCP_API_KEY` 를 같은 시크릿에 연결하자,
- FastAPI 는 `API_KEYS` 를 콤마로 나누고 **공백을 지워** 비교 → `키`
- MCP 설정은 값을 **그대로** 씀 → `키\n` → 「연동 상태」 '`API_KEYS` 에 없는 값'
- MCP 가 `X-API-Key: 키\n` 로 FastAPI 를 부르면 httpx 가 `LocalProtocolError: Illegal header value`(TransportError) → MCP 클라이언트가 `[BACKEND_UNAVAILABLE]` 로 표시

작업 환경에서 같은 값(끝 줄바꿈)으로 운영과 같은 실행을 하면 영상과 **같은 세 줄**이 그대로 나왔고, 줄바꿈을 지우면 '도구 12개, MCP → FastAPI 왕복 성공'이 됐습니다. 내 PC 는 `.env` 값에 줄바꿈이 없어 정상이었습니다.

**CASE 2~5 — 공공 Open API: 나가는 IP.** Cloud Run 은 기본으로 **여러 서비스가 함께 쓰는 동적 IP 풀**로 인터넷에 나갑니다(구글 문서). 공공데이터포털 게이트웨이(`apis.data.go.kr`)·KOSIS·법제처(생활법령)·열린국회정보는 해외·클라우드 공유 IP 를 방화벽에서 버려 **TCP 연결부터 시간 초과**가 됩니다(공개 측정: 해외 노드에서 `apis.data.go.kr`·법제처·KOSIS 연결 시간 초과, 같은 시각 NEIS·DART 등은 정상 / data.go.kr 인증 호출은 해외 IP 에서 시간 초과로 버려짐). 같은 운영 서버에서 커리어넷·국립중앙도서관·`api.odcloud.kr` 는 응답했으므로 **서버의 인터넷 연결이나 키 문제가 아니라 기관별 IP 정책**입니다. 화면의 '이 PC 의 방화벽·프록시' 안내는 로컬 기준이라 운영에서는 맞지 않았습니다.

**절차 원인.** ① 시크릿을 만드는 명령의 '끝 줄바꿈'을 검사하는 시험이 없었음 ② 로컬 검증(국내 IP)만으로 외부 API 연결을 확인했고, 운영의 나가는 IP 를 설계 항목으로 두지 않았음.

## 즉시 조치(사용자, Ubuntu)

```bash
export PROJECT_ID=aidul-agent
./deploy/gcp/deploy.sh deploy
./deploy/gcp/deploy.sh egress
```

`deploy` 가 `API_KEYS` 시크릿 끝 줄바꿈을 지운 새 버전을 넣고(키 값은 그대로) 다시 배포 → MCP ○. `egress` 가 서울 고정 IP(Cloud NAT)를 만들고 웹 서비스·수집 Job 을 옮긴 뒤 `/healthz` 로 MySQL·Redis 를 확인(실패하면 자동으로 되돌림). 그다음 브라우저 「연동 상태」 → 연동 점검하기. 그래도 한 기관만 시간 초과면 [IP 등록 요청서](../templates/OPENAPI_IP_ALLOWLIST_REQUEST.md).

## 재현·확인(작업 환경 — 실제 GCP 접속 불가)

| 조건 | 결과 |
|---|---|
| 운영과 같은 실행 + 키 끝 줄바꿈 | 영상과 같은 MCP 세 줄(키 '없는 값' · stdio `[BACKEND_UNAVAILABLE]` · HTTP 사용 안 함) |
| 같은 조건 + 새 「연동 상태」 | '서비스 키 끝에 줄바꿈·공백 … `deploy.sh deploy` 가 지움' 으로 원인을 바로 표시 |
| 줄바꿈 제거 뒤 | MCP ○ 도구 12개 · 왕복 성공 |
| 운영에서 기관 시간 초과(공유 풀 / 고정 IP) | 'deploy.sh egress' / '이 고정 IP 로 기관에 등록 요청' 안내 |
| 새 gcloud 명령 11개 | 진짜 gcloud 570 이 인자를 모두 받아들임(잘못된 인자는 `unrecognized arguments` 로 잡히는 것도 확인) |

## 재발 방지

| 조치 | 담당 | 기한 | 검증 방법 |
|---|---|---|---|
| `setup` 의 서비스 키·JWT 시크릿을 `printf '%s'` 로(끝 줄바꿈 없음) | 리더 | 완료 | `test_setup_creates_service_keys_without_trailing_newline` |
| `deploy` 가 `API_KEYS` 시크릿 끝 줄바꿈을 지운 새 버전(값은 표준 입력으로만) | 리더 | 완료 | `test_deploy_tidies_api_keys_newline_via_stdin_only`, `test_tidy_*` |
| 「연동 상태」가 '끝 줄바꿈'을 원인으로 바로 표시, 운영 시간 초과는 egress·IP 등록으로 안내 | 리더 | 완료 | `test_mcp_key_with_trailing_newline_*`, `test_cloud_run_timeouts_*` |
| `egress`(서울 고정 IP·Cloud NAT) + DB·Redis 확인 + 자동 되돌림, 수집 Job 도 같은 길, `egress-cleanup` | 리더 | 완료 | `test_egress_*`, `test_crawler_job_follows_the_static_egress` |
| 실제 GCP 에서 MCP ○, 공공 Open API 13개 응답 확인 | 리더 | 다음 배포 | 아래 '검증' 표 |
| 그래도 막히는 기관은 고정 IP 등록 요청 | 리더 | egress 뒤 1주 | [IP 등록 요청서](../templates/OPENAPI_IP_ALLOWLIST_REQUEST.md) 기록 |

## 배운 것

- **보이지 않는 한 글자도 값이다.** 비밀값을 만들 때는 `printf '%s'`, 비교하는 쪽과 쓰는 쪽이 같은 규칙(공백 제거)을 쓰는지 확인합니다.
- **'내 PC 에서는 된다'는 '국내 IP 에서는 된다'일 수 있다.** 외부 API 는 호출하는 서버의 IP 가 어디로 분류되는지까지 설계 항목입니다.
- **같은 서버에서 되는 곳과 안 되는 곳을 나란히 보면 원인이 좁혀진다.** 커리어넷·국립중앙도서관은 되고 공공데이터포털·KOSIS 는 안 되면 서버 연결이 아니라 기관 정책입니다.

## 검증(배포 뒤 기록)

| 줄 | 결과(○/△/×) | 메모 |
|---|---|---|
| MCP 서버 | | |
| 공공데이터포털 인증키(9) | | |
| KOSIS 국가통계포털 인증키 | | |
| 생활법령 공동활용 인증키 | | |
| 열린국회정보 인증키 | | |
| 나가는 IP(`deploy.sh status`) | | 고정 IP 는 이 문서에 적지 않음 |
