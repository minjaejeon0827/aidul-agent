#!/usr/bin/env bash
# 아이들 에이전트 — 웹크롤러 자동 수집을 GCP 에서 돌리기(Cloud Run Job + Cloud Scheduler). AWS 미사용.
#
# 왜 필요한가요?
#   운영 웹 이미지(Dockerfile)에는 수집기·크롬이 없어서 웹 서버 안 자동 수집 스케줄러가 꺼져 있습니다.
#   대신 Cloud Scheduler 가 매일 00:00~05:50(한국 시각) 10분마다 Cloud Run Job 을 깨우고,
#   Job 이 `python -m crawler.auto_run` 을 한 번 실행해 같은 Cloud SQL 의 quote_candidates·quote_source_checks 에 저장합니다.
#   웹 서비스와 다른 컨테이너라 사용자 요청 처리(CPU·메모리)에 영향을 주지 않습니다.
#
# 사용(저장소 루트에서, deploy.sh setup 을 먼저 끝낸 뒤):
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh build      # 수집 전용 이미지 빌드·푸시(Cloud Build)
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh deploy     # Cloud Run Job 만들기·갱신
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh schedule   # Cloud Scheduler(00:00~05:50, 10분마다) 연결
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh run        # 시간대와 상관없이 지금 한 번(--force) — 배포 확인용
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh status     # 최근 실행·스케줄 확인
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh logs       # 최근 실행 기록 폴더의 run.log 끝부분(키·토큰 가림) + 원인 안내
#   PROJECT_ID=my-proj ./deploy/gcp/crawler_job.sh pause|resume   # 수집 잠시 멈춤·재개(사이트 장애·공지 대응)
#
# 이 스크립트는 샌드박스에서 GCP 에 실제로 실행해 보지 못했습니다. 스테이징 프로젝트에서 build → deploy → run → status 순서로
# 결과를 확인한 뒤 schedule 을 켜세요(docs/CRAWLER_AUTOMATION.md §6).
#
# 2026-12-17 개선(「연동 상태」 웹크롤러 '사용 안 함' — 운영에 수집 작업이 없었음):
#   - ./deploy/gcp/deploy.sh crawler 한 줄이 이 스크립트의 all(build → deploy → schedule → run)을 부르고 웹 서비스에 Job 이름을 알려 줌
#   - 나가는 IP(2026-12-17 오후): 웹 서비스가 서울 고정 IP(Cloud NAT)로 나가면 Job 도 같은 길로(egress-flags) — 자동 발견이
#     부르는 외교부(apis.data.go.kr)·열린국회정보가 공유 IP 풀을 막아 시간 초과가 나지 않게
#   - 외부 키: deploy.sh 와 같은 판정(key-flags) — 값이 있는 키만 연결(자리표시 'unset' 을 진짜 키로 넘기지 않음),
#     자동 발견이 쓰는 OpenAI·공공데이터·국립중앙도서관·열린국회정보 키가 Job 에도 들어감(예전에는 하나도 없었음)
#   - 버킷 마운트를 실행 사용자(uid 10001) 소유로 — 기본 root 소유라 reports/crawler_status.json 을 못 쓰던 함정
#   - build 가 이미지를 .last_crawler_image 에 기록 → deploy 만 따로 해도 IMAGE 를 몰라도 됨
#   - gcloud 질문 끄기(CLOUDSDK_CORE_DISABLE_PROMPTS=1 — deploy.sh 와 같은 이유)
#
# 2026-12-18 개선(운영 12-18 00:20 이후 밤새 아무것도 안 함 — 작품 찾기 0회):
#   - 원인은 스케줄러 기준(검토 대기 '문장' 500건 → 책 3권 12,661건이라 영원히 쉼). 기준은 수집 이미지 코드에서 고침
#     → 이 스크립트로 이미지를 다시 build·deploy 해야 반영됨(./deploy/gcp/deploy.sh crawler 한 줄)
#   - CRAWL_DISCOVERY_DIR=/app/reports/crawler(버킷 마운트): Job 은 실행마다 새 컨테이너라 작품 찾기가 만든 대기열 사본·
#     Open API 본문(외교부 연설문) 파일이 다음 칸 수집 전에 사라졌음(컨테이너 디스크는 휘발성) → 버킷에 둬 다음 실행이 읽음
#   - status: 마지막 자동 확인(언제·무엇을·왜 — 버킷의 crawler_status.json auto_run 구역)을 함께 보여 줌
#   - Job 시간 제한 600초 → 900초: 작품 찾기 9분 + 시작·정리 시간(끊기면 '마지막 확인' 기록이 남지 않음)
#
# 2026-12-18 오후 개선(12:12 '지금 한 번' 실패 — 작품 찾기 '수집기 종료 코드 1'):
#   - 원인: 작품 찾기가 공식 연설 Open API 클라이언트를 가져오며 app.core.errors → fastapi·slowapi 를 가져오는데 수집 이미지에
#     없었음(ModuleNotFoundError, 0.5초 만에 끝남). 12-10 부터 있던 문제가 작품 찾기가 처음 돈 오늘 드러남
#     → requirements-crawler.txt 에 추가 + Dockerfile.crawler 마지막 RUN python -m crawler.image_check(빠지면 '빌드'가 실패)
#   - logs: 버킷의 최근 실행 기록 폴더(crawler_runs/…/run.log) 끝부분을 키·토큰을 가려 보여 주고 원인 안내(run_logs.py --text).
#     자식 프로세스의 출력은 Cloud Logging 이 아니라 이 파일에만 있어 콘솔 로그로는 원인이 안 보였음
#   - status: 실패한 칸은 계획 이유 대신 결과 메시지(예외 종류 — 고치는 방법)를 보여 줌
set -euo pipefail
export CLOUDSDK_CORE_DISABLE_PROMPTS=1
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAST_CRAWLER_IMAGE_FILE="$SCRIPT_DIR/.last_crawler_image"   # build 가 올린 수집 이미지(저장소에 올리지 않음 — .gitignore)
RUN_UID="${RUN_UID:-10001}"                                   # Dockerfile.crawler 의 useradd --uid 와 같아야 함(시험으로 확인)

PROJECT_ID="${PROJECT_ID:?PROJECT_ID 를 지정하세요}"
REGION="${REGION:-asia-northeast3}"
REPO="${REPO:-aidul}"
SQL_INSTANCE="${SQL_INSTANCE:-aidul-mysql}"
SA_NAME="${SA_NAME:-aidul-run}"                       # deploy.sh 가 만든 실행 계정(Cloud SQL·Secret Manager 권한)
JOB="${JOB:-aidul-crawler}"
SCHEDULER_JOB="${SCHEDULER_JOB:-aidul-crawler-nightly}"
SCHEDULER_REGION="${SCHEDULER_REGION:-$REGION}"         # Cloud Scheduler 가 이 리전을 지원하지 않으면 asia-northeast1 등으로
SCHEDULE="${SCHEDULE:-*/10 0-5 * * *}"                 # 00:00, 00:10, … 05:50 (36회)
TIME_ZONE="${TIME_ZONE:-Asia/Seoul}"
INVOKER_NAME="${INVOKER_NAME:-aidul-scheduler}"        # Job 실행만 할 수 있는 별도 계정(최소 권한)
BUILD_SA_NAME="${BUILD_SA_NAME:-aidul-build}"           # 빌드 전용 계정(deploy.sh build-account 가 만듦, 2026-12-16 오후)
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE_GIVEN="${IMAGE:-}"                                 # 지정하지 않으면 build 기록(.last_crawler_image)
IMAGE="${IMAGE:-${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/aidul-crawler:${TAG}}"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
INVOKER_EMAIL="${INVOKER_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
BUILD_SA_EMAIL="${BUILD_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
BUILD_BUCKET="${PROJECT_ID}-aidul-build"
SQL_CONN="${PROJECT_ID}:${REGION}:${SQL_INSTANCE}"
REPORTS_BUCKET="${PROJECT_ID}-aidul-reports"            # 웹 서비스와 같은 버킷(/app/reports 에 마운트)
# 작품 찾기 대기열 사본·Open API 본문 파일 위치 — 버킷 마운트 안(실행마다 새 컨테이너여도 다음 칸이 읽음, 2026-12-18)
DISCOVERY_DIR="${DISCOVERY_DIR:-/app/reports/crawler}"
# Job 한 번의 최대 시간: 수집·작품 찾기 9분(CRAWL_RUN_TIMEOUT_MINUTES) + 컨테이너 시작(크롬 이미지)·멈춤 유예 15초·DB 기록.
# 예전 600초는 작품 찾기가 9분을 다 쓰면 마지막 기록 전에 Job 이 끊길 수 있어 900초로(쓴 만큼만 과금, 겹치면 GET_LOCK 이 건너뜀)
TASK_TIMEOUT="${TASK_TIMEOUT:-900s}"

log() { printf '\n[%s] %s\n' "$(date +%H:%M:%S)" "$*"; }

build() {
  # 2026-12-16 오후: 계정을 지정하지 않으면 Cloud Build 가 Compute Engine 기본 계정으로 빌드해 새 프로젝트에서 403
  # ('…-compute@developer… does not have storage.objects.get access') → deploy.sh 와 같은 빌드 전용 계정·버킷을 씀
  if ! CLOUDSDK_CORE_DISABLE_PROMPTS=1 gcloud iam service-accounts describe "$BUILD_SA_EMAIL" --project "$PROJECT_ID" \
      </dev/null >/dev/null 2>&1; then
    echo "빌드 전용 계정(${BUILD_SA_EMAIL})이 없어요 → 먼저 PROJECT_ID=${PROJECT_ID} ./deploy/gcp/deploy.sh build-account" >&2
    exit 2
  fi
  log "수집 전용 이미지 빌드·푸시(Cloud Build): $IMAGE — 빌드 계정 ${BUILD_SA_EMAIL}"
  local cfg
  cfg="$(mktemp)"
  cat > "$cfg" <<EOF
steps:
  - name: gcr.io/cloud-builders/docker
    args: ["build", "-f", "deploy/gcp/Dockerfile.crawler", "-t", "${IMAGE}", "."]
images: ["${IMAGE}"]
EOF
  gcloud builds submit --project "$PROJECT_ID" --region "$REGION" --config "$cfg" \
    --service-account "projects/${PROJECT_ID}/serviceAccounts/${BUILD_SA_EMAIL}" \
    --gcs-source-staging-dir "gs://${BUILD_BUCKET}/source" --gcs-log-dir "gs://${BUILD_BUCKET}/logs" . || { rm -f "$cfg"; return 1; }
  rm -f "$cfg"
  printf '%s\n' "$IMAGE" > "$LAST_CRAWLER_IMAGE_FILE"
  log "다음 단계: PROJECT_ID=${PROJECT_ID} $0 deploy (이미지 기록: ${IMAGE})"
}

deploy() {
  local flags key_secrets key_empty egress connector
  local -a net=()
  if [[ -z "$IMAGE_GIVEN" && "${FROM_ALL:-}" != "1" ]]; then
    if [[ -f "$LAST_CRAWLER_IMAGE_FILE" ]] && grep -q "/${PROJECT_ID}/" "$LAST_CRAWLER_IMAGE_FILE"; then
      IMAGE="$(head -n1 "$LAST_CRAWLER_IMAGE_FILE")"
    else
      echo "배포할 수집 이미지가 없어요 → 먼저 PROJECT_ID=${PROJECT_ID} $0 build (또는 IMAGE=<이미지 주소>)" >&2
      exit 2
    fi
  fi
  # 외부 키: deploy.sh 와 같은 판정 — 값이 있는 시크릿만 연결(이름만 받음, 값 없음)
  flags="$(PROJECT_ID="$PROJECT_ID" REGION="$REGION" "$SCRIPT_DIR/deploy.sh" key-flags)" || {
    echo "외부 키 판정 실패 — PROJECT_ID=${PROJECT_ID} ./deploy/gcp/deploy.sh doctor 로 확인" >&2; exit 1; }
  key_secrets="$(sed -n 's/^secrets=//p' <<<"$flags")"
  key_empty="$(sed -n 's/^empty=//p' <<<"$flags")"
  # 나가는 IP: 웹 서비스와 같은 판정(egress-flags) — 고정 IP 가 준비됐으면 커넥터 + 모든 트래픽(이름만 받음)
  egress="$(PROJECT_ID="$PROJECT_ID" REGION="$REGION" "$SCRIPT_DIR/deploy.sh" egress-flags 2>/dev/null || true)"
  connector="$(sed -n 's/^connector=//p' <<<"$egress")"
  [[ -z "$connector" ]] || net=(--vpc-connector "$connector" --vpc-egress all-traffic)
  local key_names
  key_names="$(sed -E 's/=[^,]*//g; s/^,//; s/,/ · /g' <<<"$key_secrets")"   # 이름만(시크릿 버전 표기 없이) 보기 좋게
  log "Cloud Run Job 배포: $JOB ($IMAGE) · 외부 키 연결: ${key_names:-없음} · 나가는 IP: ${connector:+고정 IP($(sed -n 's/^ip=//p' <<<"$egress"))}${connector:-공유 풀}"
  [[ -n "$connector" ]] || log "ℹ 공유 풀이면 작품 찾기의 외교부·국회 Open API 가 시간 초과로 '일부 실패'가 될 수 있어요 → ./deploy/gcp/deploy.sh egress(웹 서비스와 이 Job 을 함께 서울 고정 IP 로)"
  gcloud run jobs deploy "$JOB" \
    --project "$PROJECT_ID" --region "$REGION" --image "$IMAGE" \
    --service-account "$SA_EMAIL" \
    --tasks 1 --max-retries 0 --task-timeout "${TASK_TIMEOUT}" \
    --cpu 1 --memory 2Gi \
    --set-cloudsql-instances "$SQL_CONN" \
    --add-volume "name=reports,type=cloud-storage,bucket=${REPORTS_BUCKET},mount-options=uid=${RUN_UID};gid=${RUN_UID}" \
    --add-volume-mount "volume=reports,mount-path=/app/reports" \
    "${net[@]}" \
    --set-env-vars "^@^ENV=production@LOG_JSON=true@USE_MYSQL=true@MYSQL_USER=aidul@MYSQL_DATABASE=aidul@MYSQL_UNIX_SOCKET=/cloudsql/${SQL_CONN}@CORS_ORIGINS=${CORS_ORIGINS:-https://${JOB}.invalid}@CRAWL_TIMEZONE=${TIME_ZONE}@CRAWL_WINDOW_START=00:00@CRAWL_WINDOW_END=06:00@CRAWL_INTERVAL_MINUTES=10@CRAWL_SOURCES_PER_RUN=2@CRAWL_RUN_TIMEOUT_MINUTES=9@CRAWL_DISCOVERY_DIR=${DISCOVERY_DIR}${key_empty}" \
    --set-secrets "MYSQL_PASSWORD=aidul-mysql-password:latest,JWT_SECRET=aidul-jwt-secret:latest,API_KEYS=aidul-api-keys:latest${key_secrets}"
  log "확인: $0 run → $0 status"
}

schedule() {
  log "Cloud Scheduler API 활성화"
  gcloud services enable cloudscheduler.googleapis.com --project "$PROJECT_ID"

  log "Job 실행 전용 서비스 계정(최소 권한: 이 Job 의 run.invoker 만)"
  gcloud iam service-accounts describe "$INVOKER_EMAIL" --project "$PROJECT_ID" >/dev/null 2>&1 || \
    gcloud iam service-accounts create "$INVOKER_NAME" --display-name "Aidul crawler scheduler" --project "$PROJECT_ID"
  gcloud run jobs add-iam-policy-binding "$JOB" --project "$PROJECT_ID" --region "$REGION" \
    --member "serviceAccount:${INVOKER_EMAIL}" --role roles/run.invoker >/dev/null

  local uri="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs/${JOB}:run"
  local args=(--project "$PROJECT_ID" --location "$SCHEDULER_REGION" --schedule "$SCHEDULE" --time-zone "$TIME_ZONE"
              --uri "$uri" --http-method POST --oauth-service-account-email "$INVOKER_EMAIL")
  if gcloud scheduler jobs describe "$SCHEDULER_JOB" --project "$PROJECT_ID" --location "$SCHEDULER_REGION" >/dev/null 2>&1; then
    log "Cloud Scheduler 갱신: $SCHEDULER_JOB ($SCHEDULE, $TIME_ZONE)"
    gcloud scheduler jobs update http "$SCHEDULER_JOB" "${args[@]}"
  else
    log "Cloud Scheduler 만들기: $SCHEDULER_JOB ($SCHEDULE, $TIME_ZONE)"
    gcloud scheduler jobs create http "$SCHEDULER_JOB" "${args[@]}" \
      --description "아이들 에이전트 웹크롤러 자동 수집(00:00~05:50 10분마다)"
  fi
}

run_now() {
  log "지금 한 번 실행(--force, 시간대 무시): $JOB"
  gcloud run jobs execute "$JOB" --project "$PROJECT_ID" --region "$REGION" --args="--force" --wait
}

# 마지막 자동 확인(2026-12-18): 버킷의 crawler_status.json 에서 auto_run 구역만 읽어 한 줄로(값·본문 없음, 읽기 전용).
# '쉼'도 이유와 함께 남으므로 '밤새 아무것도 안 함'이 기준 때문인지(정상) 스케줄러·Job 문제인지 Ubuntu 에서 바로 구분됨
last_tick() {
  local raw
  raw="$(timeout 60 gcloud storage cat "gs://${REPORTS_BUCKET}/crawler_status.json" --project "$PROJECT_ID" \
           </dev/null 2>/dev/null || true)"
  if [[ -z "$raw" ]]; then
    echo "  기록 파일이 아직 없어요(버킷 gs://${REPORTS_BUCKET}/crawler_status.json) — Job 이 한 번도 돌지 않았거나 권한 문제"
    return 0
  fi
  python3 -c '
import json, sys
from datetime import datetime, timedelta, timezone
try:
    tick = (json.loads(sys.stdin.read() or "{}") or {}).get("auto_run") or {}
except ValueError:
    tick = {}
if not tick:
    print("  마지막 자동 확인 기록이 없어요 — 새 수집 이미지로 ./deploy/gcp/deploy.sh crawler 를 하면 10분마다 남아요")
    raise SystemExit(0)
at = datetime.fromisoformat(str(tick.get("at", "")).replace("Z", "+00:00"))
kst = at.astimezone(timezone(timedelta(hours=9)))
task, result, code = tick.get("task", "-"), tick.get("status", "-"), tick.get("exit_code", "-")
print(f"  시각(한국) {kst:%m-%d %H:%M} · 할 일 {task} · 결과 {result} · 종료 코드 {code}")
why = str(tick.get("reason") or tick.get("message") or "")[:300]
if result != "idle" and tick.get("message"):
    why = str(tick["message"])[:300]   # 완료·실패는 결과가 이유(예: ModuleNotFoundError … — 고치는 방법)
if why:
    print(f"  이유 {why}")
' <<<"$raw" || echo "  기록을 읽지 못했어요(형식 오류) — 「연동 상태」 웹크롤러 줄을 보세요"
}

status() {
  log "최근 Job 실행"
  gcloud run jobs executions list --job "$JOB" --project "$PROJECT_ID" --region "$REGION" --limit 10
  log "스케줄"
  gcloud scheduler jobs describe "$SCHEDULER_JOB" --project "$PROJECT_ID" --location "$SCHEDULER_REGION" \
    --format='table(name.basename(),schedule,timeZone,state,lastAttemptTime)' || true
  log "마지막 자동 확인(10분마다 '언제·무엇을·왜' — 쉼도 이유와 함께)"
  last_tick
  log "DB 기록(수집 결과 요약)은 웹 「연동 상태」 탭의 '웹크롤러' 줄에서 확인하세요."
}

# 최근 실행 기록 폴더의 run.log 끝부분(2026-12-18 오후). 자식 프로세스(수집·작품 찾기·원문 대조)의 출력은 이 파일에만 있음.
# RUNS=3 이면 최근 3개, LOG_LINES=80 이면 80줄. 값은 run_logs.py --text 가 가림(키·토큰), 읽기 전용
logs() {
  local runs="${RUNS:-1}" lines="${LOG_LINES:-40}" dirs d
  log "최근 Job 실행 5개(성공·실패)"
  gcloud run jobs executions list --job "$JOB" --project "$PROJECT_ID" --region "$REGION" --limit 5 </dev/null || true
  dirs="$(timeout 60 gcloud storage ls "gs://${REPORTS_BUCKET}/crawler_runs/" --project "$PROJECT_ID" </dev/null 2>/dev/null \
            | grep -E '/[0-9]{8}T[0-9]{6}_[0-9]+_(crawl|verify|discover)/$' | sort | tail -n "$runs" || true)"
  if [[ -z "$dirs" ]]; then
    echo "  실행 기록 폴더가 아직 없어요(버킷 gs://${REPORTS_BUCKET}/crawler_runs/) — Job 이 수집·작품 찾기를 한 번도 시작하지 않았어요"
    return 0
  fi
  while IFS= read -r d; do
    log "실행 기록 ${d%/}/run.log — 마지막 ${lines}줄(키·토큰은 가림)"
    timeout 60 gcloud storage cat "${d}run.log" --project "$PROJECT_ID" </dev/null 2>/dev/null \
      | python3 "$SCRIPT_DIR/run_logs.py" --text --max-lines "$lines" || echo "  run.log 를 읽지 못했어요(권한·네트워크)"
  done <<<"$dirs"
}

pause_resume() {
  gcloud scheduler jobs "$1" "$SCHEDULER_JOB" --project "$PROJECT_ID" --location "$SCHEDULER_REGION"
}

case "${1:-}" in
  build) build ;;
  deploy) deploy ;;
  schedule) schedule ;;
  run) run_now ;;
  status) status ;;
  logs) logs ;;
  pause) pause_resume pause ;;
  resume) pause_resume resume ;;
  all)   # deploy.sh crawler 가 부름: 빌드 → 배포 → 스케줄 → 지금 한 번(실패해도 스케줄은 남김 — status 로 확인)
    FROM_ALL=1; build; deploy; schedule
    run_now || log "지금 한 번 실행이 실패했어요 — 원인: PROJECT_ID=${PROJECT_ID} $0 logs (run.log 끝부분·원인 안내), 기록: $0 status (스케줄은 켜져 있음)" ;;
  *) echo "사용법: $0 [build|deploy|schedule|run|status|logs|pause|resume|all]"; exit 2 ;;
esac
