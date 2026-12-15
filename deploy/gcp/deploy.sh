#!/usr/bin/env bash
# 아이들 에이전트 — GCP Cloud Run 배포(서울 리전 asia-northeast3). AWS 미사용.
# 구성: Cloud Run(API+정적 프런트) · Cloud SQL for MySQL 8 · Memorystore(Redis) · Secret Manager · Artifact Registry
# 사용: PROJECT_ID=my-proj ./deploy/gcp/deploy.sh [setup|build|deploy|all|demo-accounts|demo-expiry|verify-login]
# 한 번에 다 하지 말고 setup → build → deploy 순서로 결과를 확인하며 진행하세요.
#
# 데모 계정(2026-12-15) — 팀원이 운영 주소에서 로그인할 수 있게:
#   계정 목록·비밀번호는 Secret Manager(aidul-demo-accounts, "아이디:비밀번호" 콤마 구분)에만 둡니다(코드·이미지·명령줄 X).
#   Cloud Run 에는 그 시크릿의 '버전 번호'를 고정해 연결하고(DEMO_ACCOUNTS_VERSION 도 같은 번호), 서버가 켜질 때 users 에 맞춥니다.
#   PROJECT_ID=my-proj ./deploy/gcp/deploy.sh demo-accounts   # 계정 넣기·바꾸기(새 리비전) → 계정마다 로그인 확인
#   PROJECT_ID=my-proj DEMO_ACCOUNTS_EXPIRE_AT=2027-03-31 ./deploy/gcp/deploy.sh demo-expiry   # 사용 기한만 연장
#   PROJECT_ID=my-proj ./deploy/gcp/deploy.sh verify-login    # 지금 배포된 계정으로 로그인되는지 확인(비밀번호 출력 안 함)
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?PROJECT_ID 를 지정하세요}"
REGION="${REGION:-asia-northeast3}"
SERVICE="${SERVICE:-aidul-agent}"
REPO="${REPO:-aidul}"
SQL_INSTANCE="${SQL_INSTANCE:-aidul-mysql}"
REDIS_INSTANCE="${REDIS_INSTANCE:-aidul-redis}"
VPC_CONNECTOR="${VPC_CONNECTOR:-aidul-connector}"
SA_NAME="${SA_NAME:-aidul-run}"
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}:${TAG}"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
DEMO_SECRET="${DEMO_SECRET:-aidul-demo-accounts}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

log() { printf '\n[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }

# ── 데모 계정 도우미 ─────────────────────────────────────────────
current_env() {  # 지금 서비스(최신 리비전)에 설정된 환경 변수 값. 없으면 빈 문자열
  gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format=json 2>/dev/null | \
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
  gcloud secrets versions list "$DEMO_SECRET" --project "$PROJECT_ID" --filter='state:ENABLED' \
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

verify_login() {  # 배포된 서비스에 계정마다 로그인해 보기(배포에 연결된 시크릿 버전 그대로)
  local url ver count
  url="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  ver="$(current_env DEMO_ACCOUNTS_VERSION)"
  if ! count="$(set -o pipefail; gcloud secrets versions access "${ver:-latest}" --secret "$DEMO_SECRET" \
        --project "$PROJECT_ID" 2>/dev/null | check_demo_accounts)"; then
    log "데모 계정 시크릿(${DEMO_SECRET})을 읽지 못했어요 — 시크릿이 있는지·권한(secretAccessor)을 확인하세요"
    return 1
  fi
  if [[ "${count%% *}" == "0" ]]; then
    log "데모 계정이 아직 없어요(시크릿 값 none) — 팀원 계정을 넣으려면: $0 demo-accounts"
    return 0
  fi
  log "데모 계정 로그인 확인: $url (시크릿 버전 ${ver:-latest})"
  gcloud secrets versions access "${ver:-latest}" --secret "$DEMO_SECRET" --project "$PROJECT_ID" | \
    python3 "$SCRIPT_DIR/verify_login.py" --base "$url" --stdin
}

secret_upsert() {  # 이름, 값(표준입력) — 값은 명령줄에 남기지 않음
  local name="$1"
  if gcloud secrets describe "$name" --project "$PROJECT_ID" >/dev/null 2>&1; then
    gcloud secrets versions add "$name" --data-file=- --project "$PROJECT_ID"
  else
    gcloud secrets create "$name" --replication-policy=automatic --data-file=- --project "$PROJECT_ID"
  fi
}

setup() {
  log "API 활성화"
  gcloud services enable storage.googleapis.com run.googleapis.com artifactregistry.googleapis.com sqladmin.googleapis.com \
    secretmanager.googleapis.com redis.googleapis.com vpcaccess.googleapis.com cloudbuild.googleapis.com \
    --project "$PROJECT_ID"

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
  DB_PASS="$(openssl rand -base64 32 | tr -d '=+/')"
  gcloud sql users create aidul --instance "$SQL_INSTANCE" --password "$DB_PASS" --project "$PROJECT_ID" 2>/dev/null || \
    gcloud sql users set-password aidul --instance "$SQL_INSTANCE" --password "$DB_PASS" --project "$PROJECT_ID"
  printf '%s' "$DB_PASS" | secret_upsert aidul-mysql-password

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

  log "비밀값(Secret Manager) — 대화형으로 입력받아 저장"
  openssl rand -hex 32 | secret_upsert aidul-jwt-secret
  openssl rand -hex 24 | secret_upsert aidul-api-keys
  for s in aidul-openai-api-key aidul-data-go-kr-key aidul-careernet-key aidul-kosis-key; do
    read -r -s -p "$s 값(없으면 Enter): " v; echo
    printf '%s' "${v:-unset}" | secret_upsert "$s"
  done
  read -r -s -p "$DEMO_SECRET 값(팀원 데모 계정 '아이디:비밀번호' 콤마 구분, 예: demo:…,demo1:…  없으면 Enter): " v; echo
  printf '%s' "${v:-none}" | secret_upsert "$DEMO_SECRET"
}

build() {
  log "이미지 빌드·푸시(Cloud Build): $IMAGE"
  gcloud builds submit --project "$PROJECT_ID" --region "$REGION" --tag "$IMAGE" .
}

deploy() {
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
    --project "$PROJECT_ID" --region "$REGION" --image "$IMAGE" \
    --service-account "$SA_EMAIL" \
    --port 8080 --memory 2Gi --cpu 2 --concurrency 40 --timeout 60 \
    --min-instances 1 --max-instances 10 \
    --execution-environment gen2 --no-cpu-throttling \
    --add-volume "name=reports,type=cloud-storage,bucket=${PROJECT_ID}-aidul-reports" \
    --add-volume-mount "volume=reports,mount-path=/app/reports" \
    --allow-unauthenticated \
    --add-cloudsql-instances "$SQL_CONN" \
    --vpc-connector "$VPC_CONNECTOR" --vpc-egress private-ranges-only \
    --set-env-vars "^@^ENV=production@LOG_JSON=true@USE_MYSQL=true@MYSQL_USER=aidul@MYSQL_DATABASE=aidul@MYSQL_UNIX_SOCKET=/cloudsql/${SQL_CONN}@REDIS_URL=redis://${REDIS_HOST}:6379/0@JOB_RUNNER=background@LLM_PROVIDER=auto@DEMO_PASSWORD=@DEMO_ACCOUNTS_VERSION=${DEMO_VER}@DEMO_ALLOW_WEAK_PASSWORD=${DEMO_WEAK}@DEMO_ACCOUNTS_EXPIRE_AT=${DEMO_EXPIRE}@TRUSTED_PROXY_HOPS=1@RATE_LIMIT_LOGIN=${LOGIN_LIMIT}@OPS_USERNAMES=${OPS_USERS}@ALLOWED_HOSTS=${ALLOWED_HOSTS:-*.run.app}@CORS_ORIGINS=${CORS_ORIGINS:?CORS_ORIGINS 를 지정하세요(예: https://aidul.example.com)}" \
    --set-secrets "MYSQL_PASSWORD=aidul-mysql-password:latest,JWT_SECRET=aidul-jwt-secret:latest,API_KEYS=aidul-api-keys:latest,OPENAI_API_KEY=aidul-openai-api-key:latest,DATA_GO_KR_SERVICE_KEY=aidul-data-go-kr-key:latest,CAREERNET_API_KEY=aidul-careernet-key:latest,KOSIS_API_KEY=aidul-kosis-key:latest,DEMO_ACCOUNTS=${DEMO_SECRET}:${DEMO_VER}"
  URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  log "배포 완료: $URL"
  curl -fsS "$URL/healthz" && echo
  log "운영에서는 /docs 가 404 여야 합니다:"; curl -s -o /dev/null -w '%{http_code}\n' "$URL/docs"
  verify_login || { log "⚠ 데모 계정 로그인 확인 실패 — 팀원에게 알리기 전에 docs/DEMO_ACCOUNTS.md '문제 해결'을 보세요."; return 1; }
}

demo_accounts() {  # 계정 넣기·바꾸기: 새 시크릿 버전 → 그 버전으로 고정한 새 리비전 → 로그인 확인
  ensure_demo_secret
  local value="${DEMO_ACCOUNTS:-}" counts ok bad weak ver weak_flag expire
  if [[ -z "$value" ]]; then
    read -r -s -p "데모 계정('아이디:비밀번호' 콤마 구분, 예: demo:0000,demo1:0000 — 화면에 보이지 않음): " value; echo
  fi
  counts="$(printf '%s' "$value" | check_demo_accounts)"; read -r ok bad weak <<<"$counts"
  if [[ "$bad" != "0" ]]; then echo "형식이 틀린 항목이 ${bad}개 있어요('아이디:비밀번호', 아이디는 영문·숫자 2~40자). 아무것도 바꾸지 않았어요." >&2; exit 2; fi
  if [[ "$ok" == "0" ]]; then echo "계정이 0개예요. 모두 끄려면 DEMO_ACCOUNTS=none 으로 실행하세요." >&2; [[ "$value" == "none" ]] || exit 2; fi
  weak_flag="$(keep_or_default DEMO_ALLOW_WEAK_PASSWORD true)"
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
    --update-env-vars "^@^DEMO_ACCOUNTS_VERSION=${ver}@DEMO_ALLOW_WEAK_PASSWORD=${weak_flag}@DEMO_ACCOUNTS_EXPIRE_AT=${expire}@TRUSTED_PROXY_HOPS=1"
  verify_login
}

demo_expiry() {  # 사용 기한만 바꾸기(계정·비밀번호 그대로)
  local expire="${DEMO_ACCOUNTS_EXPIRE_AT:?DEMO_ACCOUNTS_EXPIRE_AT=YYYY-MM-DD(또는 none) 를 지정하세요}"
  log "데모 계정 사용 기한 → ${expire}"
  gcloud run services update "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
    --update-env-vars "DEMO_ACCOUNTS_EXPIRE_AT=${expire}"
  verify_login
}

case "${1:-all}" in
  setup) setup ;;
  build) build ;;
  deploy) deploy ;;
  all) setup; build; deploy ;;
  demo-accounts) demo_accounts ;;
  demo-expiry) demo_expiry ;;
  verify-login) verify_login ;;
  *) echo "사용법: $0 [setup|build|deploy|all|demo-accounts|demo-expiry|verify-login]"; exit 2 ;;
esac
