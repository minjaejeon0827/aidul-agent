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
# 2026-12-16 오후 개선(build 가 403 'compute@developer… does not have storage.objects.get access'):
#   - 원인: 2024년 5~6월 이후 새 프로젝트의 Cloud Build 는 계정을 지정하지 않으면 Compute Engine 기본 계정으로 빌드하는데,
#     이 프로젝트에서는 그 계정에 소스 업로드 버킷(PROJECT_ID_cloudbuild)을 읽을 권한이 없었음
#   - 빌드 전용 계정(aidul-build)으로 빌드: 소스·로그 버킷 하나(PROJECT_ID-aidul-build, 서울 리전) + 이미지 저장소 쓰기 + 로그 쓰기만
#     (기본 계정에 넓은 권한을 더 주지 않음 — 최소 권한). build 가 처음이면 만들고, 권한이 퍼지기를 기다린 뒤 빌드
#   - build 실패 출력을 읽어 '권한이 아직 퍼지는 중'이면 한 번만 다시, 아니면 고칠 한 줄을 보여 줌
#   - doctor 6/8 에 빌드 계정·Cloud SQL 직접 접속(허용 네트워크) 점검
# 2026-12-16 저녁 개선(deploy 가 'failed to start and listen on the port defined … PORT=8080'):
#   - 원인 ①: setup 에서 Enter 를 누른 외부 키 시크릿 값 'unset' 을 그대로 연결 → 앱은 'unset' 을 진짜 OpenAI 키로 알고
#     시작할 때 임베딩을 호출 → 401 → 앱 시작 실패 → uvicorn 이 'Child process failed to start, stopping the parent' 로 종료
#     → 키 시크릿은 값이 있을 때만 연결하고, 없으면 빈 값(앱은 '키 없음' = 오프라인 엔진)
#   - 원인 ②: 이미지가 워커 2개 고정 — 워커 1개 ≈ 1.1 GiB 라 2 GiB 인스턴스에서 한도에 닿음(측정 2.0 GiB), 1 vCPU 에서는
#     부모가 느린 워커를 '응답 없음'으로 죽였다 살리기를 반복 → 워커 수를 프로필로(demo 1개·2 GiB, prod 2개·4 GiB), 시작 CPU 부스트
#   - 다음 함정: 버킷 마운트(/app/reports)는 기본 root 소유라 앱 사용자(uid 10001)가 카드 PNG 를 못 씀 → mount-options uid/gid
#   - 배포가 실패하면 그 리비전의 로그를 읽어 원인 안내(run_logs.py), logs 명령 추가
#   - 예전 시작 명령으로 만든 이미지(.last_image 에 start-contract 없음)는 deploy 전에 build 다시 안내
# 2026-12-17 개선(ops 계정 「연동 상태」: Celery 사용 안 함 · MCP 문제 있음 · 웹크롤러 사용 안 함 · 키 3개 비어 있음):
#   - 공통 원인: Cloud Run 은 내 PC 의 backend/.env 를 읽지 않음(업로드·이미지에서 제외). 운영 설정은 이 스크립트의
#     --set-env-vars 와 Secret Manager 에서만 옴 → .env 를 고쳐도 운영은 그대로
#   - 외부 키 7개(OpenAI·공공데이터·KOSIS·커리어넷·생활법령·국립중앙도서관·열린국회정보): keys 명령이 .env 의 값을
#     Secret Manager 로 옮김(값은 표준 입력으로만, 화면·명령줄에 없음) → deploy 가 값 있는 것만 연결
#   - Celery: Cloud Run 에는 워커 서버가 없어 JOB_RUNNER=background 였음 → 같은 컨테이너에 Celery 워커(scripts/serve.py),
#     JOB_RUNNER=auto · CELERY_BROKER_URL=Memorystore DB 1. 워커 메모리(약 0.5 GiB)만큼 demo 메모리 2 → 3 GiB
#   - MCP: 서비스 키를 API_KEYS 시크릿으로 연결하고 컨테이너 안에서 MCP 서버를 잠깐 띄워 FastAPI 왕복 점검(MCP_CHECK=true)
#   - 웹크롤러: 웹 이미지에는 크롬·수집기가 없음(의도) → crawler 명령이 수집 전용 Cloud Run Job + 스케줄러를 만들고
#     한 번 실행한 뒤 웹 서비스에 Job 이름을 알려 줌(「연동 상태」가 Job 의 기록을 보여 줌)
# 2026-12-18 오후 개선(egress 가 '/healthz 확인 실패: HTTPError → 되돌렸어요'로 끝나 공공 Open API 시간 초과가 계속됨):
#   - 원인: Cloud Run 은 'z 로 끝나는 주소' 일부를 예약 — /healthz 는 Google 프런트엔드가 404 로 답하고 컨테이너에 닿지 않음
#     (Cloud Run 공식 문서 '알려진 문제 — 예약된 URL 경로'). 그래서 '바꾼 뒤 DB·Redis 확인'이 늘 실패 → 늘 공유 풀로 되돌림.
#     한 번 되돌리면 서비스 값이 EGRESS_MODE=shared 라 deploy 를 다시 해도 공유 풀 그대로였음
#   - 확인 주소를 /health(같은 응답, 새 이미지)로. egress 는 바꾸기 '전에' 지금 서비스를 먼저 확인(예전 이미지라 /health 가
#     없으면 아무것도 바꾸지 않고 'build → deploy 먼저'), 바꾼 뒤 확인은 몇 번 다시 시도하고 실패하면 HTTP 상태까지 보여 줌
#   - doctor: 고정 IP 는 준비됐는데 서비스가 공유 풀이면 ○ 대신 △ + 'egress'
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
BUILD_SA_NAME="${BUILD_SA_NAME:-aidul-build}"   # 빌드 전용 계정(2026-12-16 오후) — Compute Engine 기본 계정 대신
TAG_GIVEN="${TAG:-}"                       # 지정하면 build·deploy 모두 이 태그
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_REPO="" IMAGE="" SA_EMAIL=""         # init_project 가 PROJECT_ID 확인 뒤 채움
BUILD_SA_EMAIL="" BUILD_BUCKET=""          # init_project 가 채움(빌드 계정·소스/로그 버킷)
BUILD_IAM_FRESH=0                          # 이번 실행에서 빌드 계정 권한을 새로 줬으면 1(퍼지기를 기다려야 함)
BUILD_IAM_WAIT="${BUILD_IAM_WAIT:-120}"    # 새 권한이 퍼지기를 기다리는 초(구글 안내: 보통 2분, 길면 7분 이상)
IAM_RETRY_WAIT="${IAM_RETRY_WAIT:-5}"      # 막 만든 계정이 아직 안 보일 때 다시 시도 간격의 시작(5→10→20→40초)
DEMO_SECRET="${DEMO_SECRET:-aidul-demo-accounts}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
LAST_IMAGE_FILE="$SCRIPT_DIR/.last_image"  # build 가 올린 이미지(저장소에 올리지 않음 — .gitignore)
# 이미지의 시작 명령 버전(Dockerfile CMD 가 UVICORN_WORKERS 를 읽는가). build 가 .last_image 둘째 줄에 기록, deploy 가 확인
START_CONTRACT="start-contract=3"          # 3 = scripts/serve.py(uvicorn + 같은 컨테이너 Celery 워커, 2026-12-17)
RUN_UID="${RUN_UID:-10001}"               # 컨테이너 실행 사용자(Dockerfile 의 useradd --uid 와 같아야 함 — 시험으로 확인)
# 값이 없어도 되는 외부 키: 앱 환경 변수=시크릿 이름. setup 에서 Enter 면 시크릿 값이 'unset'(Secret Manager 는 빈 값을 못 둠).
# 앱은 'unset' 도 '키 있음'으로 알기 때문에, 값이 있을 때만 시크릿을 연결하고 없으면 빈 값으로 둠(2026-12-16 저녁)
OPTIONAL_KEY_SECRETS=(
  OPENAI_API_KEY=aidul-openai-api-key
  DATA_GO_KR_SERVICE_KEY=aidul-data-go-kr-key
  CAREERNET_API_KEY=aidul-careernet-key
  KOSIS_API_KEY=aidul-kosis-key
  EASYLAW_API_KEY=aidul-easylaw-key            # 생활법령 공동활용(11) — 2026-12-17 추가
  NL_CERT_KEY=aidul-nl-cert-key                # 국립중앙도서관 ISBN(14) — 2026-12-17 추가
  ASSEMBLY_API_KEY=aidul-assembly-key          # 열린국회정보(15·17·18) — 2026-12-17 추가
)
KEYS_ENV_FILE="${KEYS_ENV_FILE:-$ROOT_DIR/backend/.env}"   # keys 명령이 읽는 내 PC 의 .env(운영 서버는 이 파일을 읽지 않음)
CRAWLER_JOB="${CRAWLER_JOB:-aidul-crawler}"               # 웹크롤러 수집 전용 Cloud Run Job(crawler_job.sh 와 같은 이름)
CRAWLER_SCHEDULE="${CRAWLER_SCHEDULE:-*/10 0-5 * * *}"     # 화면 안내용(실제 스케줄은 crawler_job.sh 가 Cloud Scheduler 에)
CELERY_CONCURRENCY="${CELERY_CONCURRENCY:-2}"             # 같은 컨테이너 Celery 워커의 동시 작업 수(스레드)
# 나가는 IP(2026-12-17 오후): Cloud Run 은 기본으로 Google 공유 IP 풀에서 인터넷에 나감. 공공데이터포털(apis.data.go.kr)·
# KOSIS·생활법령(open.easylaw.go.kr)·열린국회정보는 이런 IP(해외·클라우드 공유 풀로 분류)를 막아 '응답 시간 초과'가 됨(내 PC 는 국내 IP 라 정상).
# → 서울 리전 고정 IP + Cloud NAT 로 나가게(egress 명령). NAT 는 '숨은 서브넷'(커넥터를 --range 로 만든 경우)을 못 보므로
#   전용 서브넷에 새 커넥터를 만듦. 예전 커넥터(aidul-connector)는 공유 풀로 되돌릴 때를 위해 남겨 두고 egress-cleanup 으로 지움
EGRESS="${EGRESS:-}"                                        # static | shared — 비우면 서비스의 지금 값(EGRESS_MODE) 유지
EGRESS_SUBNET="${EGRESS_SUBNET:-aidul-egress-subnet}"
EGRESS_RANGE="${EGRESS_RANGE:-10.8.1.0/28}"                # 커넥터 전용 /28(기존 커넥터 10.8.0.0/28·default 자동 서브넷과 겹치지 않음)
EGRESS_CONNECTOR="${EGRESS_CONNECTOR:-aidul-egress}"
EGRESS_IP_NAME="${EGRESS_IP_NAME:-aidul-egress-ip}"
EGRESS_ROUTER="${EGRESS_ROUTER:-aidul-router}"
EGRESS_NAT="${EGRESS_NAT:-aidul-nat}"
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
  storage.googleapis.com               # 카드 결과 버킷 · 빌드 소스/로그 버킷
  logging.googleapis.com               # 빌드 로그(Cloud Logging) — 새 프로젝트는 보통 켜져 있음, 2026-12-16 오후 추가
)
# 빌드에 필요한 API(REQUIRED_APIS 의 일부) — build 가 꺼진 것만 켬(setup 을 예전 스크립트로 했어도 build 만 다시 하면 되게)
BUILD_APIS=(cloudbuild.googleapis.com artifactregistry.googleapis.com storage.googleapis.com iam.googleapis.com
            cloudresourcemanager.googleapis.com logging.googleapis.com)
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

missing_apis() {  # 아직 꺼진 API(인자로 준 목록, 없으면 REQUIRED_APIS — 한 줄에 하나). load_enabled_apis 뒤에 부름
  local a
  local -a want=("$@")
  ((${#want[@]})) || want=("${REQUIRED_APIS[@]}")
  if [[ "$ENABLED_APIS" == "?" ]]; then printf '%s\n' "${want[@]}"; return 0; fi
  for a in "${want[@]}"; do api_on "$a" || printf '%s\n' "$a"; done
}

section() { printf ' ─ %s\n' "$1"; }  # doctor 단계 표시(어디서 멈췄는지 바로 보이게)

usage() {  # 명령은 한 줄에 하나씩(셸에서 '|' 는 파이프라 'a | b' 로 적지 않음)
  cat <<'EOF'
사용법 — Ubuntu(WSL)·리눅스·맥·Cloud Shell 의 bash 터미널에서(프롬프트가 '$' 로 끝나는 창)
  ./deploy/gcp/deploy.sh install-gcloud   (처음 한 번) Ubuntu 에 gcloud 설치(공식 apt 저장소·서명 확인)
  ./deploy/gcp/deploy.sh doctor           배포 전 점검(아무것도 바꾸지 않음)
  ./deploy/gcp/deploy.sh setup            API·DB·Redis·비밀값 만들기(처음 한 번, 10~20분)
  ./deploy/gcp/deploy.sh build            Cloud Build 로 이미지 만들기(빌드 전용 계정 — 처음이면 계정을 만들고 2분 기다림)
  ./deploy/gcp/deploy.sh build-account    빌드 전용 계정만 준비(crawler_job.sh build·CI 트리거 전에)
  ./deploy/gcp/deploy.sh keys             backend/.env 의 외부 API 키 7개 → Secret Manager(값은 화면에 안 나옴), 다음 deploy 때 연결
  ./deploy/gcp/deploy.sh crawler          웹크롤러 수집 전용 Cloud Run Job·스케줄러 만들기 → 한 번 실행 → 「연동 상태」에 연결
  ./deploy/gcp/deploy.sh deploy           Cloud Run 배포 → /health → 데모 계정 로그인 확인
  ./deploy/gcp/deploy.sh egress           서울 고정 IP(Cloud NAT)로 나가게 — 기관 Open API 가 '응답 시간 초과'일 때(한 번, 5~10분)
  ./deploy/gcp/deploy.sh egress-cleanup   고정 IP 로 옮긴 뒤 더 쓰지 않는 예전 커넥터 지우기(매달 VM 2대 요금 절약)
  ./deploy/gcp/deploy.sh demo-accounts    데모 계정 넣기·바꾸기(화면에 안 보이게 입력)
  ./deploy/gcp/deploy.sh verify-login     데모 계정 로그인 다시 확인
  ./deploy/gcp/deploy.sh status           지금 주소·리비전·프로필·/health
  ./deploy/gcp/deploy.sh logs             최근 리비전 로그 + 원인 안내(배포가 실패했을 때)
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
  derive_names
}

derive_names() {  # PROJECT_ID 로 정해지는 이름들(init_project·doctor 공통)
  IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}"
  IMAGE="${IMAGE_REPO}:${TAG}"               # build 가 새로 올릴 이미지
  SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
  BUILD_SA_EMAIL="${BUILD_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
  BUILD_BUCKET="${PROJECT_ID}-aidul-build"   # 빌드 소스(source/)·로그(logs/) — 서울 리전, 오래된 것은 자동 삭제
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

profile_flags() {  # $1 → gcloud run 크기 옵션(한 줄에 하나). 워커 1개 ≈ 1.1 GiB(측정) → 메모리는 워커 수에 맞춤(2026-12-16 저녁)
  case "$1" in
    demo) printf '%s\n' --min-instances 0 --max-instances 3 --cpu 1 --memory 3Gi --cpu-boost ;;   # 웹 1.1 + Celery 워커 0.5 GiB(12-17)
    prod) printf '%s\n' --min-instances 1 --max-instances 10 --cpu 2 --memory 4Gi --cpu-boost ;;
  esac
}

profile_workers() {  # $1 → uvicorn 워커 수(vCPU 당 1개 — 1 vCPU 에 2개면 시작이 느려 부모가 워커를 죽였다 살리기를 반복)
  case "$1" in
    demo) printf '1' ;;
    prod) printf '2' ;;
  esac
}

profile_desc() {
  case "$1" in
    demo) printf '0~3대·1 vCPU·3GiB·웹 워커 1개+Celery 워커 — 요청이 없으면 0대(쓸 때만 과금), 쉬었다 첫 접속은 수십 초 걸릴 수 있음' ;;
    prod) printf '1~10대·2 vCPU·4GiB·웹 워커 2개+Celery 워커 — 항상 1대 켜짐(바로 응답, 24시간 과금)' ;;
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

secret_has_value() {  # $1 시크릿의 최신 값이 '진짜 값'이면 0. 빈 값·unset·none 은 자리표시(1). 값은 변수·화면에 남기지 않고 바로 판정
  gq secrets versions access latest --secret "$1" --project "$PROJECT_ID" 2>/dev/null | \
    python3 -c 'import sys; v = sys.stdin.read().strip(); sys.exit(0 if v and v.lower() not in ("unset", "none", "-") else 1)'
}

secret_single_key() {  # $1 시크릿의 최신 값이 키 하나(콤마 없음)면 0 — API_KEYS 를 MCP 서비스 키로도 쓸 수 있는지(값은 출력 안 함)
  gq secrets versions access latest --secret "$1" --project "$PROJECT_ID" 2>/dev/null | \
    python3 -c 'import sys; v = sys.stdin.read().strip(); sys.exit(0 if v and "," not in v else 1)'
}

key_secret_plan() {  # 외부 키마다 '연결(secret)' 또는 '빈 값(empty)' + 상태 — 출력: "환경변수 시크릿 secret|empty 상태" 한 줄씩
  # 상태(sync_keys.py plan): gcp·same·differ = GCP 에 진짜 값 있음 / local = backend/.env 에만 / bad-local·none = 없음
  local env name state out
  if ! out="$(python3 "$SCRIPT_DIR/sync_keys.py" --project "$PROJECT_ID" --env-file "$KEYS_ENV_FILE" --mode plan \
               "${OPTIONAL_KEY_SECRETS[@]}" </dev/null 2>/dev/null)"; then
    out=""   # 판정 도구가 실패하면 예전 방식(시크릿마다 값 판정)으로
    local pair
    for pair in "${OPTIONAL_KEY_SECRETS[@]}"; do
      if secret_has_value "${pair#*=}"; then out+="${pair%%=*} ${pair#*=} gcp"$'\n'; else out+="${pair%%=*} ${pair#*=} none"$'\n'; fi
    done
  fi
  while read -r env name state; do
    [[ -n "$env" ]] || continue
    case "$state" in
      gcp|same|differ) printf '%s %s secret %s\n' "$env" "$name" "$state" ;;
      *) printf '%s %s empty %s\n' "$env" "$name" "$state" ;;
    esac
  done <<<"$out"
}

key_flags() {  # 'key-flags' 명령(crawler_job.sh 가 씀): 외부 키 연결 인자 — 이름만 출력(값 없음)
  local env name mode _state secrets_part="" empty_part=""
  while read -r env name mode _state; do
    if [[ "$mode" == secret ]]; then secrets_part+=",${env}=${name}:latest"; else empty_part+="@${env}="; fi
  done < <(key_secret_plan)
  printf 'secrets=%s\nempty=%s\n' "$secrets_part" "$empty_part"
}

add_host() {  # ALLOWED_HOSTS($1)에 $2 가 없으면 덧붙임
  if [[ ",$1," == *",$2,"* ]]; then printf '%s' "$1"; else printf '%s,%s' "$1" "$2"; fi
}

crawler_job_exists() { gq run jobs describe "$CRAWLER_JOB" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; }

connector_exists() { gq compute networks vpc-access connectors describe "$1" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; }

egress_ip() {  # 예약한 서울 고정 IP(없으면 빈 문자열) — 비밀값이 아님(기관에 등록 요청할 때 쓰는 주소)
  gq compute addresses describe "$EGRESS_IP_NAME" --region "$REGION" --project "$PROJECT_ID" --format='value(address)' 2>/dev/null || true
}

egress_ready() {  # 고정 IP 로 나갈 준비(전용 커넥터 READY + Cloud NAT)가 끝났으면 0
  local state
  state="$(gq compute networks vpc-access connectors describe "$EGRESS_CONNECTOR" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(state)' 2>/dev/null || true)"
  [[ "$state" == READY ]] || return 1
  gq compute routers nats describe "$EGRESS_NAT" --router "$EGRESS_ROUTER" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1
}

base_connector() {  # 공유 풀로 나갈 때(Redis 등 내부 주소만 커넥터로) 쓸 커넥터: 예전 커넥터 → 지웠으면 고정 IP 용 커넥터
  if connector_exists "$VPC_CONNECTOR" || ! connector_exists "$EGRESS_CONNECTOR"; then echo "$VPC_CONNECTOR"; else echo "$EGRESS_CONNECTOR"; fi
}

egress_mode() {  # 이번 배포의 나가는 길: static(고정 IP) | shared(공유 풀). EGRESS → 서비스의 지금 값 → 준비됐으면 static
  local asked="${EGRESS:-$(current_env EGRESS_MODE)}"
  if [[ "$asked" != shared ]] && egress_ready; then echo static; else echo shared; fi
}

egress_flags() {  # 'egress-flags' 명령(crawler_job.sh 가 씀): connector=… · egress=… · ip=… 한 줄씩(비밀값 없음)
  if [[ "$(egress_mode)" == static ]]; then
    printf 'connector=%s\negress=all-traffic\nip=%s\n' "$EGRESS_CONNECTOR" "$(egress_ip)"
  else
    printf 'connector=\negress=\nip=\n'
  fi
}

service_health() {  # $1 서비스 주소, $2 시도 횟수(기본 1) → /health 가 ok·mysql·redis 면 0, 확인 주소 없음(예전 이미지) 3, 그 밖 1
  # /healthz 가 아니라 /health(2026-12-18 오후): Cloud Run 은 'z 로 끝나는 주소'를 예약해 /healthz 는 컨테이너에 닿지 않고 404
  python3 - "$1" "${2:-1}" <<'PY'
import json, sys, time, urllib.error, urllib.request
base, tries = sys.argv[1].rstrip("/"), max(int(sys.argv[2]), 1)
code = 1
for attempt in range(1, tries + 1):
    try:
        with urllib.request.urlopen(base + "/health", timeout=60) as res:  # nosec B310 — 배포한 서비스 주소(https)
            data = json.load(res)
        comp = data.get("components") or {}
        print(f"  /health: status={data.get('status')} · store={comp.get('store')} · session_store={comp.get('session_store')}")
        if data.get("status") == "ok" and comp.get("store") == "mysql" and comp.get("session_store") == "redis":
            sys.exit(0)
        code = 1
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print("  /health 404 — 이 이미지에는 확인 주소(/health)가 없어요(이 패치 전 이미지)")
            sys.exit(3)
        print(f"  /health 확인 실패: HTTP {exc.code}")
        code = 1
    except Exception as exc:  # 연결 실패·JSON 아님 — 이유 종류만(주소·값 없음)
        print(f"  /health 확인 실패: {type(exc).__name__}")
        code = 1
    if attempt < tries:
        time.sleep(5 * attempt)  # 새 리비전이 막 트래픽을 받기 시작한 순간의 일시 오류 대비
sys.exit(code)
PY
}

egress() {  # 'egress' 명령: 서울 고정 IP(Cloud NAT)로 나가게 → 웹 서비스·수집 Job 을 옮기고 /health 로 DB·Redis 확인
  local cur ip url rc
  cur="$(current_image)"
  [[ -n "$cur" ]] || die "아직 배포된 서비스가 없어요 → 먼저 $0 deploy" 2
  url="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  # 바꾸기 '전에' 확인 도구가 동작하는지 먼저(2026-12-18 오후) — 예전에는 바꾼 뒤에야 확인이 안 된다는 걸 알고 되돌렸음
  log "0/6 지금 서비스 확인(/health — Cloud Run 은 /healthz 같은 'z 로 끝나는 주소'를 예약해 컨테이너에 닿지 않아요)"
  rc=0; service_health "$url" 2 || rc=$?
  if [[ "$rc" == 3 ]]; then
    die "지금 서비스 이미지에는 확인 주소(/health)가 없어 바꾼 뒤 DB·Redis 를 확인할 수 없어요 → 먼저 $0 build → $0 deploy 를 한 줄씩, 그 뒤 $0 egress (아무것도 바꾸지 않았어요)" 2
  elif [[ "$rc" != 0 ]]; then
    die "지금 서비스가 정상이 아니라 나가는 길을 바꾸지 않았어요 → $0 logs 로 원인 확인 뒤 다시" 1
  fi
  enable_apis compute.googleapis.com vpcaccess.googleapis.com
  log "1/6 고정 IP 용 서브넷 ${EGRESS_SUBNET}(${EGRESS_RANGE}, 비공개 Google 액세스 켬 — Google API 호출은 NAT 를 거치지 않게)"
  gq compute networks subnets describe "$EGRESS_SUBNET" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud compute networks subnets create "$EGRESS_SUBNET" --network default --region "$REGION" --range "$EGRESS_RANGE" \
      --enable-private-ip-google-access --project "$PROJECT_ID"
  log "2/6 서버리스 VPC 커넥터 ${EGRESS_CONNECTOR}(이 서브넷 · 2~3대 — 처음이면 2~3분)"
  connector_exists "$EGRESS_CONNECTOR" || \
    gcloud compute networks vpc-access connectors create "$EGRESS_CONNECTOR" --region "$REGION" --subnet "$EGRESS_SUBNET" \
      --min-instances 2 --max-instances 3 --project "$PROJECT_ID"
  log "3/6 서울 고정 외부 IP ${EGRESS_IP_NAME}"
  gq compute addresses describe "$EGRESS_IP_NAME" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud compute addresses create "$EGRESS_IP_NAME" --region "$REGION" --project "$PROJECT_ID"
  log "4/6 Cloud Router ${EGRESS_ROUTER}"
  gq compute routers describe "$EGRESS_ROUTER" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud compute routers create "$EGRESS_ROUTER" --network default --region "$REGION" --project "$PROJECT_ID"
  log "5/6 Cloud NAT ${EGRESS_NAT}(이 서브넷만 → 고정 IP · 커넥터 VM 당 포트 1024)"
  gq compute routers nats describe "$EGRESS_NAT" --router "$EGRESS_ROUTER" --region "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud compute routers nats create "$EGRESS_NAT" --router "$EGRESS_ROUTER" --region "$REGION" \
      --nat-custom-subnet-ip-ranges "$EGRESS_SUBNET" --nat-external-ip-pool "$EGRESS_IP_NAME" --min-ports-per-vm 1024 \
      --project "$PROJECT_ID"
  egress_ready || die "커넥터 ${EGRESS_CONNECTOR} 가 아직 READY 가 아니에요 — 2~3분 뒤 $0 egress 다시(만든 것은 그대로 둠)" 1
  ip="$(egress_ip)"
  log "6/6 웹 서비스를 고정 IP(${ip})로 — 모든 나가는 연결: 커넥터 → Cloud NAT → 인터넷"
  if ! gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
      --vpc-connector "$EGRESS_CONNECTOR" --vpc-egress all-traffic \
      --update-env-vars "^@^EGRESS_MODE=static@EGRESS_IP=${ip}"; then
    die "새 리비전이 켜지지 않아 예전 리비전이 그대로 서비스 중이에요(나가는 길은 바뀌지 않음) — $0 logs 로 원인 확인" 1
  fi
  if ! service_health "$url" 4; then   # 새 리비전이 막 켜진 직후 일시 오류 대비(5·10·15초 간격 4번)
    log "⚠ 고정 IP 로 바꾼 뒤 DB·Redis 확인 실패 — 공유 풀로 되돌립니다"
    gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
      --vpc-connector "$(base_connector)" --vpc-egress private-ranges-only --update-env-vars "^@^EGRESS_MODE=shared@EGRESS_IP="
    die "되돌렸어요(서비스는 예전처럼 동작). $0 logs 의 원인 안내와 docs/RUN_GUIDE.md §9 '고정 IP' 줄을 보세요" 1
  fi
  if crawler_job_exists; then
    log "수집 Job ${CRAWLER_JOB} 도 고정 IP 로(자동 발견의 외교부·국회 Open API 호출)"
    gcloud run jobs update "$CRAWLER_JOB" --region "$REGION" --project "$PROJECT_ID" \
      --vpc-connector "$EGRESS_CONNECTOR" --vpc-egress all-traffic
  fi
  log "완료: 나가는 IP = ${ip}(서울). 브라우저에서 ops 로그인 → 「연동 상태」 → 연동 점검하기"
  log "기관이 IP 등록을 요구하면 이 주소로 신청하세요(docs/templates/OPENAPI_IP_ALLOWLIST_REQUEST.md)"
  if connector_exists "$VPC_CONNECTOR"; then
    log "ℹ 예전 커넥터 ${VPC_CONNECTOR} 는 이제 쓰지 않아요(매달 VM 2대 요금). 며칠 써 보고 문제가 없으면: $0 egress-cleanup"
  fi
}

connector_state() {  # $1 커넥터의 상태: READY·CREATING·DELETING·ERROR … | NOT_FOUND(없음) | ?(조회 실패 — 없다고 보지 않음)
  local out
  if out="$(gq compute networks vpc-access connectors describe "$1" --region "$REGION" --project "$PROJECT_ID" --format='value(state)' 2>&1)"; then
    out="$(tail -n1 <<<"$out")"; printf '%s' "${out:-READY}"
  elif grep -qiE 'NOT_FOUND|not found|could not be found' <<<"$out"; then printf 'NOT_FOUND'
  else printf '?'; fi
}

connector_users() {  # 커넥터 $1 을 쓰는 이 리전의 Cloud Run 서비스·Job 이름(한 줄에 하나). 목록을 못 읽으면 3 — '안 쓴다'고 보지 않음
  local kind list
  for kind in services jobs; do
    list="$(gq run "$kind" list --region "$REGION" --project "$PROJECT_ID" --format=json 2>/dev/null)" || return 3
    python3 -c 'import json,sys
name, label = sys.argv[1:3]
def uses(o):
    if isinstance(o, dict):
        return any((k == "run.googleapis.com/vpc-access-connector" and str(v).rsplit("/", 1)[-1] == name) or uses(v) for k, v in o.items())
    return any(uses(v) for v in o) if isinstance(o, list) else False
try:
    rows = json.load(sys.stdin)
    if not isinstance(rows, list):
        raise ValueError
except ValueError:
    sys.exit(3)
for row in rows:
    if uses(row):
        print(label, (row.get("metadata") or {}).get("name", "?"))' "$1" "$([[ "$kind" == jobs ]] && echo '수집 Job' || echo '웹 서비스')" <<<"$list" || return 3
  done
}

cleanup_hint() {  # gcloud 오류($1) → 다음에 할 일 한 줄(구글 오류 문구를 우리말로)
  case "$1" in
    *PERMISSION_DENIED*|*"does not have permission"*|*"Required "*permission*)
      echo "지금 로그인한 계정에 커넥터를 지울 권한이 없어요 → 프로젝트 소유자가 실행하거나 '서버리스 VPC 액세스 관리자'(roles/vpcaccess.admin) 역할을 받으세요" ;;
    *Forbidden*|*"code: 7"*|*'"code": 7'*)
      echo "구글 쪽 서비스 계정이 커넥터 VM 을 지우지 못했어요 → 콘솔 → IAM → 'Google 제공 역할 부여 포함' 을 켜고 gcp-sa-vpcaccess 계정에 '서버리스 VPC 액세스 서비스 에이전트' 역할이 있는지 확인 뒤 다시" ;;
    *"in use"*|*"being used"*|*FAILED_PRECONDITION*)
      echo "아직 이 커넥터를 쓰는 곳이 있어요 → 콘솔 → VPC 네트워크 → 서버리스 VPC 액세스에서 커넥터를 눌러 '사용 중인 리소스' 확인" ;;
    *) echo "잠시 뒤 같은 명령을 다시 실행하세요(여러 번 해도 안전). 계속되면 위의 ERROR 줄을 그대로 전달해 주세요" ;;
  esac
}

egress_cleanup() {  # 'egress-cleanup' 명령: 아무도 쓰지 않는 예전 커넥터만 지움(요금 절약용 — 실패해도 서비스·수집은 그대로)
  local state users out rc=0 try
  [[ "$VPC_CONNECTOR" != "$EGRESS_CONNECTOR" ]] || die "지울 커넥터와 고정 IP 용 커넥터 이름이 같아요" 2
  log "1/3 예전 커넥터 ${VPC_CONNECTOR} 상태 확인"
  state="$(connector_state "$VPC_CONNECTOR")"
  case "$state" in
    NOT_FOUND) log "예전 커넥터 ${VPC_CONNECTOR} 는 이미 없어요 — 할 일이 없습니다"; return 0 ;;
    DELETING) log "이미 지워지는 중이에요 — 5분쯤 뒤 $0 egress-cleanup 을 다시 하면 '이미 없어요'가 나와요"; return 0 ;;
    "?") die "커넥터 상태를 읽지 못해 아무것도 지우지 않았어요 → gcloud auth login 으로 로그인 상태·네트워크를 확인한 뒤 다시(서비스에는 영향 없음)" 1 ;;
  esac
  log "2/3 아직 쓰는 곳이 있는지 확인(이 리전의 Cloud Run 서비스·Job 전부)"
  users="$(connector_users "$VPC_CONNECTOR")" || rc=$?
  # 목록을 읽지 못하면 '안 쓴다'고 보지 않고 멈춤(2026-12-24) — 예전에는 조회가 실패해도 지우기로 넘어갈 수 있었음
  [[ "$rc" == 0 ]] || die "쓰는 곳을 확인하지 못해 아무것도 지우지 않았어요 → 잠시 뒤 $0 egress-cleanup 다시(서비스에는 영향 없음)" 1
  if [[ -n "$users" ]]; then
    printf '%s\n' "$users" | sed 's/^/  사용 중: /'
    die "위 $(grep -c . <<<"$users")곳이 아직 ${VPC_CONNECTOR} 를 써요 — 먼저 $0 egress (수집 Job 이면 $0 crawler)" 2
  fi
  log "3/3 예전 커넥터 ${VPC_CONNECTOR} 지우기(2~5분 — 지금 서비스·수집은 ${EGRESS_CONNECTOR} 를 써서 멈추지 않아요)"
  for try in 1 2 3; do
    rc=0
    out="$(gcloud compute networks vpc-access connectors delete "$VPC_CONNECTOR" --region "$REGION" --project "$PROJECT_ID" --quiet 2>&1)" || rc=$?
    printf '%s\n' "$out" | sed 's/^/  /'
    state="$(connector_state "$VPC_CONNECTOR")"
    case "$state" in
      NOT_FOUND) log "완료: 예전 커넥터를 지웠어요(매달 VM 2대 요금이 사라져요)"; return 0 ;;
      DELETING) log "지우는 중이에요 — 5분쯤 뒤 $0 egress-cleanup 으로 끝났는지 확인하세요"; return 0 ;;
    esac
    # 잠깐 겹친 작업·일시 오류만 다시(권한·사용 중 오류는 다시 해도 같으므로 바로 안내)
    grep -qiE 'ABORTED|UNAVAILABLE|DEADLINE|INTERNAL|in progress|timed out|429|503' <<<"$out" || [[ "$rc" == 0 ]] || break
    ((try < 3)) && { log "  일시적인 오류로 보여요 — ${CLEANUP_RETRY_S:-30}초 뒤 다시($((try + 1))/3)"; sleep "${CLEANUP_RETRY_S:-30}"; }
  done
  die "예전 커넥터를 지우지 못했어요(상태 ${state}). 웹 서비스·웹크롤러는 정상이고, 커넥터 VM 요금만 계속 나가요.
  다음: $(cleanup_hint "$out")" 1
}

keys() {  # 'keys' 명령: backend/.env 의 외부 API 키 → Secret Manager(허용한 7개만, 값은 표준 입력으로만)
  log "외부 API 키 옮기기: ${KEYS_ENV_FILE#"$ROOT_DIR"/} → Secret Manager(값은 화면·명령줄에 나오지 않아요)"
  python3 "$SCRIPT_DIR/sync_keys.py" --project "$PROJECT_ID" --env-file "$KEYS_ENV_FILE" --mode apply \
    "${OPTIONAL_KEY_SECRETS[@]}" </dev/null || die "일부 키를 넣지 못했어요 — 위 줄을 확인한 뒤 $0 keys 다시"
  log "다음: $0 deploy (Cloud Run 은 배포할 때 시크릿을 연결해요 — 새 리비전)"
}

crawler() {  # 'crawler' 명령: 수집 전용 Cloud Run Job·스케줄러 → 한 번 실행 → 웹 서비스에 Job 이름 연결
  [[ -n "$(current_image)" ]] || die "웹 서비스가 아직 없어요 → 먼저 $0 deploy (수집 결과를 보여 줄 곳)" 2
  log "웹크롤러 수집 작업(Cloud Run Job ${CRAWLER_JOB}) — 빌드 → 배포 → 스케줄 → 한 번 실행(10분 안팎)"
  PROJECT_ID="$PROJECT_ID" REGION="$REGION" JOB="$CRAWLER_JOB" "$SCRIPT_DIR/crawler_job.sh" all
  log "웹 서비스에 수집 작업 이름 연결(「연동 상태」 웹크롤러 줄이 Job 의 기록을 보여 줌)"
  gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --update-env-vars "^@^CRAWLER_JOB=${CRAWLER_JOB}@CRAWLER_SCHEDULE=${CRAWLER_SCHEDULE}"
  log "확인: 브라우저 「연동 상태」 → 연동 점검하기 → 웹크롤러 줄 · 「웹크롤러」 탭"
}

latest_revision() {  # 가장 최근에 만든 리비전 이름(실패한 리비전 포함)
  gq run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --format='value(status.latestCreatedRevisionName)' 2>/dev/null || true
}

show_revision_logs() {  # $1 리비전(없으면 최근) — Cloud Logging 의 그 리비전 로그 요약 + 원인 안내(run_logs.py)
  local rev="${1:-}" lines="${LOG_LINES:-40}"
  [[ -n "$rev" ]] || rev="$(latest_revision)"
  if [[ -z "$rev" ]]; then log "아직 리비전이 없어요 → $0 deploy"; return 1; fi
  log "리비전 ${rev} 의 최근 로그(오래된 것 → 최근, 키·토큰처럼 보이는 글자는 ***)"
  gq logging read "resource.type=\"cloud_run_revision\" AND resource.labels.service_name=\"${SERVICE}\" AND resource.labels.revision_name=\"${rev}\"" \
    --project "$PROJECT_ID" --freshness 1d --limit 200 --format json 2>/dev/null | \
    python3 "$SCRIPT_DIR/run_logs.py" --max-lines "$lines" || \
    log "로그를 읽지 못했어요 — 콘솔 → Cloud Run → ${SERVICE} → 로그 탭에서 리비전 ${rev} 확인"
}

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
    if [[ -n "$img" ]] && ! grep -qxF "$START_CONTRACT" "$LAST_IMAGE_FILE"; then
      die "마지막 build 이미지는 예전 시작 명령이라 새 배포 설정(웹 워커 수·같은 컨테이너 Celery 워커)을 못 써요 → 먼저 $0 build (3~5분) 뒤 $0 deploy" 2
    fi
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
  local bad=0 tool acct num where kind problem cfg projects match cors h hosts prof pid pname sqlnets m blabels=""
  local -a off bmiss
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
  derive_names                                    # 확인된 PROJECT_ID 로 빌드 계정·버킷 이름 등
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
  section "6/8 비밀값·빌드 계정·업로드 제외"
  local s missing=()
  if api_on secretmanager.googleapis.com; then
    for s in aidul-mysql-password aidul-jwt-secret aidul-api-keys "$DEMO_SECRET"; do secret_exists "$s" || missing+=("$s"); done
    if ((${#missing[@]})); then printf ' △ 아직 없는 비밀값: %s → %s setup\n' "${missing[*]}" "$0"; todo="setup"; else printf ' ○ 비밀값 4개(Secret Manager)\n'; fi
    # 외부 키(값은 보이지 않음): 자리표시(unset)면 deploy 가 빈 값으로 연결 → 그 기능은 '키 없음'(2026-12-16 저녁)
    local kenv _kname kmode kstate kdesc="" klocal=""
    while read -r kenv _kname kmode kstate; do
      if [[ "$kmode" == secret ]]; then kdesc+="${kenv} 있음 · "; else kdesc+="${kenv} 없음 · "; fi
      [[ "$kstate" != local && "$kstate" != differ ]] || klocal+="${kenv} "
    done < <(key_secret_plan)
    printf ' ℹ 외부 키(값은 표시 안 함): %s — 없는 키는 빈 값으로 배포(OpenAI 가 없으면 오프라인 규칙 엔진)\n' "${kdesc% · }"
    if [[ -n "$klocal" ]]; then
      printf ' △ backend/.env 에는 있는데 GCP 에 없거나 다른 키: %s→ %s keys 뒤 %s deploy (Cloud Run 은 .env 를 읽지 않아요)\n' "$klocal" "$0" "$0"
    fi
  else
    printf ' △ 비밀값: Secret Manager API 가 아직 꺼져 있어 확인을 건너뜀 → %s setup 이 켜고 만듭니다\n' "$0"
    todo="setup"
  fi
  # 빌드 전용 계정(2026-12-16 오후) — 지정하지 않으면 Cloud Build 가 Compute Engine 기본 계정으로 빌드(새 프로젝트는 권한이 없을 수 있음)
  if api_on iam.googleapis.com && api_on storage.googleapis.com && api_on artifactregistry.googleapis.com \
      && api_on cloudresourcemanager.googleapis.com; then
    mapfile -t bmiss < <(build_account_problems)
    if ((${#bmiss[@]} == 0)); then
      printf ' ○ 빌드 전용 계정 %s(소스·로그 버킷 · 이미지 저장소 쓰기 · 로그 쓰기만)\n' "$BUILD_SA_NAME"
    else
      for m in "${bmiss[@]}"; do blabels+="$(build_problem_label "$m") "; done
      if [[ " ${bmiss[*]} " == *" repo "* ]]; then
        printf ' △ 빌드 전용 계정: 이미지 저장소(%s)가 아직 없어요 → %s setup\n' "$REPO" "$0"; todo="setup"
      else
        printf ' △ 빌드 전용 계정 %s 준비 전(빠진 것: %s) → %s build 가 먼저 만들고 2분 기다린 뒤 빌드\n' "$BUILD_SA_NAME" "${blabels% }" "$0"
        printf '   ℹ 계정을 지정하지 않은 Cloud Build 는 Compute Engine 기본 계정으로 돌고, 새 프로젝트에서는 그 계정이 소스를 못 읽을 수 있어요\n'
        [[ -n "$todo" ]] || todo="build"
      fi
    fi
  else
    printf ' △ 빌드 전용 계정: 필요한 API 가 아직 꺼져 있어 확인을 건너뜀 → %s setup\n' "$0"
  fi
  [[ -f "$ROOT_DIR/.gcloudignore" ]] && printf ' ○ .gcloudignore(비밀값·Redis 덤프·영상은 업로드 제외)\n' || printf ' △ .gcloudignore 없음\n'
  # Cloud SQL 은 공개 IP 를 받지만 허용 네트워크가 없으면 IP 로 직접 접속할 수 없음(앱은 커넥터만 씀) — 열려 있으면 알림
  if api_on sqladmin.googleapis.com && \
      sqlnets="$(gq sql instances describe "$SQL_INSTANCE" --project "$PROJECT_ID" \
                 --format='value(settings.ipConfiguration.authorizedNetworks[].value)' 2>/dev/null)"; then
    if [[ -z "$sqlnets" ]]; then
      printf ' ○ Cloud SQL 직접 접속 막힘(허용 네트워크 0개 — 공개 IP 가 있어도 앱은 Cloud SQL 커넥터로만)\n'
    else
      printf ' △ Cloud SQL 허용 네트워크가 열려 있어요(%s) — 이 서비스는 커넥터만 쓰므로 필요 없음: gcloud sql instances patch %s --clear-authorized-networks --project %s\n' \
        "$sqlnets" "$SQL_INSTANCE" "$PROJECT_ID"
    fi
  fi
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
  if [[ ! -f "$LAST_IMAGE_FILE" ]]; then
    printf ' △ build 기록 없음 → %s build\n' "$0"
  elif grep -qxF "$START_CONTRACT" "$LAST_IMAGE_FILE"; then
    printf ' ○ 마지막 build 이미지: %s\n' "$(head -n1 "$LAST_IMAGE_FILE")"
  else
    printf ' △ 마지막 build 이미지는 예전 시작 명령(같은 컨테이너 Celery 워커 없음) → %s build 다시\n' "$0"
    [[ -n "$todo" ]] || todo="build"
  fi
  if api_on run.googleapis.com; then   # 웹크롤러 수집 전용 Job(2026-12-17) — 없어도 배포는 되지만 수집·「연동 상태」 웹크롤러 줄이 비어 있음
    if crawler_job_exists; then printf ' ○ 웹크롤러 수집 작업(Cloud Run Job %s)\n' "$CRAWLER_JOB"
    else printf ' △ 웹크롤러 수집 작업(Cloud Run Job %s)이 없어요 → deploy 뒤 %s crawler\n' "$CRAWLER_JOB" "$0"; fi
  fi
  if api_on compute.googleapis.com && api_on vpcaccess.googleapis.com; then   # 나가는 IP(2026-12-17 오후)
    if egress_ready; then
      if [[ "$(current_env EGRESS_MODE)" == static ]]; then
        printf ' ○ 나가는 IP: 서울 고정 IP %s(Cloud NAT %s) — 서비스도 고정 IP\n' "$(egress_ip)" "$EGRESS_NAT"
      else   # 2026-12-18 오후: 고정 IP 는 준비됐는데 egress 가 되돌려 서비스가 공유 풀 — 예전에는 ○ 로 보여 놓치기 쉬웠음
        printf ' △ 나가는 IP: 서울 고정 IP %s 는 준비됐지만 서비스는 공유 풀(EGRESS_MODE=%s) — 공공 Open API 시간 초과면 build → deploy → %s egress\n' \
          "$(egress_ip)" "$(current_env EGRESS_MODE | sed 's/^$/없음/')" "$0"
      fi
      connector_exists "$VPC_CONNECTOR" && \
        printf ' ℹ 예전 커넥터 %s 가 남아 있어요(매달 VM 2대 요금) — 고정 IP 로 문제없으면 %s egress-cleanup\n' "$VPC_CONNECTOR" "$0"
    else
      printf ' △ 나가는 IP: Google 공유 풀 — 공공데이터포털·KOSIS·생활법령·열린국회정보가 시간 초과로 막을 수 있어요 → deploy 뒤 %s egress\n' "$0"
    fi
  fi
  if ((bad)); then printf '결과: 오류가 있어요 — 위 → 안내대로 고친 뒤 다시\n'; return 1; fi
  if [[ "$todo" == setup ]]; then
    printf '결과: 오류(×) 없음 — 다음: %s setup (API 켜기·DB·Redis·비밀값 만들기, 10~20분)\n' "$0"
  elif [[ "$todo" == build ]]; then
    printf '결과: 오류(×) 없음 — 다음: %s build (처음이면 빌드 전용 계정·버킷을 만들고 2분 기다린 뒤 빌드)\n' "$0"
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
  printf '배포 프로필: %s · 워커 %s · 허용 호스트(ALLOWED_HOSTS): %s\n' "$(current_env DEPLOY_PROFILE)" \
    "$(current_env UVICORN_WORKERS)" "$(current_env ALLOWED_HOSTS)"
  printf '작업 큐: JOB_RUNNER=%s · 같은 컨테이너 Celery 워커=%s · MCP 점검=%s · 웹크롤러 Job=%s\n' "$(current_env JOB_RUNNER)" \
    "$(current_env RUN_CELERY_WORKER)" "$(current_env MCP_CHECK)" "$(current_env CRAWLER_JOB)"
  printf '나가는 IP: %s %s\n' "$(current_env EGRESS_MODE)" "$(current_env EGRESS_IP)"
  # demo 프로필(0대)이면 첫 요청에 서버가 켜지느라 수십 초 걸릴 수 있어 넉넉히 기다림
  curl -fsS --max-time 120 "$url/health" && echo || echo "/health 응답 없음(이 패치 전 이미지면 build → deploy 뒤 다시)"
}

enable_apis() {  # 꺼진 API 만 켜고(인자 목록, 없으면 REQUIRED_APIS), 켠 직후 잠깐 기다림(바로 쓰면 '아직 꺼짐' 오류가 날 수 있음)
  local -a off want=("$@")
  ((${#want[@]})) || want=("${REQUIRED_APIS[@]}")
  load_enabled_apis
  mapfile -t off < <(missing_apis "${want[@]}")
  if ((${#off[@]} == 0)); then
    log "필요한 API ${#want[@]}개가 이미 켜져 있어요"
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

# ── 빌드 전용 계정(2026-12-16 오후) ──────────────────────────────────────
# 새 프로젝트의 Cloud Build 는 계정을 지정하지 않으면 Compute Engine 기본 계정(PROJECT_NUMBER-compute@developer…)으로
# 빌드합니다(2024년 5~6월 변경). 그 계정은 VM 등 여러 서비스가 함께 쓰므로 권한을 넓히지 않고, 빌드에 필요한 것만 가진 계정을 따로 둡니다.
#   ① 소스·로그 버킷 하나(PROJECT_ID-aidul-build) — 그 버킷에만 Storage Admin(구글 문서: 사용자 버킷에 빌드 로그를 쓰려면 필요)
#   ② 이미지 저장소(aidul) — 그 저장소에만 Artifact Registry Writer
#   ③ 빌드 로그 — 프로젝트에 Logs Writer(로그 쓰기만)
# DB 의 'GRANT ALL ON *.*' 대신 'GRANT … ON db.table' 로 필요한 표에만 주는 것과 같은 원칙입니다.
BUILD_BUCKET_ROLE="roles/storage.admin"
BUILD_REPO_ROLE="roles/artifactregistry.writer"
BUILD_LOG_ROLE="roles/logging.logWriter"
# build 출력에서 '권한' 오류를 알아보는 글자(빌드 로그에 비밀값은 없음)
BUILD_PERMISSION_ERRORS='storage\.objects\.(get|create|list)|does not have .*access|PERMISSION_DENIED|artifactregistry\.repositories\.upload|iam\.serviceAccounts\.actAs|denied'

policy_has() {  # 표준 입력의 IAM 정책(JSON)에 조건 없는 $1 역할 + $2 구성원이 있으면 0
  python3 -c 'import json,sys
try:
    pol = json.load(sys.stdin)
except Exception:
    sys.exit(1)
role, member = sys.argv[1], sys.argv[2]
for b in pol.get("bindings") or []:
    if b.get("role") == role and member in (b.get("members") or []) and not b.get("condition"):
        sys.exit(0)
sys.exit(1)' "$1" "$2"
}

build_account_problems() {  # 읽기 전용: 빌드 계정 준비에서 빠진 것(sa·bucket·bucket-role·repo·repo-role·log-role, 한 줄에 하나)
  local member="serviceAccount:${BUILD_SA_EMAIL}" sa=1
  if ! gq iam service-accounts describe "$BUILD_SA_EMAIL" --project "$PROJECT_ID" >/dev/null 2>&1; then
    echo sa; sa=0
  fi
  if ! gq storage buckets describe "gs://${BUILD_BUCKET}" --project "$PROJECT_ID" >/dev/null 2>&1; then
    echo bucket; echo bucket-role
  elif ((sa == 0)) || ! gq storage buckets get-iam-policy "gs://${BUILD_BUCKET}" --project "$PROJECT_ID" --format=json 2>/dev/null | \
        policy_has "$BUILD_BUCKET_ROLE" "$member"; then
    echo bucket-role
  fi
  if ! gq artifacts repositories describe "$REPO" --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; then
    echo repo; echo repo-role
  elif ((sa == 0)) || ! gq artifacts repositories get-iam-policy "$REPO" --location "$REGION" --project "$PROJECT_ID" --format=json 2>/dev/null | \
        policy_has "$BUILD_REPO_ROLE" "$member"; then
    echo repo-role
  fi
  if ((sa == 0)) || ! gq projects get-iam-policy "$PROJECT_ID" --format=json 2>/dev/null | policy_has "$BUILD_LOG_ROLE" "$member"; then
    echo log-role
  fi
}

build_problem_label() {  # 화면용 이름
  case "$1" in
    sa) printf '빌드 계정' ;;
    bucket) printf '소스·로그 버킷' ;;
    bucket-role) printf '버킷 권한' ;;
    repo) printf '이미지 저장소' ;;
    repo-role) printf '저장소 쓰기 권한' ;;
    log-role) printf '로그 쓰기 권한' ;;
    *) printf '%s' "$1" ;;
  esac
}

iam_retry() {  # 막 만든 계정이 아직 안 보일 때(구글 안내: 읽기는 '결국 일치' → 간격을 늘리며 다시) 최대 5번
  local i wait="$IAM_RETRY_WAIT"
  for i in 1 2 3 4 5; do
    if "$@"; then return 0; fi
    ((i < 5)) || break
    log "  아직 반영 전이라 ${wait}초 뒤 다시(${i}/5)"
    sleep "$wait"; wait=$((wait * 2))
  done
  return 1
}

grant_build_bucket_role() {
  gcloud storage buckets add-iam-policy-binding "gs://${BUILD_BUCKET}" --member "serviceAccount:${BUILD_SA_EMAIL}" \
    --role "$BUILD_BUCKET_ROLE" --project "$PROJECT_ID" >/dev/null
}
grant_build_repo_role() {
  gcloud artifacts repositories add-iam-policy-binding "$REPO" --location "$REGION" --project "$PROJECT_ID" \
    --member "serviceAccount:${BUILD_SA_EMAIL}" --role "$BUILD_REPO_ROLE" >/dev/null
}
grant_build_log_role() {
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:${BUILD_SA_EMAIL}" \
    --role "$BUILD_LOG_ROLE" --condition=None >/dev/null
}

create_build_bucket() {  # 서울 리전 · 균일 접근 · 공개 차단 · 보존 정책 없음(있으면 로그를 못 씀) · 소스 7일·로그 30일 뒤 자동 삭제
  local rules
  gcloud storage buckets create "gs://${BUILD_BUCKET}" --location "$REGION" --uniform-bucket-level-access \
    --public-access-prevention --project "$PROJECT_ID"
  rules="$(mktemp)"
  printf '%s' '{"rule":[{"action":{"type":"Delete"},"condition":{"age":7,"matchesPrefix":["source/"]}},{"action":{"type":"Delete"},"condition":{"age":30,"matchesPrefix":["logs/"]}}]}' > "$rules"
  gcloud storage buckets update "gs://${BUILD_BUCKET}" --lifecycle-file="$rules" --project "$PROJECT_ID"
  rm -f "$rules"
}

ensure_build_account() {  # 빠진 것만 만들고 줌(여러 번 실행해도 같음). 새로 준 권한이 있으면 BUILD_IAM_FRESH=1
  local -a miss
  local m labels=""
  mapfile -t miss < <(build_account_problems)
  if ((${#miss[@]} == 0)); then
    log "빌드 계정 ${BUILD_SA_EMAIL}: 버킷·저장소·로그 권한 확인"
    return 0
  fi
  for m in "${miss[@]}"; do labels+="$(build_problem_label "$m") "; done
  log "빌드 전용 계정 준비(빠진 것만): ${labels}"
  for m in "${miss[@]}"; do
    case "$m" in
      sa) gcloud iam service-accounts create "$BUILD_SA_NAME" --display-name "Aidul Cloud Build" --project "$PROJECT_ID" ;;
      bucket) create_build_bucket ;;
      bucket-role) iam_retry grant_build_bucket_role || die "버킷 권한을 주지 못했어요 — 1~2분 뒤 $0 build-account 다시" ;;
      repo) die "Artifact Registry 저장소 ${REPO} 가 없어요 → 먼저 $0 setup" 2 ;;
      repo-role) iam_retry grant_build_repo_role || die "저장소 권한을 주지 못했어요 — 1~2분 뒤 $0 build-account 다시" ;;
      log-role) iam_retry grant_build_log_role || die "로그 권한을 주지 못했어요 — 1~2분 뒤 $0 build-account 다시" ;;
    esac
  done
  BUILD_IAM_FRESH=1
}

wait_build_iam() {  # 새로 준 권한이 퍼지기를 기다림(IAM 은 '결국 일치' — 구글 안내: 보통 2분, 길면 7분 이상)
  ((BUILD_IAM_FRESH)) || return 0
  log "새로 준 권한이 퍼지기를 ${BUILD_IAM_WAIT}초 기다립니다(보통 2분, 길면 7분 이상) — Ctrl+C 로 끊어도 다음 build 가 이어서 합니다"
  sleep "$BUILD_IAM_WAIT"
}

build_account() {  # 'build-account' 명령: 빌드 계정만 준비(crawler_job.sh build·CI 전에 한 번)
  enable_apis "${BUILD_APIS[@]}"
  ensure_build_account
  wait_build_iam
  log "빌드 계정 준비 끝: ${BUILD_SA_EMAIL} · 소스/로그 gs://${BUILD_BUCKET}"
}

build_failure_hint() {  # gcloud 출력($1)을 읽어 원인별 고칠 한 줄을 돌려줌(빌드 로그에 비밀값은 없음)
  local f="$1"
  if grep -q -- '-compute@developer.gserviceaccount.com' "$f"; then
    printf '빌드가 Compute Engine 기본 계정으로 실행됐어요 — 빌드 계정 지정이 빠졌어요. %s build 로 다시(gcloud builds submit 을 직접 치지 않기)' "$0"
  elif grep -qiE "$BUILD_PERMISSION_ERRORS" "$f"; then
    printf "빌드 계정 권한 오류 — 권한이 퍼지는 데 길면 7분 이상 걸려요. 5분 뒤 %s build 다시, 계속되면 %s doctor 의 6/8 '빌드 전용 계정' 줄 확인" "$0" "$0"
  elif grep -q "TIMEOUT" "$f"; then
    printf "빌드 시간 초과 — 위 'Logs are available at' 주소에서 오래 걸린 단계(Step #…)를 확인하세요"
  else
    printf '빌드 실패 — 위 로그에서 실패한 단계(Step #…)와 마지막 ERROR 줄을 확인하세요(로그는 gs://%s/logs 에도 30일 보관)' "$BUILD_BUCKET"
  fi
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

  log "빌드 전용 서비스 계정(최소 권한: 소스·로그 버킷 · 이미지 저장소 쓰기 · 로그 쓰기) — 2026-12-16 오후"
  ensure_build_account

  # Cloud SQL 은 기본으로 공개 IP 를 받지만(설정 화면의 PRIMARY_ADDRESS), 허용 네트워크를 두지 않아 IP 로 직접 접속할 수 없고
  # 앱은 Cloud SQL 커넥터(IAM 인증·암호화, 유닉스 소켓)로만 접속합니다 — doctor 6/8 이 허용 네트워크 0개인지 확인(2026-12-16 오후 수정)
  log "Cloud SQL(MySQL 8.0) — 허용 네트워크 없이 Cloud SQL 커넥터(유닉스 소켓)로만 접속"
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
  if connector_exists "$EGRESS_CONNECTOR"; then
    log "  고정 IP 용 커넥터 ${EGRESS_CONNECTOR} 가 있어 예전 커넥터는 만들지 않아요"
  else
    connector_exists "$VPC_CONNECTOR" || \
      gcloud compute networks vpc-access connectors create "$VPC_CONNECTOR" --region "$REGION" --range 10.8.0.0/28 --project "$PROJECT_ID"
  fi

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
  # 끝 줄바꿈 없이(printf) — 'openssl rand -hex' 는 줄바꿈을 붙이고, 시크릿은 바이트 그대로 저장돼 환경 변수에도 들어감.
  # API_KEYS 끝의 줄바꿈 때문에 MCP 서비스 키가 FastAPI 키와 달라졌음(2026-12-17 오후 「연동 상태」 MCP 문제 있음)
  printf '%s' "$(openssl rand -hex 32)" | secret_create_once aidul-jwt-secret
  printf '%s' "$(openssl rand -hex 24)" | secret_create_once aidul-api-keys
  # 외부 키 7개(2026-12-17: 생활법령·국립중앙도서관·열린국회정보 추가). backend/.env 에 이미 있으면 Enter 뒤 $0 keys 가 편해요
  local pair
  for pair in "${OPTIONAL_KEY_SECRETS[@]}"; do
    prompt_secret "${pair#*=}" "${pair#*=} 값(없거나 그대로 두려면 Enter — .env 에 있으면 나중에 keys)" unset
  done
  prompt_secret "$DEMO_SECRET" "$DEMO_SECRET 값(팀원 데모 계정 '아이디:비밀번호' 콤마 구분, 예: demo:…,demo1:…  그대로·없으면 Enter)" none
}

build() {  # 빌드 전용 계정으로 Cloud Build(2026-12-16 오후) — 처음이면 계정·버킷·권한을 만들고 퍼지기를 기다림
  local out hint attempt=1
  enable_apis "${BUILD_APIS[@]}"
  ensure_build_account
  wait_build_iam
  out="$(mktemp)"
  while :; do
    log "이미지 빌드·푸시(Cloud Build): $IMAGE (업로드 제외 목록: .gcloudignore)"
    log "  빌드 계정 ${BUILD_SA_EMAIL}(Compute Engine 기본 계정 아님) · 소스/로그 gs://${BUILD_BUCKET}"
    if gcloud builds submit --project "$PROJECT_ID" --region "$REGION" --tag "$IMAGE" \
        --service-account "projects/${PROJECT_ID}/serviceAccounts/${BUILD_SA_EMAIL}" \
        --gcs-source-staging-dir "gs://${BUILD_BUCKET}/source" \
        --gcs-log-dir "gs://${BUILD_BUCKET}/logs" . 2>&1 | tee "$out"; then
      break
    fi
    if ((attempt == 1 && BUILD_IAM_FRESH)) && grep -qiE "$BUILD_PERMISSION_ERRORS" "$out"; then
      log "권한 오류 — 방금 준 권한이 아직 퍼지는 중일 수 있어요. ${BUILD_IAM_WAIT}초 뒤 한 번만 다시 합니다"
      sleep "$BUILD_IAM_WAIT"
      attempt=2
      continue
    fi
    hint="$(build_failure_hint "$out")"
    rm -f "$out"
    die "$hint"
  done
  rm -f "$out"
  # deploy 가 같은 이미지를 쓰도록 기록(태그는 시각이라 다시 계산하면 달라짐) + 이 이미지의 시작 명령 버전
  printf '%s\n%s\n' "$IMAGE" "$START_CONTRACT" > "$LAST_IMAGE_FILE"
  log "다음: $0 deploy (이 이미지로 배포 — 다른 PC 에서는 TAG=${TAG})"
}

deploy() {
  local DEPLOY_IMG CORS HOSTS PROF WORKERS env name mode state keys_secrets="" keys_empty="" keys_desc="" keys_local=""
  local mcp_secret="" mcp_empty="" crawler_env="" egress_env="" eip=""
  local -a SIZE net_flags
  DEPLOY_IMG="$(deploy_image)"
  CORS="$(keep_or_default CORS_ORIGINS "$(default_cors)")"
  [[ -n "$CORS" ]] || die "CORS_ORIGINS 를 정하지 못했어요 → export CORS_ORIGINS=https://서비스주소"
  # 허용 호스트: 지금 값 유지(예전에는 다시 배포하면 *.run.app 로 돌아감) + CORS 의 직접 도메인 자동 포함
  # + 127.0.0.1(2026-12-17): 컨테이너 안 MCP 점검이 같은 컨테이너의 FastAPI 를 부름. 바깥에서는 이 Host 로 들어올 수 없음
  HOSTS="$(add_host "$(merge_cors_hosts "$(keep_or_default ALLOWED_HOSTS '*.run.app')" "$CORS")" 127.0.0.1)"
  PROF="$(resolve_profile)"
  mapfile -t SIZE < <(profile_flags "$PROF")
  WORKERS="$(profile_workers "$PROF")"
  # 외부 키: 값이 있는 시크릿만 연결, 자리표시(unset)는 빈 값으로 — 앱은 빈 값을 '키 없음'으로 처리(2026-12-16 저녁)
  while read -r env name mode state; do
    if [[ "$mode" == secret ]]; then keys_secrets+=",${env}=${name}:latest"; keys_desc+="${env} 연결 · "
    else keys_empty+="@${env}="; keys_desc+="${env} 없음 · "; fi
    [[ "$state" != local && "$state" != differ ]] || keys_local+="${env} "
  done < <(key_secret_plan)
  log "배포 이미지: $DEPLOY_IMG · CORS_ORIGINS: $CORS · ALLOWED_HOSTS: $HOSTS"
  log "배포 프로필 ${PROF}: $(profile_desc "$PROF")"
  log "외부 키: ${keys_desc% · } — 없는 키는 빈 값(OPENAI_API_KEY 가 없으면 오프라인 규칙 엔진, Open API 는 '키 없음')"
  if [[ -n "$keys_local" ]]; then
    log "ℹ backend/.env 에는 있는데 GCP(Secret Manager)에 없거나 다른 키: ${keys_local% } → 먼저 $0 keys 뒤 다시 $0 deploy (Cloud Run 은 .env 를 읽지 않아요)"
  fi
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
  # 추천 설정(2026-12-24): 바꿔 둔 값이 있으면 다시 배포해도 유지. 예) QUOTE_POOL=screened ./deploy/gcp/deploy.sh deploy
  POOL_MODE="$(keep_or_default QUOTE_POOL reviewed)"
  SELECT_TIER="$(keep_or_default OPENAI_SELECT_SERVICE_TIER fast)"
  log "추천: 수집 문장 ${POOL_MODE}(reviewed = 사람이 승인한 것만) · 문장 고르기 처리 ${SELECT_TIER}"
  log "데모 계정: 시크릿 ${DEMO_SECRET} 버전 ${DEMO_VER} · 약한 비밀번호 허용=${DEMO_WEAK} · 사용 기한=${DEMO_EXPIRE}"
  # API_KEYS 시크릿 끝 줄바꿈 지우기(2026-12-17 오후): FastAPI 는 공백을 지우고 비교하지만 MCP 서비스 키는 그대로 HTTP 헤더에
  # 들어가 'Illegal header value' → [BACKEND_UNAVAILABLE]. 값은 표준 입력으로만(sync_keys.py tidy)
  case "$(python3 "$SCRIPT_DIR/sync_keys.py" --project "$PROJECT_ID" --mode tidy API_KEYS=aidul-api-keys 2>/dev/null | awk '{print $3}')" in
    tidied) log "API_KEYS 시크릿 끝의 줄바꿈을 지운 새 버전을 넣었어요(키 값은 그대로) — MCP 서비스 키가 FastAPI 키와 같아져요" ;;
    failed) log "⚠ API_KEYS 시크릿 끝 줄바꿈을 지우지 못했어요 — 「연동 상태」 MCP 줄이 '문제 있음'이면 docs/RUN_GUIDE.md §9" ;;
  esac
  # MCP 서비스 키(2026-12-17): MCP 서버가 FastAPI 를 부를 때 쓰는 키 = API_KEYS(setup 이 만든 키 1개)와 같은 시크릿
  if secret_single_key aidul-api-keys; then
    mcp_secret=",AIDUL_MCP_API_KEY=aidul-api-keys:latest"
  else
    mcp_empty="@AIDUL_MCP_API_KEY="
    log "ℹ API_KEYS 시크릿에 키가 여러 개라 MCP 서비스 키를 자동으로 연결하지 않았어요 — 「연동 상태」 MCP 줄 안내 참고"
  fi
  # 웹크롤러(2026-12-17): 수집 전용 Cloud Run Job 이 있으면 이름을 알려 줌(「연동 상태」가 Job 의 기록을 보여 줌)
  if crawler_job_exists; then
    crawler_env="@CRAWLER_JOB=${CRAWLER_JOB}@CRAWLER_SCHEDULE=${CRAWLER_SCHEDULE}"
    log "웹크롤러: 수집 전용 Cloud Run Job ${CRAWLER_JOB} 연결"
  else
    crawler_env="@CRAWLER_JOB="
    log "웹크롤러: 수집 전용 Cloud Run Job 이 아직 없어요 → 배포가 끝나면 $0 crawler (한 번, 15분 안팎)"
  fi
  log "작업 큐: Celery 워커를 같은 컨테이너에서(JOB_RUNNER=auto, 브로커 Memorystore DB 1) · MCP 점검: 컨테이너 안 stdio 왕복"
  # 나가는 IP(2026-12-17 오후): 고정 IP 가 준비됐으면 모든 나가는 연결을 커넥터 → Cloud NAT(서울 고정 IP)로
  if [[ "$(egress_mode)" == static ]]; then
    eip="$(egress_ip)"
    net_flags=(--vpc-connector "$EGRESS_CONNECTOR" --vpc-egress all-traffic)
    egress_env="@EGRESS_MODE=static@EGRESS_IP=${eip}"
    log "나가는 IP: 서울 고정 IP ${eip}(Cloud NAT) — 기관 Open API 가 공유 IP 풀을 막지 않게"
  else
    net_flags=(--vpc-connector "$(base_connector)" --vpc-egress private-ranges-only)
    egress_env="@EGRESS_MODE=shared@EGRESS_IP="
    log "ℹ 나가는 IP: Google 공유 풀 — 공공데이터포털·KOSIS·생활법령·열린국회정보가 '응답 시간 초과'면 배포 뒤 $0 egress"
  fi
  log "Cloud Run 배포: $SERVICE"
  if ! gcloud run deploy "$SERVICE" \
    --project "$PROJECT_ID" --region "$REGION" --image "$DEPLOY_IMG" \
    --service-account "$SA_EMAIL" \
    --port 8080 --concurrency 40 --timeout 60 "${SIZE[@]}" \
    --execution-environment gen2 --no-cpu-throttling \
    --add-volume "name=reports,type=cloud-storage,bucket=${PROJECT_ID}-aidul-reports,mount-options=uid=${RUN_UID};gid=${RUN_UID}" \
    --add-volume-mount "volume=reports,mount-path=/app/reports" \
    --allow-unauthenticated \
    --add-cloudsql-instances "$SQL_CONN" \
    "${net_flags[@]}" \
    --set-env-vars "^@^ENV=production@LOG_JSON=true@USE_MYSQL=true@MYSQL_USER=aidul@MYSQL_DATABASE=aidul@MYSQL_UNIX_SOCKET=/cloudsql/${SQL_CONN}@REDIS_URL=redis://${REDIS_HOST}:6379/0@JOB_RUNNER=auto@CELERY_BROKER_URL=redis://${REDIS_HOST}:6379/1@CELERY_RESULT_BACKEND=redis://${REDIS_HOST}:6379/1@RUN_CELERY_WORKER=true@CELERY_CONCURRENCY=${CELERY_CONCURRENCY}@MCP_CHECK=true@AIDUL_MCP_API_BASE_URL=http://127.0.0.1:8080${mcp_empty}${crawler_env}${egress_env}@LLM_PROVIDER=auto@QUOTE_POOL=${POOL_MODE}@OPENAI_SELECT_SERVICE_TIER=${SELECT_TIER}@DEMO_PASSWORD=@DEMO_ACCOUNTS_VERSION=${DEMO_VER}@DEMO_ALLOW_WEAK_PASSWORD=${DEMO_WEAK}@DEMO_ACCOUNTS_EXPIRE_AT=${DEMO_EXPIRE}@TRUSTED_PROXY_HOPS=1@RATE_LIMIT_LOGIN=${LOGIN_LIMIT}@OPS_USERNAMES=${OPS_USERS}@ALLOWED_HOSTS=${HOSTS}@CORS_ORIGINS=${CORS}@DEPLOY_PROFILE=${PROF}@UVICORN_WORKERS=${WORKERS}${keys_empty}" \
    --set-secrets "MYSQL_PASSWORD=aidul-mysql-password:latest,JWT_SECRET=aidul-jwt-secret:latest,API_KEYS=aidul-api-keys:latest,DEMO_ACCOUNTS=${DEMO_SECRET}:${DEMO_VER}${mcp_secret}${keys_secrets}"; then
    # 실패 화면의 'Logs for this revision might contain more information' 을 대신 읽어 원인을 보여 줌(2026-12-16 저녁)
    local failed_rev
    failed_rev="$(latest_revision)"
    if [[ -n "$failed_rev" ]]; then
      show_revision_logs "$failed_rev" || true
    else
      log "리비전을 만들기 전에 멈췄어요(앱은 아직 실행 안 됨) — 바로 위 gcloud 의 ERROR 줄이 원인이에요(권한·API·인자)"
    fi
    die "배포 실패 — 위 '원인 안내'대로 고친 뒤 $0 deploy 다시(같은 이미지면 build 는 다시 안 해도 됨). 로그만 다시 보기: $0 logs"
  fi
  URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  log "배포 완료: $URL"
  curl -fsS --max-time 120 "$URL/health" && echo   # /healthz 는 Cloud Run 예약 주소(404) — 2026-12-18 오후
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
    --update-env-vars "DEPLOY_PROFILE=${prof},UVICORN_WORKERS=$(profile_workers "$prof")"
  status
}

case "$CMD" in
  help|-h|--help) usage ;;
  install-gcloud) install_gcloud ;;
  doctor) doctor ;;
  status|setup|build|build-account|deploy|all|scale|demo-accounts|demo-expiry|verify-login|logs|keys|crawler|key-flags|egress|egress-cleanup|egress-flags)
    init_project
    case "$CMD" in
      status) status ;;
      setup) setup ;;
      build) build ;;
      build-account) build_account ;;
      logs) show_revision_logs "${REVISION:-}" ;;
      keys) keys ;;
      crawler) crawler ;;
      key-flags) key_flags ;;
      egress) egress ;;
      egress-cleanup) egress_cleanup ;;
      egress-flags) egress_flags ;;
      deploy) deploy ;;
      all) setup; build; deploy ;;
      scale) scale ;;
      demo-accounts) demo_accounts ;;
      demo-expiry) demo_expiry ;;
      verify-login) verify_login ;;
    esac ;;
  *) usage >&2; die "모르는 명령: $CMD" 2 ;;
esac
