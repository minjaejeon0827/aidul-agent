#!/usr/bin/env bash
# 아이들 에이전트 — GCP Cloud Run 배포(서울 리전 asia-northeast3). AWS 미사용.
# 구성: Cloud Run(API+정적 프런트) · Cloud SQL for MySQL 8 · Memorystore(Redis) · Secret Manager · Artifact Registry
# 사용: PROJECT_ID=my-proj ./deploy/gcp/deploy.sh [doctor|setup|build|deploy|all|status|demo-accounts|demo-expiry|verify-login]
# 한 번에 다 하지 말고 doctor → setup → build → deploy → demo-accounts 순서로 결과를 확인하며 진행하세요.
# 먼저 내 PC 에서 같은 이미지를 운영 모드로 돌려 보려면: ./deploy/local/compose.sh up (Docker Compose 리허설)
#
# 2026-12-15 개선(실제로 막히던 곳):
#   - build 와 deploy 를 따로 실행하면 TAG(현재 시각)가 달라 '이미지 없음'으로 실패 → build 가 올린 이미지를 기록하고 deploy 가 그대로 사용
#   - 처음 배포 때 CORS_ORIGINS(서비스 주소)를 모름 → 지정하지 않으면 Cloud Run 기본 주소로
#   - setup 을 다시 실행하면 DB 비밀번호·JWT·API 키가 바뀌고, Enter 만 누르면 OpenAI 키가 'unset' 으로 덮임 → 있으면 그대로
#   - doctor(배포 전 점검)·status(지금 배포 상태) 추가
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
TAG_GIVEN="${TAG:-}"                       # 지정하면 build·deploy 모두 이 태그
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}"
IMAGE="${IMAGE_REPO}:${TAG}"               # build 가 새로 올릴 이미지
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
DEMO_SECRET="${DEMO_SECRET:-aidul-demo-accounts}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
LAST_IMAGE_FILE="$SCRIPT_DIR/.last_image"  # build 가 올린 이미지(저장소에 올리지 않음 — .gitignore)
cd "$ROOT_DIR"                             # 어느 폴더에서 실행해도 빌드 대상(.)은 저장소 루트

log() { printf '\n[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '\n× %s\n' "$1" >&2; exit "${2:-1}"; }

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

secret_exists() { gcloud secrets describe "$1" --project "$PROJECT_ID" >/dev/null 2>&1; }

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
  gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" \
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
  gcloud artifacts docker images describe "$img" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    die "Artifact Registry 에 이미지가 없어요: $img → $0 build 를 먼저(또는 TAG 확인)"
  printf '%s' "$img"
}

default_cors() {  # CORS_ORIGINS 를 주지 않았을 때: Cloud Run 기본 주소(https://서비스-프로젝트번호.리전.run.app)
  local num
  num="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)"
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
  local bad=0 tool acct num
  printf '\n[배포 전 점검] 프로젝트 %s · 리전 %s · 서비스 %s\n' "$PROJECT_ID" "$REGION" "$SERVICE"
  for tool in gcloud python3 openssl curl; do
    if command -v "$tool" >/dev/null; then printf ' ○ %s\n' "$tool"; else
      printf ' × %s 가 없어요\n' "$tool"; bad=1
      [[ "$tool" == gcloud ]] && printf '   → Ubuntu: https://cloud.google.com/sdk/docs/install#deb (sudo apt-get install google-cloud-cli)\n'
    fi
  done
  command -v gcloud >/dev/null || { printf '결과: gcloud 설치 후 다시 실행하세요\n'; return 1; }
  if grep -q $'\r' "$SCRIPT_DIR"/*.sh 2>/dev/null; then
    printf ' × 배포 스크립트에 윈도 줄바꿈(CRLF) → sed -i '"'"'s/\\r$//'"'"' deploy/gcp/*.sh deploy/local/*.sh\n'; bad=1
  else printf ' ○ 스크립트 줄바꿈(LF)\n'; fi
  acct="$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -n1)"
  if [[ -n "$acct" ]]; then printf ' ○ 로그인 계정 %s\n' "$acct"; else printf ' × gcloud 로그인 안 됨 → gcloud auth login\n'; bad=1; fi
  num="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true)"
  if [[ -n "$num" ]]; then printf ' ○ 프로젝트 접근(번호 %s)\n' "$num"; else
    printf ' × 프로젝트 %s 에 접근할 수 없어요 → 프로젝트 ID(이름 아님)·권한 확인\n' "$PROJECT_ID"; bad=1; fi
  case "$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingEnabled)' 2>/dev/null || true)" in
    True) printf ' ○ 결제 계정 연결\n' ;;
    False) printf ' × 결제 계정이 연결되지 않아 Cloud SQL·Memorystore 를 만들 수 없어요 → 콘솔 → 결제\n'; bad=1 ;;
    *) printf ' △ 결제 연결을 확인하지 못했어요(콘솔 → 결제에서 확인)\n' ;;
  esac
  local s missing=()
  for s in aidul-mysql-password aidul-jwt-secret aidul-api-keys "$DEMO_SECRET"; do secret_exists "$s" || missing+=("$s"); done
  if ((${#missing[@]})); then printf ' △ 아직 없는 비밀값: %s → %s setup\n' "${missing[*]}" "$0"; else printf ' ○ 비밀값 4개(Secret Manager)\n'; fi
  [[ -f "$ROOT_DIR/.gcloudignore" ]] && printf ' ○ .gcloudignore(비밀값·Redis 덤프·영상은 업로드 제외)\n' || printf ' △ .gcloudignore 없음\n'
  printf ' ○ CORS_ORIGINS: %s\n' "$(keep_or_default CORS_ORIGINS "$(default_cors)")"
  if [[ -f "$LAST_IMAGE_FILE" ]]; then printf ' ○ 마지막 build 이미지: %s\n' "$(head -n1 "$LAST_IMAGE_FILE")"; else printf ' △ build 기록 없음 → %s build\n' "$0"; fi
  if ((bad)); then printf '결과: 오류가 있어요 — 위 → 안내대로 고친 뒤 다시\n'; return 1; fi
  printf '결과: 배포할 준비가 됐어요\n'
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
  curl -fsS "$url/healthz" && echo || echo "/healthz 응답 없음"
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
  local DEPLOY_IMG CORS
  DEPLOY_IMG="$(deploy_image)"
  CORS="$(keep_or_default CORS_ORIGINS "$(default_cors)")"
  [[ -n "$CORS" ]] || die "CORS_ORIGINS 를 정하지 못했어요 → export CORS_ORIGINS=https://<서비스 주소>"
  log "배포 이미지: $DEPLOY_IMG · CORS_ORIGINS: $CORS"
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
    --port 8080 --memory 2Gi --cpu 2 --concurrency 40 --timeout 60 \
    --min-instances 1 --max-instances 10 \
    --execution-environment gen2 --no-cpu-throttling \
    --add-volume "name=reports,type=cloud-storage,bucket=${PROJECT_ID}-aidul-reports" \
    --add-volume-mount "volume=reports,mount-path=/app/reports" \
    --allow-unauthenticated \
    --add-cloudsql-instances "$SQL_CONN" \
    --vpc-connector "$VPC_CONNECTOR" --vpc-egress private-ranges-only \
    --set-env-vars "^@^ENV=production@LOG_JSON=true@USE_MYSQL=true@MYSQL_USER=aidul@MYSQL_DATABASE=aidul@MYSQL_UNIX_SOCKET=/cloudsql/${SQL_CONN}@REDIS_URL=redis://${REDIS_HOST}:6379/0@JOB_RUNNER=background@LLM_PROVIDER=auto@DEMO_PASSWORD=@DEMO_ACCOUNTS_VERSION=${DEMO_VER}@DEMO_ALLOW_WEAK_PASSWORD=${DEMO_WEAK}@DEMO_ACCOUNTS_EXPIRE_AT=${DEMO_EXPIRE}@TRUSTED_PROXY_HOPS=1@RATE_LIMIT_LOGIN=${LOGIN_LIMIT}@OPS_USERNAMES=${OPS_USERS}@ALLOWED_HOSTS=${ALLOWED_HOSTS:-*.run.app}@CORS_ORIGINS=${CORS}" \
    --set-secrets "MYSQL_PASSWORD=aidul-mysql-password:latest,JWT_SECRET=aidul-jwt-secret:latest,API_KEYS=aidul-api-keys:latest,OPENAI_API_KEY=aidul-openai-api-key:latest,DATA_GO_KR_SERVICE_KEY=aidul-data-go-kr-key:latest,CAREERNET_API_KEY=aidul-careernet-key:latest,KOSIS_API_KEY=aidul-kosis-key:latest,DEMO_ACCOUNTS=${DEMO_SECRET}:${DEMO_VER}"
  URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --project "$PROJECT_ID" --format='value(status.url)')"
  log "배포 완료: $URL"
  curl -fsS "$URL/healthz" && echo
  log "운영에서는 /docs 가 404 여야 합니다:"; curl -s -o /dev/null -w '%{http_code}\n' "$URL/docs"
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

case "${1:-help}" in
  doctor) doctor ;;
  status) status ;;
  setup) setup ;;
  build) build ;;
  deploy) deploy ;;
  all) setup; build; deploy ;;
  demo-accounts) demo_accounts ;;
  demo-expiry) demo_expiry ;;
  verify-login) verify_login ;;
  *) echo "사용법: $0 [doctor|setup|build|deploy|all|status|demo-accounts|demo-expiry|verify-login]"; [[ "${1:-help}" == help ]] || exit 2 ;;
esac
