#!/usr/bin/env bash
# 아이들 에이전트 — GCP Cloud Run 배포(서울 리전 asia-northeast3). AWS 미사용.
# 구성: Cloud Run(API+정적 프런트) · Cloud SQL for MySQL 8 · Memorystore(Redis) · Secret Manager · Artifact Registry
#
# ★ 어디서 실행하나요? — bash 터미널: Ubuntu(WSL)·리눅스·맥·Cloud Shell(프롬프트가 '$' 로 끝나는 창).
#   윈도의 'Google Cloud SDK Shell'·명령 프롬프트(cmd)·PowerShell(프롬프트가 'D:\…>' 또는 'PS …>')에서는 실행되지 않습니다.
#   WSL 에서는 윈도에 설치한 gcloud 가 아니라 Ubuntu 용 gcloud 가 필요합니다: ./deploy/gcp/deploy.sh install-gcloud (처음 한 번)
#
# 순서(한 줄에 명령 하나씩): install-gcloud(처음 한 번) → doctor → setup → build → deploy → demo-accounts → status
# 먼저 내 PC 에서 같은 이미지를 운영 모드로 돌려 보려면: ./deploy/local/compose.sh up (Docker Compose 리허설)
#
# 2026-12-15 개선(실제로 막히던 곳):
#   - build 와 deploy 를 따로 실행하면 TAG(현재 시각)가 달라 '이미지 없음'으로 실패 → build 가 올린 이미지를 기록하고 deploy 가 그대로 사용
#   - 처음 배포 때 CORS_ORIGINS(서비스 주소)를 모름 → 지정하지 않으면 Cloud Run 기본 주소로
#   - setup 을 다시 실행하면 DB 비밀번호·JWT·API 키가 바뀌고, Enter 만 누르면 OpenAI 키가 'unset' 으로 덮임 → 있으면 그대로
#   - doctor(배포 전 점검)·status(지금 배포 상태) 추가
# 2026-12-15 저녁 개선(윈도 명령 프롬프트에서 실행해 막힘):
#   - 실행 위치·gcloud 종류(윈도용이 잡히면 멈춤)·PROJECT_ID/CORS_ORIGINS 형식(띄어쓰기·<자리표시>·대문자)을 gcloud 를 부르기 전에 확인
#   - install-gcloud: Ubuntu 에 공식 apt 저장소(서명 확인)로 gcloud 설치
#   - 배포 프로필 PROFILE=demo(기본, 0~3대·쓸 때만 과금) | prod(1~10대·항상 켜짐), scale 로 크기만 바꾸기
#   - ALLOWED_HOSTS 를 다시 배포해도 유지하고, CORS_ORIGINS 의 직접 도메인을 자동 포함
# 2026-12-16 개선(doctor 가 '결제 계정 연결' 뒤 멈춤):
#   - 원인: 새 프로젝트는 Secret Manager·Cloud Run API 가 꺼져 있고, gcloud 는 이때 "API 를 켤까요? (y/N)" 를 stderr 에 쓰고
#     키보드를 기다림 → 확인 명령이 stderr 를 /dev/null 로 숨겨 질문은 안 보이고 멈춤
#   - gcloud 질문 끄기(CLOUDSDK_CORE_DISABLE_PROMPTS=1), 읽기 전용 조회는 gq(입력 닫음·시간 제한)로
#   - 필요한 API 를 REQUIRED_APIS 한 곳에서 관리: doctor 가 켜짐/꺼짐을 보여 주고, setup 이 모두 켬(compute·iam·cloudresourcemanager 추가)
#   - doctor 단계 번호(1/8 …) — 어디서 멈췄는지 화면에서 바로 보이게
#
# 데모 계정(2026-12-15) — 팀원이 운영 주소에서 로그인할 수 있게:
#   계정 목록·비밀번호는 Secret Manager(aidul-demo-accounts, "아이디:비밀번호" 콤마 구분)에만 둡니다(코드·이미지·명령줄 X).
#   Cloud Run 에는 그 시크릿의 '버전 번호'를 고정해 연결하고(DEMO_ACCOUNTS_VERSION 도 같은 번호), 서버가 켜질 때 users 에 맞춥니다.
#   ./deploy/gcp/deploy.sh demo-accounts   # 계정 넣기·바꾸기(새 리비전) → 계정마다 로그인 확인
#   DEMO_ACCOUNTS_EXPIRE_AT=2027-03-31 ./deploy/gcp/deploy.sh demo-expiry   # 사용 기한만 연장
#   ./deploy/gcp/deploy.sh verify-login    # 지금 배포된 계정으로 로그인되는지 확인(비밀번호 출력 안 함)
set -euo pipefail

# gcloud 가 질문하지 않게(2026-12-16). API 가 꺼져 있으면 gcloud 는 "API [...] not enabled … enable and retry? (y/N)" 를
# 표준 오류(stderr)에 쓰고 키보드 입력을 기다립니다. 확인 명령이 stderr 를 숨기면(2>/dev/null) 질문이 안 보인 채 멈춥니다.
# 질문 대신 기본값(N)으로 바로 실패하게 하고, 필요한 API 는 setup 이 미리 켭니다. 비밀번호 같은 입력은 bash read 로만 받습니다.
export CLOUDSDK_CORE_DISABLE_PROMPTS=1

CMD="${1:-help}"
PROJECT_ID="${PROJECT_ID:-}"               # 검사·파생 값은 init_project 에서(help·install-gcloud 는 필요 없음)
REGION="${REGION:-asia-northeast3}"
SERVICE="${SERVICE:-aidul-agent}"
REPO="${REPO:-aidul}"
SQL_INSTANCE="${SQL_INSTANCE:-aidul-mysql}"
REDIS_INSTANCE="${REDIS_INSTANCE:-aidul-redis}"
VPC_CONNECTOR="${VPC_CONNECTOR:-aidul-connector}"
SA_NAME="${SA_NAME:-aidul-run}"
TAG_GIVEN="${TAG:-}"                       # 지정하면 build·deploy 모두 이 태그
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_REPO="" IMAGE="" SA_EMAIL=""         # init_project 가 PROJECT_ID 확인 뒤 채움
DEMO_SECRET="${DEMO_SECRET:-aidul-demo-accounts}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
LAST_IMAGE_FILE="$SCRIPT_DIR/.last_image"  # build 가 올린 이미지(저장소에 올리지 않음 — .gitignore)
OS_RELEASE_FILE="${OS_RELEASE_FILE:-/etc/os-release}"
GCLOUD_KEYRING="/usr/share/keyrings/cloud.google.gpg"
GCLOUD_APT_LIST="/etc/apt/sources.list.d/google-cloud-sdk.list"
GCLOUD_APT_LINE="deb [signed-by=${GCLOUD_KEYRING}] https://packages.cloud.google.com/apt cloud-sdk main"
# 이 서비스가 쓰는 Google Cloud API — 한 곳에서 관리(setup 이 켜고 doctor 가 확인). 새 프로젝트는 대부분 꺼져 있음
REQUIRED_APIS=(
  run.googleapis.com                   # Cloud Run
  artifactregistry.googleapis.com      # 이미지 저장소
  cloudbuild.googleapis.com            # 이미지 빌드
  sqladmin.googleapis.com              # Cloud SQL(MySQL)
  secretmanager.googleapis.com         # 비밀값·데모 계정
  redis.googleapis.com                 # Memorystore(Redis)
  vpcaccess.googleapis.com             # 서버리스 VPC 커넥터
  compute.googleapis.com               # default VPC 네트워크(커넥터·Redis 가 붙는 곳) — 2026-12-16 추가
  iam.googleapis.com                   # 실행 서비스 계정 — 2026-12-16 추가
  cloudresourcemanager.googleapis.com  # 프로젝트 IAM 바인딩 — 2026-12-16 추가
  storage.googleapis.com               # 카드 결과 버킷
)
ENABLED_APIS=""                            # load_enabled_apis 가 채움('?' = 목록을 읽지 못함)
GQ_TIMEOUT="${GQ_TIMEOUT:-60}"             # 읽기 전용 조회 하나의 최대 초
cd "$ROOT_DIR"                             # 어느 폴더에서 실행해도 빌드 대상(.)은 저장소 루트

log() { printf '\n[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '\n× %s\n' "$1" >&2; exit "${2:-1}"; }

gq() {  # 읽기 전용 gcloud 조회(대리인): 질문 없음 · 키보드 입력 닫음 · 시간 제한 — 숨은 질문·네트워크 정지로 멈추지 않게
  if command -v timeout >/dev/null 2>&1; then
    CLOUDSDK_CORE_DISABLE_PROMPTS=1 timeout "$GQ_TIMEOUT" gcloud "$@" </dev/null
  else   # macOS 기본에는 timeout 이 없음 — 질문 끄기·입력 닫기만
    CLOUDSDK_CORE_DISABLE_PROMPTS=1 gcloud "$@" </dev/null
  fi
}

load_enabled_apis() {  # 켜진 API 목록을 한 번 읽어 둠(Service Usage API — 새 프로젝트에도 기본으로 켜져 있음)
  [[ -n "$ENABLED_APIS" ]] && return 0
  ENABLED_APIS="$(gq services list --enabled --project "$PROJECT_ID" --format='value(config.name)' 2>/dev/null || true)"
  [[ -n "$ENABLED_APIS" ]] || ENABLED_APIS="?"
}

api_on() {  # $1 API 가 켜져 있으면 0. 목록을 못 읽었으면('?') 켜졌다고 보고 실제 호출 결과에 맡김
  [[ "$ENABLED_APIS" == "?" ]] && return 0
  grep -qxF "$1" <<<"$ENABLED_APIS"
}

missing_apis() {  # 아직 꺼진 필수 API(한 줄에 하나). load_enabled_apis 뒤에 부름
  local a
  if [[ "$ENABLED_APIS" == "?" ]]; then printf '%s\n' "${REQUIRED_APIS[@]}"; return 0; fi
  for a in "${REQUIRED_APIS[@]}"; do api_on "$a" || printf '%s\n' "$a"; done
}

section() { printf ' ─ %s\n' "$1"; }  # doctor 단계 표시(어디서 멈췄는지 바로 보이게)

usage() {  # 명령은 한 줄에 하나씩(셸에서 '|' 는 파이프라 'a | b' 로 적지 않음)
  cat <<'EOF'
사용법 — Ubuntu(WSL)·리눅스·맥·Cloud Shell 의 bash 터미널에서(프롬프트가 '$' 로 끝나는 창)
  ./deploy/gcp/deploy.sh install-gcloud   (처음 한 번) Ubuntu 에 gcloud 설치(공식 apt 저장소·서명 확인)
  ./deploy/gcp/deploy.sh doctor           배포 전 점검(아무것도 바꾸지 않음)
  ./deploy/gcp/deploy.sh setup            API·DB·Redis·비밀값 만들기(처음 한 번, 10~20분)
  ./deploy/gcp/deploy.sh build            Cloud Build 로 이미지 만들기
  ./deploy/gcp/deploy.sh deploy           Cloud Run 배포 → /healthz → 데모 계정 로그인 확인
  ./deploy/gcp/deploy.sh demo-accounts    데모 계정 넣기·바꾸기(화면에 안 보이게 입력)
  ./deploy/gcp/deploy.sh verify-login     데모 계정 로그인 다시 확인
  ./deploy/gcp/deploy.sh status           지금 주소·리비전·프로필·/healthz
  ./deploy/gcp/deploy.sh scale            크기만 바꾸기(PROFILE=demo 또는 PROFILE=prod 를 앞에)
  ./deploy/gcp/deploy.sh demo-expiry      데모 계정 사용 기한만 바꾸기(DEMO_ACCOUNTS_EXPIRE_AT=…)
  ./deploy/gcp/deploy.sh all              setup → build → deploy 한 번에(결과를 보며 하나씩 권장)
환경 변수(한 줄에 하나씩 export — 윈도 cmd 의 set 이 아님):
  PROJECT_ID    프로젝트 ID(이름 아님): gcloud projects list 의 PROJECT_ID 열
  PROFILE       demo(처음 배포 기본: 0~3대·1 vCPU·쓸 때만 과금) 또는 prod(1~10대·2 vCPU·항상 켜짐)
  CORS_ORIGINS  비우면 Cloud Run 기본 주소(서울 리전은 Cloud Run 도메인 매핑이 안 됨 — docs/RUN_GUIDE.md §5)
윈도의 Google Cloud SDK Shell·명령 프롬프트·PowerShell(프롬프트가 'D:\…>')에서는 실행되지 않아요.
EOF
}

# ── 실행 위치·입력 확인(2026-12-15 저녁) — gcloud 를 부르기 전에 ───────────────
run_env() {  # wsl | linux | mac | cloudshell | gitbash | unknown
  case "$(uname -s 2>/dev/null || echo unknown)" in
    MINGW*|MSYS*|CYGWIN*) echo gitbash ;;
    Darwin) echo mac ;;
    Linux)
      if [[ -n "${CLOUD_SHELL:-}" ]]; then echo cloudshell
      elif [[ -n "${WSL_DISTRO_NAME:-}" ]] || grep -qi microsoft /proc/version 2>/dev/null; then echo wsl
      else echo linux; fi ;;
    *) echo unknown ;;
  esac
}

gcloud_kind() {  # none | windows | linux — WSL 에서 윈도용 gcloud(/mnt/c/…, 옆에 gcloud.cmd)가 잡히면 windows
  local p
  p="$(command -v gcloud 2>/dev/null || true)"
  if [[ -z "$p" ]]; then echo none
  elif [[ "$p" == /mnt/[a-z]/* || -e "$(dirname "$p")/gcloud.cmd" ]]; then echo windows
  else echo linux; fi
}

project_id_problem() {  # $1 → 문제 설명(없으면 빈 문자열). 값 자체는 비밀이 아님
  local v="$1"
  if [[ -z "$v" ]]; then echo "PROJECT_ID 가 비어 있어요"
  elif [[ "$v" == *[[:space:]]* ]]; then
    echo "PROJECT_ID 에 띄어쓰기가 있어요('$v'). 윈도 cmd 의 'set A=1 B=2' 는 A 하나에 뒤 글자가 모두 들어갑니다 — Ubuntu 에서 한 줄에 하나씩: export PROJECT_ID=프로젝트ID"
  elif [[ "$v" == *[\<\>]* ]]; then
    echo "PROJECT_ID 에 < > 가 있어요('$v'). 안내문의 <PROJECT_ID> 는 '여기에 실제 값'이라는 표시예요(셸에서 < > 는 파일 입출력 기호)"
  elif [[ "$v" =~ [A-Z] ]]; then
    echo "PROJECT_ID 는 소문자예요('$v'). 콘솔의 프로젝트 '이름'이 아니라 'ID'(gcloud projects list 의 PROJECT_ID 열)"
  elif ! [[ "$v" =~ ^([a-z][a-z0-9.-]*:)?[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]]; then
    echo "PROJECT_ID 형식이 아니에요('$v') — 영문 소문자로 시작, 소문자·숫자·하이픈 6~30자"
  fi
}

cors_problem() {  # $1(콤마 구분 출처 목록) → 문제 설명(없으면 빈 문자열)
  local raw="$1" o
  local -a list
  if [[ "$raw" == *[\<\>]* ]]; then echo "CORS_ORIGINS 에 < > 가 있어요 — 자리표시 <서비스 도메인> 을 실제 주소로 바꾸거나, 모르면 비워 두세요(unset CORS_ORIGINS)"; return; fi
  IFS=',' read -r -a list <<<"$raw"
  for o in "${list[@]}"; do
    o="${o#"${o%%[![:space:]]*}"}"; o="${o%"${o##*[![:space:]]}"}"
    [[ -z "$o" ]] && continue
    if [[ "$o" == *[[:space:]]* ]]; then echo "CORS_ORIGINS 의 '$o' 에 띄어쓰기가 있어요 — 여러 개는 콤마로만(https://a.kr,https://b.kr)"; return; fi
    if ! [[ "$o" =~ ^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$ || "$o" =~ ^http://(localhost|127\.0\.0\.1)(:[0-9]{1,5})?$ ]]; then
      echo "CORS_ORIGINS 의 '$o' 는 출처 형식이 아니에요 — https://도메인 만(끝의 / 나 경로 없이)"; return
    fi
  done
}

require_linux_gcloud() {  # gcloud 를 쓰는 명령 앞에서: 없거나 윈도용이면 고치는 방법과 함께 멈춤
  [[ "$(run_env)" != gitbash ]] || die "Git Bash 에서는 실행하지 않아요 — 시작 메뉴에서 'Ubuntu' 를 열고 cd /mnt/d/… 로 이동해 다시" 2
  case "$(gcloud_kind)" in
    linux) return 0 ;;
    none) die "gcloud 가 없어요 → (Ubuntu) ./deploy/gcp/deploy.sh install-gcloud 를 한 번 실행한 뒤 gcloud auth login" 2 ;;
    windows) die "윈도용 gcloud($(command -v gcloud))가 잡혔어요 — WSL 에서는 매우 느리거나 멈춥니다. Ubuntu 용을 따로 설치하세요: ./deploy/gcp/deploy.sh install-gcloud" 2 ;;
  esac
}

init_project() {  # gcloud 를 쓰는 명령 공통: 입력 형식 → gcloud 종류 → PROJECT_ID 정하기 → 파생 값
  local problem hint
  if [[ -n "$PROJECT_ID" ]]; then
    problem="$(project_id_problem "$PROJECT_ID")"; [[ -z "$problem" ]] || die "$problem" 2
  fi
  if [[ -n "${CORS_ORIGINS:-}" ]]; then
    problem="$(cors_problem "$CORS_ORIGINS")"; [[ -z "$problem" ]] || die "$problem" 2
  fi
  [[ -z "${PROFILE:-}" || "$PROFILE" == demo || "$PROFILE" == prod ]] || die "PROFILE 은 demo 또는 prod 예요('$PROFILE')" 2
  require_linux_gcloud
  if [[ -z "$PROJECT_ID" ]]; then
    hint="$(gcloud config get-value project 2>/dev/null || true)"
    die "PROJECT_ID 를 지정하세요(한 줄에 하나): export PROJECT_ID=${hint:-프로젝트ID}${hint:+   ← gcloud 기본 프로젝트예요. 맞는지 gcloud projects list 로 확인}" 2
  fi
  IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}"
  IMAGE="${IMAGE_REPO}:${TAG}"               # build 가 새로 올릴 이미지
  SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
}

dns_ok() {  # 도메인이 인터넷에 있는지(5초 안에 주소를 찾으면 0) — macOS 에 timeout 명령이 없어 파이썬 스레드로
  python3 -c 'import socket,sys,threading
found=[]
t=threading.Thread(target=lambda: found.append(socket.getaddrinfo(sys.argv[1], 443)), daemon=True)
t.start(); t.join(5)
sys.exit(0 if found else 1)' "$1" >/dev/null 2>&1
}

cors_hosts() {  # CORS_ORIGINS($1) 중 직접 지정한 도메인(run.app·localhost 제외), 한 줄에 하나
  local o h
  local -a list
  IFS=',' read -r -a list <<<"$1"
  for o in "${list[@]}"; do
    o="${o//[[:space:]]/}"; h="${o#*://}"; h="${h%%[:/]*}"
    [[ -z "$h" || "$h" == *.run.app || "$h" == localhost || "$h" == 127.0.0.1 ]] || printf '%s\n' "$h"
  done
}

merge_cors_hosts() {  # ALLOWED_HOSTS($1) + CORS 의 직접 도메인($2) — 도메인을 연결했을 때 '400 Invalid host header' 방지
  local hosts="$1" h
  while IFS= read -r h; do
    [[ -z "$h" || ",${hosts}," == *",${h},"* ]] || hosts="${hosts},${h}"
  done < <(cors_hosts "$2")
  printf '%s' "$hosts"
}

# ── 배포 프로필(2026-12-15 저녁) — 데모 기간에는 쓸 때만 과금 ────────────────
resolve_profile() {  # PROFILE → 지금 서비스의 DEPLOY_PROFILE → (서비스가 이미 있으면 prod = 예전 설정 유지, 처음이면 demo)
  local p="${PROFILE:-}"
  [[ -n "$p" ]] || p="$(current_env DEPLOY_PROFILE)"
  if [[ -z "$p" ]]; then
    if [[ -n "$(current_image)" ]]; then p=prod; else p=demo; fi
  fi
  case "$p" in
    demo|prod) printf '%s' "$p" ;;
    *) die "PROFILE 은 demo 또는 prod 예요('$p')" 2 ;;
  esac
}

profile_flags() {  # $1 → gcloud run 크기 옵션(한 줄에 하나)
  case "$1" in
    demo) printf '%s\n' --min-instances 0 --max-instances 3 --cpu 1 --memory 2Gi ;;
    prod) printf '%s\n' --min-instances 1 --max-instances 10 --cpu 2 --memory 2Gi ;;
  esac
}

profile_desc() {
  case "$1" in
    demo) printf '0~3대·1 vCPU·2GiB — 요청이 없으면 0대(쓸 때만 과금), 쉬었다 첫 접속은 수십 초 걸릴 수 있음' ;;
    prod) printf '1~10대·2 vCPU·2GiB — 항상 1대 켜짐(바로 응답, 24시간 과금)' ;;
  esac
}

# ── gcloud 설치(Ubuntu·Debian) ────────────────────────────────────
install_gcloud() {  # 공식 apt 저장소 + 서명 키(signed-by) — 'curl | bash' 처럼 검증 없는 실행을 하지 않음
  local where kind
  where="$(run_env)"
  [[ "$where" != gitbash ]] || die "Git Bash 에서는 설치하지 않아요 — 시작 메뉴에서 'Ubuntu' 를 열고 다시" 2
  [[ "$where" != mac ]] || die "맥은 공식 안내(https://cloud.google.com/sdk/docs/install)의 macOS 방법으로 설치하세요" 2
  kind="$(gcloud_kind)"
  if [[ "$kind" == linux ]]; then
    log "이미 설치돼 있어요: $(command -v gcloud) — 다음: gcloud auth login"
    return 0
  fi
  grep -qsE '^(ID|ID_LIKE)=.*(debian|ubuntu)' "$OS_RELEASE_FILE" || \
    die "Ubuntu·Debian 이 아니에요 — 공식 설치 안내: https://cloud.google.com/sdk/docs/install" 2
  [[ "$kind" == windows ]] && log "윈도용 gcloud($(command -v gcloud))가 보여요 — Ubuntu 용을 따로 설치합니다(윈도 쪽은 그대로 둠)"
  log "Google Cloud CLI 설치(공식 apt 저장소·서명 확인). sudo 가 비밀번호를 물으면 Ubuntu 계정 비밀번호를 입력하세요"
  sudo apt-get update
  sudo apt-get install -y ca-certificates gnupg curl
  curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg | sudo gpg --dearmor --yes -o "$GCLOUD_KEYRING"
  if ! grep -qsxF "$GCLOUD_APT_LINE" "$GCLOUD_APT_LIST"; then   # 같은 줄이 두 번 들어가지 않게(덮어쓰기)
    printf '%s\n' "$GCLOUD_APT_LINE" | sudo tee "$GCLOUD_APT_LIST" >/dev/null
  fi
  sudo apt-get update
  sudo apt-get install -y google-cloud-cli
  hash -r
  [[ "$(gcloud_kind)" == linux ]] || \
    die "설치했지만 아직 다른 gcloud 가 먼저 잡혀요($(command -v gcloud 2>/dev/null || echo 없음)) — Ubuntu 창을 닫고 새로 연 뒤 'command -v gcloud' 가 /usr/bin/gcloud 인지 확인" 1
  log "설치 완료: $(gcloud --version 2>/dev/null | head -n1)"
  printf '다음(한 줄에 하나씩):\n  gcloud auth login\n  export PROJECT_ID=프로젝트ID\n  ./deploy/gcp/deploy.sh doctor\n'
}

# ── 데모 계정 도우미 ─────────────────────────────────────────────
current_env() {  # 지금 서비스(최신 리비전)에 설정된 환경 변수 값. 없으면 빈 문자열
  [[ -z "$ENABLED_APIS" ]] || api_on run.googleapis.com || return 0   # Cloud Run API 가 꺼져 있으면 서비스도 없음
  gq run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format=json 2>/dev/null | \
    python3 -c 'import json,sys
name=sys.argv[1]
try:
    for c in json.load(sys.stdin)["spec"]["template"]["spec"]["containers"]:
        for e in c.get("env", []):
            if e.get("name") == name and "value" in e:
                print(e["value"]); sys.exit(0)
except Exception:
    pass' "$1" || true
}

keep_or_default() {  # 셸에서 준 값 → 지금 서비스 값 → 기본값 순서(다시 배포해도 설정이 바뀌지 않게)
  local name="$1" default="$2" given="${!1:-}" current
  if [[ -n "$given" ]]; then printf '%s' "$given"; return; fi
  current="$(current_env "$name")"
  if [[ -n "$current" ]]; then printf '%s' "$current"; else printf '%s' "$default"; fi
}

days_later() { python3 -c 'import datetime,sys;print((datetime.date.today()+datetime.timedelta(days=int(sys.argv[1]))).isoformat())' "$1"; }

ensure_demo_secret() {  # 시크릿이 없으면 '계정 없음(none)'으로 만들어 배포가 실패하지 않게
  if ! gcloud secrets describe "$DEMO_SECRET" --project "$PROJECT_ID" >/dev/null 2>&1; then
    log "데모 계정 시크릿이 없어 '계정 없음'으로 만듭니다: $DEMO_SECRET (계정 넣기: $0 demo-accounts)"
    printf 'none' | secret_upsert "$DEMO_SECRET"
  fi
}

demo_secret_version() {  # 사용 중인(ENABLED) 가장 새 버전 번호
  gq secrets versions list "$DEMO_SECRET" --project "$PROJECT_ID" --filter='state:ENABLED' \
    --sort-by='~createTime' --limit=1 --format='value(name.basename())'
}

check_demo_accounts() {  # 표준 입력의 계정 목록 형식 검사(비밀번호는 출력하지 않음). 결과: "유효 개수 틀린 개수 약한 개수"
  python3 -c 'import re,sys
raw=sys.stdin.read().strip(); ok=bad=weak=0
if raw.lower() not in ("","none","unset","-"):
    for item in re.split(r"[,\n\r]+", raw):
        u,sep,p=item.strip().partition(":")
        if not item.strip(): continue
        if sep and p and re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{1,39}$", u.strip()):
            ok+=1
            kinds=sum(bool(re.search(x,p)) for x in (r"[A-Za-z]",r"[0-9]",r"[^A-Za-z0-9]"))
            weak+= kinds<2 or len(p)<(8 if kinds>=3 else 10) or len(set(p))==1
        else: bad+=1
print(ok,bad,weak)'
}

weak_ops_overlap() {  # 표준 입력의 계정 목록 중 '약한 비밀번호이면서 OPS_USERNAMES($1)에 있는' 아이디(아이디만 출력)
  python3 -c 'import re,sys
ops={u.strip() for u in sys.argv[1].split(",") if u.strip()}
out=[]
for item in re.split(r"[,\n\r]+", sys.stdin.read().strip()):
    u,sep,p=item.strip().partition(":")
    if not sep or not p or u.strip() not in ops: continue
    kinds=sum(bool(re.search(x,p)) for x in (r"[A-Za-z]",r"[0-9]",r"[^A-Za-z0-9]"))
    if kinds<2 or len(p)<(8 if kinds>=3 else 10) or len(set(p))==1: out.append(u.strip())
print(",".join(sorted(out)))' "$1"
}

verify_login() {  # 배포된 서비스에 계정마다 로그인해 보기(배포에 연결된 시크릿 버전 그대로)
  local url ver count
  url="$(gq run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  ver="$(current_env DEMO_ACCOUNTS_VERSION)"
  if ! count="$(set -o pipefail; gq secrets versions access "${ver:-latest}" --secret "$DEMO_SECRET" \
        --project "$PROJECT_ID" 2>/dev/null | check_demo_accounts)"; then
    log "데모 계정 시크릿(${DEMO_SECRET})을 읽지 못했어요 — 시크릿이 있는지·권한(secretAccessor)을 확인하세요"
    return 1
  fi
  if [[ "${count%% *}" == "0" ]]; then
    log "데모 계정이 아직 없어요(시크릿 값 none) — 팀원 계정을 넣으려면: $0 demo-accounts"
    return 0
  fi
  log "데모 계정 로그인 확인: $url (시크릿 버전 ${ver:-latest})"
  gq secrets versions access "${ver:-latest}" --secret "$DEMO_SECRET" --project "$PROJECT_ID" | \
    python3 "$SCRIPT_DIR/verify_login.py" --base "$url" --stdin
}

secret_upsert() {  # 이름, 값(표준입력) — 값은 명령줄에 남기지 않음
  local name="$1"
  if secret_exists "$name"; then   # 확인은 입력을 닫고(gq) — 표준 입력의 비밀값을 확인 명령이 읽지 않게
    gcloud secrets versions add "$name" --data-file=- --project "$PROJECT_ID"
  else
    gcloud secrets create "$name" --replication-policy=automatic --data-file=- --project "$PROJECT_ID"
  fi
}

secret_exists() { gq secrets describe "$1" --project "$PROJECT_ID" >/dev/null 2>&1; }

secret_create_once() {  # 이름, 값(표준입력). 이미 있으면 그대로 — setup 을 다시 해도 로그인 토큰·서비스 키가 바뀌지 않게
  local name="$1"
  if secret_exists "$name"; then
    cat >/dev/null
    log "  ${name}: 이미 있어 그대로 둡니다(바꾸려면 gcloud secrets versions add)"
  else
    secret_upsert "$name"
  fi
}

current_image() {  # 지금 서비스가 쓰는 이미지(없으면 빈 문자열)
  [[ -z "$ENABLED_APIS" ]] || api_on run.googleapis.com || return 0
  gq run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(spec.template.spec.containers[0].image)' 2>/dev/null || true
}

deploy_image() {  # 배포할 이미지: DEPLOY_IMAGE → TAG → 마지막 build 기록 → 지금 서비스 이미지(설정만 다시 배포)
  local img="${DEPLOY_IMAGE:-}"
  if [[ -z "$img" && -n "$TAG_GIVEN" ]]; then img="${IMAGE_REPO}:${TAG_GIVEN}"; fi
  if [[ -z "$img" && -f "$LAST_IMAGE_FILE" ]]; then
    img="$(head -n1 "$LAST_IMAGE_FILE")"
    [[ "$img" == "${IMAGE_REPO}:"* ]] || img=""   # 다른 프로젝트·서비스에서 만든 기록이면 무시
  fi
  if [[ -z "$img" ]]; then img="$(current_image)"; fi
  [[ -n "$img" ]] || die "배포할 이미지가 없어요 → 먼저 $0 build (다른 PC 에서 만든 이미지는 TAG=<태그> 로 지정)"
  gq artifacts docker images describe "$img" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    die "Artifact Registry 에 이미지가 없어요: $img → $0 build 를 먼저(또는 TAG 확인)"
  printf '%s' "$img"
}

default_cors() {  # CORS_ORIGINS 를 주지 않았을 때: Cloud Run 기본 주소(https://서비스-프로젝트번호.리전.run.app)
  local num
  num="$(gq projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)"
  [[ -n "$num" ]] && printf 'https://%s-%s.%s.run.app' "$SERVICE" "$num" "$REGION"
}

prompt_secret() {  # 이름, 안내 — 화면에 보이지 않게 입력. Enter 면 있으면 그대로, 없으면 기본값(unset/none)
  local name="$1" label="$2" empty="$3" v
  read -r -s -p "$label: " v; echo
  if [[ -n "$v" ]]; then
    printf '%s' "$v" | secret_upsert "$name"
  elif secret_exists "$name"; then
    log "  ${name}: 입력이 없어 지금 값을 그대로 둡니다"
  else
    printf '%s' "$empty" | secret_upsert "$name"
  fi
}

doctor() {  # 배포 전 점검(아무것도 바꾸지 않음). 오류가 있으면 종료 코드 1
  local bad=0 tool acct num where kind problem cfg projects match cors h hosts prof pid pname
  local -a off
  local todo=""                                   # 오류는 아니지만 다음에 할 일(setup 등)
  where="$(run_env)"; kind="$(gcloud_kind)"
  printf '\n[배포 전 점검] 프로젝트 %s · 리전 %s · 서비스 %s (아무것도 바꾸지 않음)\n' "${PROJECT_ID:-(없음)}" "$REGION" "$SERVICE"
  # 1) 어디서 실행 중인가
  section "1/8 실행 위치·도구"
  case "$where" in
    wsl) printf ' ○ 실행 위치: Ubuntu(WSL) bash\n' ;;
    linux|mac|cloudshell) printf ' ○ 실행 위치: %s bash\n' "$where" ;;
    gitbash) printf ' × 실행 위치: Git Bash → 시작 메뉴에서 Ubuntu(WSL)를 열고 다시\n'; bad=1 ;;
    *) printf ' △ 실행 위치를 알 수 없어요(%s)\n' "$where" ;;
  esac
  for tool in python3 openssl curl; do
    if command -v "$tool" >/dev/null; then printf ' ○ %s\n' "$tool"; else printf ' × %s 가 없어요 → sudo apt-get install -y %s\n' "$tool" "$tool"; bad=1; fi
  done
  # 2) 어떤 gcloud 인가(WSL 에서 윈도용이 잡히면 느리거나 멈춤)
  section "2/8 gcloud"
  case "$kind" in
    linux) printf ' ○ gcloud %s (%s)\n' "$(gcloud --version 2>/dev/null | head -n1 | awk '{print $NF}')" "$(command -v gcloud)" ;;
    none) printf ' × gcloud 가 없어요 → ./deploy/gcp/deploy.sh install-gcloud (처음 한 번)\n'; bad=1 ;;
    windows) printf ' × 윈도용 gcloud 가 잡혔어요(%s) → ./deploy/gcp/deploy.sh install-gcloud 로 Ubuntu 용 설치\n' "$(command -v gcloud)"; bad=1 ;;
  esac
  if grep -q $'\r' "$SCRIPT_DIR"/*.sh 2>/dev/null; then
    printf ' × 배포 스크립트에 윈도 줄바꿈(CRLF) → sed -i '"'"'s/\\r$//'"'"' deploy/gcp/*.sh deploy/local/*.sh\n'; bad=1
  else printf ' ○ 스크립트 줄바꿈(LF)\n'; fi
  # 3) 입력 값 형식(gcloud 없이도 확인)
  section "3/8 입력 값(PROJECT_ID·CORS_ORIGINS·PROFILE)"
  problem=""
  if [[ -z "$PROJECT_ID" ]]; then printf ' × PROJECT_ID 가 없어요 → export PROJECT_ID=프로젝트ID\n'; bad=1
  else
    problem="$(project_id_problem "$PROJECT_ID")"
    if [[ -n "$problem" ]]; then printf ' × %s\n' "$problem"; bad=1; fi
  fi
  if [[ -n "${CORS_ORIGINS:-}" ]]; then
    h="$(cors_problem "$CORS_ORIGINS")"
    if [[ -n "$h" ]]; then printf ' × %s\n' "$h"; bad=1; fi
  fi
  if [[ -n "${PROFILE:-}" && "$PROFILE" != demo && "$PROFILE" != prod ]]; then
    printf ' × PROFILE 은 demo 또는 prod 예요(%s)\n' "$PROFILE"; bad=1; PROFILE=""
  fi
  if [[ "$kind" != linux ]]; then
    printf '결과: Ubuntu 용 gcloud 를 설치한 뒤 다시 실행하세요(나머지 점검은 gcloud 가 필요)\n'; return 1
  fi
  # 4) 로그인·프로젝트·결제
  section "4/8 로그인·프로젝트·결제"
  acct="$(gq auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -n1)"
  if [[ -n "$acct" ]]; then printf ' ○ 로그인 계정 %s\n' "$acct"; else printf ' × gcloud 로그인 안 됨 → gcloud auth login\n'; bad=1; fi
  cfg="$(gq config get-value project 2>/dev/null || true)"
  num=""
  if [[ -n "$PROJECT_ID" && -z "$problem" ]]; then
    num="$(gq projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)"
    if [[ -n "$num" ]]; then printf ' ○ 프로젝트 %s 접근(번호 %s)\n' "$PROJECT_ID" "$num"; else
      printf ' × 프로젝트 %s 에 접근할 수 없어요 → 프로젝트 ID(이름 아님)·권한 확인\n' "$PROJECT_ID"; bad=1; fi
  fi
  if [[ -z "$num" && -n "$acct" ]]; then   # 고를 수 있게 ID → 이름 목록(이름을 ID 로 쓴 경우 바로 알려 줌)
    projects="$(gq projects list --format='value(projectId,name)' --limit=20 2>/dev/null || true)"
    if [[ -n "$projects" ]]; then
      printf '   내가 쓸 수 있는 프로젝트(ID → 이름):\n'
      while IFS=$'\t' read -r pid pname; do printf '     %s → %s\n' "$pid" "$pname"; done <<<"$projects"
      match="$(awk -F'\t' -v n="$PROJECT_ID" '$2==n{print $1; exit}' <<<"$projects")"
      [[ -z "$match" ]] || printf "   → '%s' 는 프로젝트 이름이에요. ID 로: export PROJECT_ID=%s\n" "$PROJECT_ID" "$match"
    fi
  fi
  if [[ -z "$num" ]]; then
    printf '결과: 오류가 있어요 — 위 → 안내대로 고친 뒤 다시\n'; return 1
  fi
  if [[ -n "$cfg" && "$cfg" != "$PROJECT_ID" ]]; then   # 확인된 ID 일 때만(이름을 ID 로 쓴 경우 잘못된 명령을 권하지 않게)
    printf ' ℹ gcloud 기본 프로젝트는 %s 예요 — 이 스크립트는 PROJECT_ID(%s)만 씁니다(맞추려면 gcloud config set project %s)\n' "$cfg" "$PROJECT_ID" "$PROJECT_ID"
  fi
  case "$(gq billing projects describe "$PROJECT_ID" --format='value(billingEnabled)' 2>/dev/null || true)" in
    True) printf ' ○ 결제 계정 연결\n' ;;
    False) printf ' × 결제 계정이 연결되지 않아 Cloud SQL·Memorystore 를 만들 수 없어요 → 콘솔 → 결제\n'; bad=1 ;;
    *) printf ' △ 결제 연결을 확인하지 못했어요(콘솔 → 결제에서 확인)\n' ;;
  esac
  # 5) API(서비스 기능 스위치) — 새 프로젝트는 대부분 꺼져 있고 setup 이 켬(2026-12-16)
  section "5/8 API"
  load_enabled_apis
  if [[ "$ENABLED_APIS" == "?" ]]; then
    printf ' △ 켜진 API 목록을 읽지 못했어요(Service Usage API) — %s setup 이 필요한 API 를 모두 켭니다\n' "$0"
  else
    mapfile -t off < <(missing_apis)
    if ((${#off[@]})); then
      printf ' △ 아직 꺼진 API %d개: %s→ %s setup 이 켭니다(처음 배포 전이면 정상)\n' "${#off[@]}" "$(printf '%s ' "${off[@]%.googleapis.com}")" "$0"
      todo="setup"
    else
      printf ' ○ 필요한 API %d개 모두 켜짐\n' "${#REQUIRED_APIS[@]}"
    fi
  fi
  # 6) 비밀값·업로드 제외
  section "6/8 비밀값·업로드 제외"
  local s missing=()
  if api_on secretmanager.googleapis.com; then
    for s in aidul-mysql-password aidul-jwt-secret aidul-api-keys "$DEMO_SECRET"; do secret_exists "$s" || missing+=("$s"); done
    if ((${#missing[@]})); then printf ' △ 아직 없는 비밀값: %s → %s setup\n' "${missing[*]}" "$0"; todo="setup"; else printf ' ○ 비밀값 4개(Secret Manager)\n'; fi
  else
    printf ' △ 비밀값: Secret Manager API 가 아직 꺼져 있어 확인을 건너뜀 → %s setup 이 켜고 만듭니다\n' "$0"
    todo="setup"
  fi
  [[ -f "$ROOT_DIR/.gcloudignore" ]] && printf ' ○ .gcloudignore(비밀값·Redis 덤프·영상은 업로드 제외)\n' || printf ' △ .gcloudignore 없음\n'
  # 7) 접속 주소: CORS_ORIGINS · 직접 도메인 · ALLOWED_HOSTS
  section "7/8 접속 주소"
  cors="$(keep_or_default CORS_ORIGINS "$(default_cors)")"
  printf ' ○ CORS_ORIGINS: %s\n' "$cors"
  while IFS= read -r h; do
    [[ -n "$h" ]] || continue
    if dns_ok "$h"; then printf ' ○ 도메인 %s 을(를) 찾았어요(DNS)\n' "$h"; else
      printf ' △ 도메인 %s 을(를) 찾을 수 없어요(DNS 없음) — 도메인을 사서 연결하기 전에는 CORS_ORIGINS 를 비워 두세요(unset CORS_ORIGINS → run.app 주소)\n' "$h"; fi
    if [[ "$REGION" == asia-northeast3 ]]; then
      printf ' △ 서울 리전은 Cloud Run 도메인 매핑을 지원하지 않아요 — %s 로 열려면 외부 Application Load Balancer(서버리스 NEG) 또는 Firebase Hosting 연결이 따로 필요(RUN_GUIDE §5.4). 그 전에는 run.app 주소로 접속\n' "$h"
    fi
  done < <(cors_hosts "$cors")
  hosts="$(merge_cors_hosts "$(keep_or_default ALLOWED_HOSTS '*.run.app')" "$cors")"
  printf ' ○ ALLOWED_HOSTS(배포 때 값): %s\n' "$hosts"
  # 8) 크기·비용
  section "8/8 크기·비용"
  prof="$(resolve_profile)"
  printf ' ○ 배포 프로필 %s: %s (바꾸기: PROFILE=demo 또는 PROFILE=prod 를 앞에)\n' "$prof" "$(profile_desc "$prof")"
  printf ' ℹ Cloud SQL·Memorystore·VPC 커넥터는 프로필과 상관없이 켜져 있는 동안 과금 — 예산 알림을 걸어 두세요(RUN_GUIDE §5.3)\n'
  if [[ -f "$LAST_IMAGE_FILE" ]]; then printf ' ○ 마지막 build 이미지: %s\n' "$(head -n1 "$LAST_IMAGE_FILE")"; else printf ' △ build 기록 없음 → %s build\n' "$0"; fi
  if ((bad)); then printf '결과: 오류가 있어요 — 위 → 안내대로 고친 뒤 다시\n'; return 1; fi
  if [[ "$todo" == setup ]]; then
    printf '결과: 오류(×) 없음 — 다음: %s setup (API 켜기·DB·Redis·비밀값 만들기, 10~20분)\n' "$0"
  else
    printf '결과: 배포할 준비가 됐어요\n'
  fi
}

status() {  # 지금 배포 상태(읽기만)
  local info
  info="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(status.url,status.latestReadyRevisionName,spec.template.spec.containers[0].image)' 2>/dev/null || true)"
  [[ -n "$info" ]] || die "서비스 $SERVICE 가 아직 없어요 → $0 deploy" 2
  read -r url rev img <<<"$info"
  printf '\n주소: %s\n리비전: %s\n이미지: %s\n' "$url" "$rev" "$img"
  printf '데모 계정: 시크릿 %s 버전 %s · 약한 비밀번호 허용 %s · 사용 기한 %s\n' "$DEMO_SECRET" \
    "$(current_env DEMO_ACCOUNTS_VERSION)" "$(current_env DEMO_ALLOW_WEAK_PASSWORD)" "$(current_env DEMO_ACCOUNTS_EXPIRE_AT)"
  printf 'CORS_ORIGINS: %s · 로그인 제한: %s · 운영 탭 계정(OPS_USERNAMES): %s\n' "$(current_env CORS_ORIGINS)" \
    "$(current_env RATE_LIMIT_LOGIN)" "$(current_env OPS_USERNAMES)"
  printf '배포 프로필: %s · 허용 호스트(ALLOWED_HOSTS): %s\n' "$(current_env DEPLOY_PROFILE)" "$(current_env ALLOWED_HOSTS)"
  # demo 프로필(0대)이면 첫 요청에 서버가 켜지느라 수십 초 걸릴 수 있어 넉넉히 기다림
  curl -fsS --max-time 120 "$url/healthz" && echo || echo "/healthz 응답 없음"
}

enable_apis() {  # 꺼진 필수 API 만 켜고, 켠 직후 잠깐 기다림(바로 쓰면 '아직 꺼짐' 오류가 날 수 있음)
  local -a off
  load_enabled_apis
  mapfile -t off < <(missing_apis)
  if ((${#off[@]} == 0)); then
    log "필요한 API ${#REQUIRED_APIS[@]}개가 이미 켜져 있어요"
    return 0
  fi
  log "API 켜기 ${#off[@]}개(처음이면 2~5분): $(printf '%s ' "${off[@]%.googleapis.com}")"
  gcloud services enable "${off[@]}" --project "$PROJECT_ID"
  ENABLED_APIS=""                                   # 다음 확인 때 다시 읽게
  log "켠 API 가 반영되기를 ${API_PROPAGATION_WAIT:-30}초 기다립니다"
  sleep "${API_PROPAGATION_WAIT:-30}"
}

ensure_default_network() {  # Memorystore·VPC 커넥터가 붙는 VPC(default). 새 프로젝트는 Compute Engine API 를 켜면 만들어짐
  local i
  for i in 1 2 3 4 5 6; do
    if gq compute networks describe default --project "$PROJECT_ID" >/dev/null 2>&1; then
      log "VPC 네트워크 default 확인"
      return 0
    fi
    log "VPC 네트워크 default 를 기다리는 중(${i}/6) — Compute Engine API 를 막 켰으면 1분 안에 생겨요"
    sleep "${NETWORK_WAIT_S:-10}"
  done
  log "default 네트워크가 없어 자동 모드(리전마다 서브넷)로 만듭니다"
  gcloud compute networks create default --subnet-mode=auto --project "$PROJECT_ID"
}

setup() {
  log "API 켜기 확인(필요 목록은 스크립트 위 REQUIRED_APIS)"
  enable_apis
  ensure_default_network

  log "Artifact Registry 저장소"
  gcloud artifacts repositories describe "$REPO" --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud artifacts repositories create "$REPO" --repository-format=docker --location "$REGION" --project "$PROJECT_ID"

  log "실행 서비스 계정(최소 권한)"
  gcloud iam service-accounts describe "$SA_EMAIL" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud iam service-accounts create "$SA_NAME" --display-name "Aidul Cloud Run" --project "$PROJECT_ID"
  for role in roles/cloudsql.client roles/secretmanager.secretAccessor; do
    gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:${SA_EMAIL}" --role "$role" --condition=None >/dev/null
  done

  log "Cloud SQL(MySQL 8.0) — 공개 IP 없이 Cloud SQL 커넥터(유닉스 소켓)로만 접속"
  gcloud sql instances describe "$SQL_INSTANCE" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud sql instances create "$SQL_INSTANCE" --database-version=MYSQL_8_0 --region "$REGION" \
      --tier=db-g1-small --storage-auto-increase --backup-start-time=18:00 --project "$PROJECT_ID"
  gcloud sql databases create aidul --instance "$SQL_INSTANCE" --charset=utf8mb4 --collation=utf8mb4_unicode_ci \
    --project "$PROJECT_ID" 2>/dev/null || true
  # DB 비밀번호: 시크릿이 있으면 그 값을 그대로 씀(다시 setup 해도 실행 중인 인스턴스의 DB 접속이 끊기지 않게)
  if secret_exists aidul-mysql-password; then
    DB_PASS="$(gcloud secrets versions access latest --secret aidul-mysql-password --project "$PROJECT_ID")"
  else
    DB_PASS="$(openssl rand -base64 32 | tr -d '=+/')"
    printf '%s' "$DB_PASS" | secret_upsert aidul-mysql-password
  fi
  gcloud sql users create aidul --instance "$SQL_INSTANCE" --password "$DB_PASS" --project "$PROJECT_ID" 2>/dev/null || \
    gcloud sql users set-password aidul --instance "$SQL_INSTANCE" --password "$DB_PASS" --project "$PROJECT_ID"

  log "Memorystore(Redis) + 서버리스 VPC 커넥터"
  gcloud redis instances describe "$REDIS_INSTANCE" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud redis instances create "$REDIS_INSTANCE" --size=1 --region "$REGION" --redis-version=redis_7_0 --project "$PROJECT_ID"
  gcloud compute networks vpc-access connectors describe "$VPC_CONNECTOR" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud compute networks vpc-access connectors create "$VPC_CONNECTOR" --region "$REGION" --range 10.8.0.0/28 --project "$PROJECT_ID"

  log "카드 결과 공유용 Cloud Storage 버킷(인스턴스가 여러 개여도 다운로드 가능, 7일 뒤 자동 삭제)"
  gcloud storage buckets describe "gs://${PROJECT_ID}-aidul-reports" --project "$PROJECT_ID" >/dev/null 2>&1 || {
    gcloud storage buckets create "gs://${PROJECT_ID}-aidul-reports" --location "$REGION" --uniform-bucket-level-access \
      --public-access-prevention --project "$PROJECT_ID"
    printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":7}}]}' > /tmp/aidul-lifecycle.json
    gcloud storage buckets update "gs://${PROJECT_ID}-aidul-reports" --lifecycle-file=/tmp/aidul-lifecycle.json
  }
  gcloud storage buckets add-iam-policy-binding "gs://${PROJECT_ID}-aidul-reports" \
    --member "serviceAccount:${SA_EMAIL}" --role roles/storage.objectUser >/dev/null

  log "비밀값(Secret Manager) — 대화형으로 입력받아 저장(이미 있으면 Enter 로 그대로)"
  openssl rand -hex 32 | secret_create_once aidul-jwt-secret
  openssl rand -hex 24 | secret_create_once aidul-api-keys
  for s in aidul-openai-api-key aidul-data-go-kr-key aidul-careernet-key aidul-kosis-key; do
    prompt_secret "$s" "$s 값(없거나 그대로 두려면 Enter)" unset
  done
  prompt_secret "$DEMO_SECRET" "$DEMO_SECRET 값(팀원 데모 계정 '아이디:비밀번호' 콤마 구분, 예: demo:…,demo1:…  그대로·없으면 Enter)" none
}

build() {
  log "이미지 빌드·푸시(Cloud Build): $IMAGE (업로드 제외 목록: .gcloudignore)"
  gcloud builds submit --project "$PROJECT_ID" --region "$REGION" --tag "$IMAGE" .
  printf '%s\n' "$IMAGE" > "$LAST_IMAGE_FILE"   # deploy 가 같은 이미지를 쓰도록 기록(태그는 시각이라 다시 계산하면 달라짐)
  log "다음: $0 deploy (이 이미지로 배포 — 다른 PC 에서는 TAG=${TAG})"
}

deploy() {
  local DEPLOY_IMG CORS HOSTS PROF
  local -a SIZE
  DEPLOY_IMG="$(deploy_image)"
  CORS="$(keep_or_default CORS_ORIGINS "$(default_cors)")"
  [[ -n "$CORS" ]] || die "CORS_ORIGINS 를 정하지 못했어요 → export CORS_ORIGINS=https://서비스주소"
  # 허용 호스트: 지금 값 유지(예전에는 다시 배포하면 *.run.app 로 돌아감) + CORS 의 직접 도메인 자동 포함
  HOSTS="$(merge_cors_hosts "$(keep_or_default ALLOWED_HOSTS '*.run.app')" "$CORS")"
  PROF="$(resolve_profile)"
  mapfile -t SIZE < <(profile_flags "$PROF")
  log "배포 이미지: $DEPLOY_IMG · CORS_ORIGINS: $CORS · ALLOWED_HOSTS: $HOSTS"
  log "배포 프로필 ${PROF}: $(profile_desc "$PROF")"
  REDIS_HOST="$(gcloud redis instances describe "$REDIS_INSTANCE" --region "$REGION" --project "$PROJECT_ID" --format='value(host)')"
  SQL_CONN="${PROJECT_ID}:${REGION}:${SQL_INSTANCE}"
  ensure_demo_secret
  DEMO_VER="$(demo_secret_version)"
  # 다시 배포해도 바뀌지 않도록 지금 서비스 값을 이어받음(처음이면 약한 비밀번호 허용 + 30일 기한)
  DEMO_WEAK="$(keep_or_default DEMO_ALLOW_WEAK_PASSWORD true)"
  DEMO_EXPIRE="$(keep_or_default DEMO_ACCOUNTS_EXPIRE_AT "$(days_later 30)")"
  OPS_USERS="$(keep_or_default OPS_USERNAMES "")"
  # 로그인 속도 제한(IP 당). 팀원 여러 명이 같은 사무실(같은 공인 IP)에서 한꺼번에 로그인해도 막히지 않게 10/분.
  # 무차별 대입은 계정별 잠금(5번 실패 → 10분)이 먼저 막습니다.
  LOGIN_LIMIT="$(keep_or_default RATE_LIMIT_LOGIN "10/minute")"
  log "데모 계정: 시크릿 ${DEMO_SECRET} 버전 ${DEMO_VER} · 약한 비밀번호 허용=${DEMO_WEAK} · 사용 기한=${DEMO_EXPIRE}"
  log "Cloud Run 배포: $SERVICE"
  gcloud run deploy "$SERVICE" \
    --project "$PROJECT_ID" --region "$REGION" --image "$DEPLOY_IMG" \
    --service-account "$SA_EMAIL" \
    --port 8080 --concurrency 40 --timeout 60 "${SIZE[@]}" \
    --execution-environment gen2 --no-cpu-throttling \
    --add-volume "name=reports,type=cloud-storage,bucket=${PROJECT_ID}-aidul-reports" \
    --add-volume-mount "volume=reports,mount-path=/app/reports" \
    --allow-unauthenticated \
    --add-cloudsql-instances "$SQL_CONN" \
    --vpc-connector "$VPC_CONNECTOR" --vpc-egress private-ranges-only \
    --set-env-vars "^@^ENV=production@LOG_JSON=true@USE_MYSQL=true@MYSQL_USER=aidul@MYSQL_DATABASE=aidul@MYSQL_UNIX_SOCKET=/cloudsql/${SQL_CONN}@REDIS_URL=redis://${REDIS_HOST}:6379/0@JOB_RUNNER=background@LLM_PROVIDER=auto@DEMO_PASSWORD=@DEMO_ACCOUNTS_VERSION=${DEMO_VER}@DEMO_ALLOW_WEAK_PASSWORD=${DEMO_WEAK}@DEMO_ACCOUNTS_EXPIRE_AT=${DEMO_EXPIRE}@TRUSTED_PROXY_HOPS=1@RATE_LIMIT_LOGIN=${LOGIN_LIMIT}@OPS_USERNAMES=${OPS_USERS}@ALLOWED_HOSTS=${HOSTS}@CORS_ORIGINS=${CORS}@DEPLOY_PROFILE=${PROF}" \
    --set-secrets "MYSQL_PASSWORD=aidul-mysql-password:latest,JWT_SECRET=aidul-jwt-secret:latest,API_KEYS=aidul-api-keys:latest,OPENAI_API_KEY=aidul-openai-api-key:latest,DATA_GO_KR_SERVICE_KEY=aidul-data-go-kr-key:latest,CAREERNET_API_KEY=aidul-careernet-key:latest,KOSIS_API_KEY=aidul-kosis-key:latest,DEMO_ACCOUNTS=${DEMO_SECRET}:${DEMO_VER}"
  URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  log "배포 완료: $URL"
  curl -fsS --max-time 120 "$URL/healthz" && echo
  log "운영에서는 /docs 가 404 여야 합니다:"; curl -s --max-time 60 -o /dev/null -w '%{http_code}\n' "$URL/docs"
  verify_login || { log "⚠ 데모 계정 로그인 확인 실패 — 팀원에게 알리기 전에 docs/DEMO_ACCOUNTS.md '문제 해결'을 보세요."; return 1; }
}

demo_accounts() {  # 계정 넣기·바꾸기: 새 시크릿 버전 → 그 버전으로 고정한 새 리비전 → 로그인 확인
  ensure_demo_secret
  local value="${DEMO_ACCOUNTS:-}" counts ok bad weak ver weak_flag expire ops_users weak_ops
  if [[ -z "$value" ]]; then
    read -r -s -p "데모 계정('아이디:비밀번호' 콤마 구분, 예: demo:0000,demo1:0000 — 화면에 보이지 않음): " value; echo
  fi
  counts="$(printf '%s' "$value" | check_demo_accounts)"; read -r ok bad weak <<<"$counts"
  if [[ "$bad" != "0" ]]; then echo "형식이 틀린 항목이 ${bad}개 있어요('아이디:비밀번호', 아이디는 영문·숫자 2~40자). 아무것도 바꾸지 않았어요." >&2; exit 2; fi
  if [[ "$ok" == "0" && "$value" != "none" ]]; then echo "계정이 0개예요. 모두 끄려면 DEMO_ACCOUNTS=none 으로 실행하세요." >&2; exit 2; fi
  weak_flag="$(keep_or_default DEMO_ALLOW_WEAK_PASSWORD true)"
  ops_users="$(keep_or_default OPS_USERNAMES "")"   # 운영 정보 탭 계정(셸에서 주면 바꿈, 아니면 지금 값 유지)
  weak_ops="$(printf '%s' "$value" | weak_ops_overlap "$ops_users")"
  if [[ -n "$weak_ops" ]]; then
    log "⚠ 약한 비밀번호 계정 ${weak_ops} 이(가) OPS_USERNAMES 에 있어 운영 정보 탭(연동 상태·웹크롤러·공공 데이터)이 열려요."
    log "  운영 탭은 강한 비밀번호 계정으로: 목록에 ops:<무작위>(python3 -c \"import secrets;print(secrets.token_urlsafe(15))\") 를 넣고 OPS_USERNAMES=ops $0 demo-accounts"
  fi
  expire="${DEMO_ACCOUNTS_EXPIRE_AT:-}"
  if [[ -z "$expire" ]]; then
    expire="$(keep_or_default DEMO_ACCOUNTS_EXPIRE_AT "$(days_later 30)")"
    if [[ -t 0 ]]; then
      read -r -p "사용 기한(YYYY-MM-DD, 'none'=기한 없음) [${expire}]: " answer
      expire="${answer:-$expire}"
    fi
  fi
  if [[ "$weak" != "0" ]]; then
    log "⚠ 약한 비밀번호 계정 ${weak}개(예: 0000) — 공개 주소에서는 누구나 시도할 수 있어요. 허용=${weak_flag}, 기한=${expire}"
  fi
  printf '%s' "$value" | secret_upsert "$DEMO_SECRET"
  ver="$(demo_secret_version)"
  log "Cloud Run 새 리비전(시크릿 ${DEMO_SECRET}:${ver} 고정, 계정 ${ok}개)"
  gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --update-secrets "DEMO_ACCOUNTS=${DEMO_SECRET}:${ver}" \
    --update-env-vars "^@^DEMO_ACCOUNTS_VERSION=${ver}@DEMO_ALLOW_WEAK_PASSWORD=${weak_flag}@DEMO_ACCOUNTS_EXPIRE_AT=${expire}@TRUSTED_PROXY_HOPS=1@OPS_USERNAMES=${ops_users}"
  verify_login
}

demo_expiry() {  # 사용 기한만 바꾸기(계정·비밀번호 그대로)
  local expire="${DEMO_ACCOUNTS_EXPIRE_AT:?DEMO_ACCOUNTS_EXPIRE_AT=YYYY-MM-DD(또는 none) 를 지정하세요}"
  log "데모 계정 사용 기한 → ${expire}"
  gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --update-env-vars "DEMO_ACCOUNTS_EXPIRE_AT=${expire}"
  verify_login
}

scale() {  # 크기만 바꾸기(이미지·설정 그대로, 새 리비전) — 발표 전날 prod, 끝나면 demo
  local prof
  local -a size
  [[ -n "${PROFILE:-}" ]] || die "PROFILE 을 앞에 붙이세요(한 줄에 하나): PROFILE=prod $0 scale  또는  PROFILE=demo $0 scale" 2
  [[ -n "$(current_image)" ]] || die "서비스 $SERVICE 가 아직 없어요 → $0 deploy" 2
  prof="$(resolve_profile)"
  mapfile -t size < <(profile_flags "$prof")
  log "크기 바꾸기 → ${prof}: $(profile_desc "$prof")"
  gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" "${size[@]}" \
    --update-env-vars "DEPLOY_PROFILE=${prof}"
  status
}

case "$CMD" in
  help|-h|--help) usage ;;
  install-gcloud) install_gcloud ;;
  doctor) doctor ;;
  status|setup|build|deploy|all|scale|demo-accounts|demo-expiry|verify-login)
    init_project
    case "$CMD" in
      status) status ;;
      setup) setup ;;
      build) build ;;
      deploy) deploy ;;
      all) setup; build; deploy ;;
      scale) scale ;;
      demo-accounts) demo_accounts ;;
      demo-expiry) demo_expiry ;;
      verify-login) verify_login ;;
    esac ;;
  *) usage >&2; die "모르는 명령: $CMD" 2 ;;
esac
