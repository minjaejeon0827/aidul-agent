# 배포 전 리허설 기록 — 내 PC(Docker Compose 운영 모드) → Cloud Run

> Cloud Run 에 올리기 전에, 같은 이미지·`ENV=production` 으로 내 PC 에서 먼저 띄워 보고 한 장 남깁니다(2026-12-15 도입).
> 비밀번호·키·토큰은 적지 않습니다(점검·확인 도구도 출력하지 않음). 결과는 명령 출력을 그대로 붙입니다.

| 항목 | 값 |
|---|---|
| 날짜·시각 / 작성자 | 2026-__-__ __:__ / |
| 커밋 | `git rev-parse --short HEAD` → |
| PC·환경 | ☐ WSL Ubuntu ☐ 리눅스 ☐ 맥 / Docker `docker compose version` → |
| 저장소 위치 | ☐ WSL 폴더(~/…) ☐ 윈도 드라이브(/mnt/…) |
| MCP 포함 | ☐ 아니오 ☐ 예(`--mcp`) |

## 1. 사전 점검 — `./deploy/local/compose.sh check`

```text
(출력 붙여 넣기 — '결과: 오류 0 · 경고 _ · 정상 _')
```

- [ ] 오류(×) 0
- [ ] 경고(△)마다 이유를 아래 표에 적음(예: D02 약한 비밀번호 — 시연용이라 허용)

| 코드 | 내용 | 그대로 둔 이유 또는 조치 |
|---|---|---|
| W04 | 윈도 드라이브(/mnt/…)라 .env 권한 600 안 걸림 | (예) 로컬 리허설, .env 를 공유하지 않음 |
| D02 | 약한 비밀번호(0000) 4개 허용 | (예) 시연용 요청 값, Cloud Run 은 사용 기한 __까지 |
| D04 | 0000 계정이 OPS_USERNAMES 에 있음 | (예) `compose.sh ops-account` 로 ops 계정 분리 → ○ |
| | | |

명령은 **한 줄에 하나씩** 실행합니다(`status | logs` 처럼 `|` 로 이으면 셸 파이프가 되어 `command not found`).

## 2. 기동·로그인 — `./deploy/local/compose.sh up`

```text
(출력의 /healthz 줄, '○ Celery 워커 응답', 계정별 ○/× 표 붙여 넣기)
```

- [ ] `/healthz` 의 `store=mysql`, `session_store=redis`
- [ ] Celery 워커 `pong`
- [ ] demo·demo1·demo2·demo3 모두 ○
- [ ] 브라우저 `http://127.0.0.1:8080` 에서 한 계정으로 오늘의 문장 1회·무슨 그림일까? 1회·카드 이미지 내려받기 1회
- [ ] `http://127.0.0.1:8080/docs` 가 404(운영 모드)

## 3. Cloud Run 으로 — `./deploy/gcp/deploy.sh doctor → build → deploy → demo-accounts`

- [ ] `doctor` 결과 '배포할 준비가 됐어요'
- [ ] `build` 가 알려 준 태그: `________________`
- [ ] `deploy` 뒤 `/healthz` 200·`/docs` 404
- [ ] `demo-accounts` 뒤 계정별 ○ → [배포 뒤 로그인 확인 기록](DEPLOY_LOGIN_CHECK_TEMPLATE.md) 작성

## 4. 문제와 조치

| 단계 | 증상(오류 문구 첫 줄) | 원인 | 조치 | 다시 확인 |
|---|---|---|---|---|
| | | | | |

정리: `./deploy/local/compose.sh down`(DB 데이터는 남김) · `.env.bak-…` 백업은 필요 없으면 삭제(비밀값이 들어 있음).
