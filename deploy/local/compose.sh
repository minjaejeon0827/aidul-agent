#!/usr/bin/env bash
# 아이들 에이전트 — 내 PC(WSL·리눅스·맥)에서 '운영 모드 리허설'(Docker Compose)을 한 번에(2026-12-15).
# GCP Cloud Run 배포가 아닙니다. Cloud Run 과 같은 이미지·ENV=production 으로 먼저 돌려 보고, 되면 deploy/gcp/deploy.sh 로 올립니다.
#
#   cp backend/.env.example backend/.env
#   export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호>
#   ./deploy/local/compose.sh fix          # (처음 한 번) '값=   # 주석' 줄 정리 · JWT_SECRET·API_KEYS 무작위 생성(백업 남김)
#   ./deploy/local/compose.sh up           # 점검 → 빌드·기동(백그라운드) → /healthz → 워커 ping → 데모 계정 로그인 확인
#   ./deploy/local/compose.sh up --mcp     # MCP(streamable-http :8765)까지
#   ./deploy/local/compose.sh status verify   # 여러 명령은 '띄어 쓰기'로 이어서(왼쪽부터 차례로)
#   ./deploy/local/compose.sh help         # 명령 목록(check·fix·up·verify·status·logs·down·reset-db·ops-account)
#
# 주의(2026-12-15): 명령 사이에 '|' 를 쓰지 마세요. 셸에서 '|' 는 '또는'이 아니라 파이프라서
#   'compose.sh status | logs | verify | down' 은 logs·verify·down 이라는 '다른 프로그램'을 찾다가 실패합니다
#   (우분투가 'sudo snap install logs' 같은 엉뚱한 설치를 권하지만 이 프로젝트와 무관 — 설치하지 마세요).
#
# 비밀번호·키는 화면에 출력하지 않습니다(docker compose config 결과는 점검 스크립트로만 흘려보냄).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
ENV_FILE="${ENV_FILE:-backend/.env}"
PY="${PY:-python3}"
BASE="${BASE:-http://127.0.0.1:8080}"
MCP=0

log() { printf '\n[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '\n× %s\n' "$1" >&2; exit "${2:-1}"; }

compose() {  # 프로필(--mcp)을 붙여 docker compose 실행
  if [[ "$MCP" == 1 ]]; then docker compose --profile mcp "$@"; else docker compose "$@"; fi
}

need_env() {  # .env 와 MySQL 비밀번호(셸 변수) — mysql·api·worker 가 같은 값을 씀
  [[ -f "$ENV_FILE" ]] || die "$ENV_FILE 이 없어요 → cp backend/.env.example backend/.env" 2
  [[ -n "${MYSQL_PASSWORD:-}" && -n "${MYSQL_ROOT_PASSWORD:-}" ]] || \
    die "export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호> 를 먼저 실행하세요(새 터미널마다)" 2
}

need_docker() {
  command -v "$PY" >/dev/null || die "$PY 가 없어요 → sudo apt install -y python3" 2
  command -v docker >/dev/null || die "docker 명령이 없어요 → Docker Desktop(설정 → Resources → WSL integration 켜기) 또는 Docker Engine 설치" 2
  docker compose version >/dev/null 2>&1 || die "docker compose(v2)가 없어요 → Docker Desktop 최신판 또는 docker-compose-plugin 설치" 2
  docker info >/dev/null 2>&1 || die "Docker 가 꺼져 있어요 → Docker Desktop 실행(또는 sudo service docker start)" 2
  if grep -q $'\r' deploy/local/compose.sh deploy/gcp/deploy.sh 2>/dev/null; then
    die "스크립트에 윈도 줄바꿈(CRLF)이 있어요 → sed -i 's/\r\$//' deploy/local/*.sh deploy/gcp/*.sh" 2
  fi
}

check() {  # 사전 점검: 파일 + docker compose config(컨테이너가 받는 최종 값)
  need_env; need_docker
  log "사전 점검 — backend/.env 와 컨테이너가 실제로 받는 값(docker compose config)"
  local extra=()
  [[ "$MCP" == 1 ]] && extra+=(--mcp)
  compose config --format json | "$PY" deploy/local/env_check.py --env-file "$ENV_FILE" --compose-json - "${extra[@]}"
}

fix() {  # 고칠 수 있는 것 고치기(백업 .env.bak-… 남김) → 다시 점검
  [[ -f "$ENV_FILE" ]] || die "$ENV_FILE 이 없어요 → cp backend/.env.example backend/.env" 2
  local extra=()
  [[ "$MCP" == 1 ]] && extra+=(--mcp)
  "$PY" deploy/local/env_check.py --env-file "$ENV_FILE" --fix-only "${extra[@]}"
  if [[ -n "${MYSQL_PASSWORD:-}" && -n "${MYSQL_ROOT_PASSWORD:-}" ]] && command -v docker >/dev/null; then
    check
  else
    "$PY" deploy/local/env_check.py --env-file "$ENV_FILE" "${extra[@]}"
  fi
}

port_busy() {  # 8080 을 우리 컨테이너가 아닌 다른 프로그램이 쓰는지
  if [[ -n "$(compose ps -q --status running api 2>/dev/null)" ]]; then return 1; fi
  (exec 3<>/dev/tcp/127.0.0.1/8080) 2>/dev/null
}

worker_ping() {  # Celery 워커가 브로커(Redis)로 응답하는지(실패해도 API 는 FastAPI 안에서 처리)
  if compose exec -T worker celery -A app.tasks.celery_app.celery_app inspect ping --timeout 10 >/dev/null 2>&1; then
    log "○ Celery 워커 응답(pong)"
  else
    log "△ Celery 워커가 응답하지 않아요 — 카드 이미지는 FastAPI 안에서 처리돼요. 확인: $0 logs"
  fi
}

diagnose() {  # 기동 실패 때 흔한 원인을 로그에서 찾아 알려 줌(로그 원문은 마지막 80줄만)
  local logs
  logs="$(compose logs --no-color --tail=200 api worker 2>&1 || true)"
  printf '%s\n' "$logs" | tail -80
  if grep -q "Errno 2" <<<"$logs"; then
    log "원인: MySQL 을 소켓 파일로 찾고 있어요(.env 의 'MYSQL_UNIX_SOCKET=   # …' 줄) → $0 fix 후 다시 up"
  elif grep -q "1045" <<<"$logs"; then
    log "원인: MySQL 비밀번호가 처음 DB 를 만들 때와 달라요. 처음 쓴 값으로 export 하거나(데이터 유지) $0 reset-db(데이터 삭제) 후 up"
  elif grep -q "JWT_SECRET" <<<"$logs"; then
    log "원인: 운영 모드 JWT_SECRET 이 예시 값이거나 짧아요 → $0 fix 후 up"
  fi
}

verify() {  # 데모 계정마다 실제 로그인(비밀번호·토큰은 출력하지 않음)
  "$PY" deploy/gcp/verify_login.py --base "$BASE" --env-file "$ENV_FILE"
}

up() {
  check || die "사전 점검에서 오류가 나왔어요 → 위 '→' 안내대로 고치거나 $0 fix" 1
  if port_busy; then die "8080 포트를 다른 프로그램이 쓰고 있어요(로컬 uvicorn 등) → 끄고 다시" 1; fi
  if [[ "$ROOT" == /mnt/* ]]; then log "팁: 저장소가 윈도 드라이브(/mnt/…)에 있어 빌드가 느릴 수 있어요(WSL 폴더 ~/… 로 옮기면 빨라짐)"; fi
  log "빌드·기동(백그라운드) — 처음은 몇 분 걸려요"
  if ! compose up --build -d --wait --wait-timeout 300; then
    diagnose
    die "기동 실패 — 위 원인 안내를 보세요(전체 로그: $0 logs)" 1
  fi
  curl -fsS "$BASE/healthz" && echo
  worker_ping
  log "데모 계정 로그인 확인: $BASE"
  verify
  log "완료 — 브라우저: $BASE (끄기: $0 down)"
}

status() { compose ps; curl -fsS "$BASE/healthz" && echo || echo "API 응답 없음"; }

reset_db() {  # MySQL·카드 결과 볼륨 삭제(비밀번호를 바꿨을 때) — 되돌릴 수 없어 확인을 받음
  read -r -p "MySQL 데이터와 카드 결과를 모두 지웁니다. 계속하려면 yes: " answer
  [[ "$answer" == "yes" ]] || die "취소했어요" 0
  compose down -v
}

usage() {  # 한 줄에 명령 하나(표의 '|' 는 셸 파이프로 오해되므로 쓰지 않음)
  cat <<'USAGE'
사용법: ./deploy/local/compose.sh <명령> [<명령> …] [--mcp]
  check        사전 점검만(.env + 컨테이너가 받을 값, 비밀값 출력 없음)
  fix          .env 고치기(줄 끝 주석·예시 비밀값, 백업 .env.bak-…)
  up           점검 → 빌드·기동(백그라운드) → /healthz → 워커 ping → 데모 계정 로그인 확인
  verify       데모 계정 로그인만 다시 확인
  status       컨테이너 상태 + /healthz
  logs         API·워커 로그 따라 보기(Ctrl+C 로 나가기 — 여러 명령과 쓸 때는 맨 뒤에)
  down         끄기(DB 데이터는 남음)
  reset-db     MySQL·카드 결과 지우기(yes 확인)
  ops-account  운영 정보 탭용 강한 비밀번호 계정 만들기(기본 아이디 ops, OPS_ID=이름 으로 바꿈)
  help         이 목록
옵션: --mcp(MCP 서버 :8765 포함)
여러 명령은 띄어 써서 차례로:  ./deploy/local/compose.sh status verify
'|' 로 잇지 마세요 — 셸에서는 파이프라서 logs·verify·down 을 '다른 프로그램'으로 찾다가 실패합니다.
USAGE
}

ops_account() {  # 운영 정보 탭(연동 상태·웹크롤러·공공 데이터) 전용 계정 — 0000 이 아닌 무작위 비밀번호
  [[ -f "$ENV_FILE" ]] || die "$ENV_FILE 이 없어요 → cp backend/.env.example backend/.env" 2
  "$PY" deploy/local/env_check.py --env-file "$ENV_FILE" --ops-account "${OPS_ID:-ops}"
  log "API 를 다시 켜야 반영돼요: $0 up (비밀번호는 $ENV_FILE 의 DEMO_ACCOUNTS 에서 확인 — 화면에 출력하지 않음)"
}

run_command() {  # 명령 하나 실행
  case "$1" in
    check) check ;;
    fix) fix ;;
    up) up ;;
    verify) verify ;;
    status) status ;;
    logs) compose logs -f --tail=100 api worker ;;
    down) compose down ;;
    reset-db) reset_db ;;
    ops-account) ops_account ;;
    help|-h|--help) usage ;;
    *) usage; die "모르는 명령: $1" 2 ;;
  esac
}

commands=()
for arg in "$@"; do
  case "$arg" in
    --mcp) MCP=1 ;;
    -h|--help) commands+=(help) ;;
    -*) die "모르는 옵션: $arg ('./deploy/local/compose.sh help' 로 목록 확인)" 2 ;;
    *) commands+=("$arg") ;;
  esac
done
((${#commands[@]})) || commands=(help)
for command in "${commands[@]}"; do
  run_command "$command"
done
