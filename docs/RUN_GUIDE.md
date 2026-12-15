# 실행 가이드

## 0. 준비물

| 도구 | 버전 | 필수 여부 |
|---|---|---|
| Python | 3.13 | 필수 |
| Node.js | 22 | 화면 빌드 시 |
| MySQL | 8.0 | 선택(없으면 개발 모드에서 메모리 저장소로 자동 전환, 운영은 필수) |
| Redis | 7 | 선택(없으면 그림 세션·속도 제한을 메모리에 보관, 단일 인스턴스 한정) |
| Google Chrome + chromedriver | 같은 메이저 버전 | 크롤러의 Selenium 경로만 |
| Docker | 24+ | 컨테이너 실행 시 |

## 1. 가장 빨리 띄우기(5분, DB 없이)

```bash
cd backend
python -m pip install -r requirements-dev.txt
python -m playwright install chromium   # 추가 - 실제 브라우저 프로그램 (Chromium) .venv\Scripts\python.exe -m playwright install chromium 따로 설치 필수!(AppData\Local\ms-playwright 폴더 있어야 함.)
cp .env.example .env
# .env 에서 최소한 아래만 바꾸세요
#   API_KEYS=<아무 긴 문자열>   JWT_SECRET=<32자 이상>   DEMO_PASSWORD=<데모 비밀번호>
#   USE_MYSQL=false   REDIS_URL=

python scripts/build_quote_dataset.py      # 문구 데이터(JSON·CSV)
python scripts/build_golden.py             # 골든셋
python scripts/make_sample_drawings.py     # 예시 그림 12장
python scripts/publish_samples.py          # 화면용 예시 그림 복사

cd ../frontend && npm ci && npm run build   # → backend/static
cd ../backend && python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

브라우저에서 `http://127.0.0.1:8000` 을 열고 `demo` / `.env` 의 `DEMO_PASSWORD` 로 로그인합니다. 개발 모드(`ENV=development`)에서는 `http://127.0.0.1:8000/docs` 에 Swagger 가 열립니다.

데모 계정(2026-12-15): `.env.example` 그대로면 `demo`·`demo1`·`demo2`·`demo3` / `0000` 입니다(`DEMO_PASSWORD=0000`, `DEMO_ACCOUNTS=demo1:0000,demo2:0000,demo3:0000`). 이미 쓰던 `.env` 가 있으면 이 줄들과 `DEMO_ALLOW_WEAK_PASSWORD=true` 를 옮겨 적고 서버를 다시 켜세요. 서버를 켠 채로 `make login-check PY=python` 하면 계정마다 로그인되는지 보여 줍니다. 자세한 설명: [DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md).

화면을 고치면서 보려면 `cd frontend && npm run dev`(5173 포트, `/api` 는 8000 으로 프록시)를 함께 켭니다.

## 2. MySQL·Redis 까지 붙여서 실행

```sql
-- MySQL 8 (root 로)
CREATE DATABASE aidul CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'aidul'@'localhost' IDENTIFIED BY '<비밀번호>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, INDEX, ALTER, REFERENCES ON aidul.* TO 'aidul'@'localhost';
-- 통합 테스트용(선택)
CREATE DATABASE aidul_test CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
GRANT ALL ON aidul_test.* TO 'aidul'@'localhost';
```

`.env` 에 `USE_MYSQL=true`, `MYSQL_PASSWORD=<비밀번호>`, `REDIS_URL=redis://127.0.0.1:6379/0` 을 넣고 서버를 다시 켜면, 시작할 때 스키마(`app/db/schema.sql`)를 적용하고 문구·태그 코드를 동기화합니다. `/healthz` 에서 `"store":"mysql"`, `"session_store":"redis"` 를 확인하세요.

Celery 워커를 쓰려면(선택):

```bash
# .env: JOB_RUNNER=celery, CELERY_BROKER_URL=redis://127.0.0.1:6379/1, CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/2
celery -A app.tasks.celery_app.celery_app worker --loglevel=INFO --concurrency=2
```

## 3. OpenAI 연결(온라인 모드)

`.env` 에 `OPENAI_API_KEY` 를 넣고 `LLM_PROVIDER=auto`(또는 `openai`)로 두면 gpt-6-luna(선택·추측)와 text-embedding-3-large(검색)를 씁니다. 임베딩이 바뀌면 FAISS 인덱스는 내용 해시를 보고 자동으로 다시 만듭니다. 외부 호출이 실패하면 요청 단위로 오프라인 엔진으로 대체되고 응답의 `engine.llm` 에 표시됩니다.

Kanana Safeguard 를 쓰려면 vLLM 등 OpenAI 호환 서버로 `kakaocorp/kanana-safeguard-8b`·`kanana-safeguard-prompt-2.1b` 를 띄운 뒤 `KANANA_SAFEGUARD_URL`, `KANANA_PROMPT_GUARD_URL` 을 설정합니다.

## 4. Docker Compose

```bash
cp backend/.env.example backend/.env      # 값 채우기(MYSQL_PASSWORD 등)
export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호>
docker compose up --build                 # http://localhost:8080
docker compose --profile mcp up           # MCP(streamable-http :8765) 포함 — AIDUL_MCP_ACCESS_TOKENS 필요
```

이미지에 양자화 분류기(torch CPU)를 넣으려면 `docker build --build-arg WITH_ML=true -t aidul-agent:ml .`

## 5. GCP Cloud Run 배포

```bash
gcloud auth login && gcloud config set project <PROJECT_ID>
export PROJECT_ID=<PROJECT_ID> CORS_ORIGINS=https://<서비스 도메인>
./deploy/gcp/deploy.sh setup     # API 활성화, Artifact Registry, Cloud SQL, Memorystore, VPC 커넥터, 버킷, 비밀값
./deploy/gcp/deploy.sh build     # Cloud Build 로 이미지 빌드·푸시
./deploy/gcp/deploy.sh deploy    # Cloud Run 배포 + /healthz 확인 + /docs 404 확인
```

**팀원 데모 계정(2026-12-15)** — 위 `deploy` 만으로는 계정이 '없음'으로 배포됩니다. 이어서 아래를 한 번 실행하면 Secret Manager 에 계정을 넣고(화면에 보이지 않게 입력), 그 버전으로 고정한 새 리비전을 띄운 뒤 계정마다 로그인해 봅니다.

```bash
./deploy/gcp/deploy.sh demo-accounts   # 입력 예: demo:0000,demo1:0000,demo2:0000,demo3:0000 → 사용 기한(기본 30일 뒤)
./deploy/gcp/deploy.sh verify-login    # 언제든 다시 확인(○/×, 비밀번호 출력 없음)
DEMO_ACCOUNTS_EXPIRE_AT=2027-03-31 ./deploy/gcp/deploy.sh demo-expiry   # 기간 연장
```

팀원 안내는 [팀원 데모 계정 안내](templates/TEAM_ACCOUNT_HANDOVER_TEMPLATE.md)(비밀번호는 따로 전달), 배포 뒤 기록은 [배포 뒤 로그인 확인 기록](templates/DEPLOY_LOGIN_CHECK_TEMPLATE.md)을 씁니다. 이유·문제 해결: [DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md).

CI/CD 는 `deploy/gcp/cloudbuild.yaml`(테스트 → Bandit·pip-audit → 빌드 → 배포)을 Cloud Build 트리거에 연결합니다. 롤백: `gcloud run services update-traffic aidul-agent --region asia-northeast3 --to-revisions <이전 리비전>=100`.

웹크롤러 자동 수집(운영): 웹 이미지에는 수집기·크롬이 없으므로 Cloud Scheduler(매일 00:00~05:50, 10분마다)가 수집 전용 Cloud Run Job 을 깨웁니다. `./deploy/gcp/crawler_job.sh build → deploy → run → schedule` 순서로 설정합니다([웹크롤러 자동 수집 §9](CRAWLER_AUTOMATION.md#9-운영gcp--cloud-scheduler--cloud-run-job)).

## 6. MCP 서버

```bash
cd backend
python -m app.mcp_server.server                                   # stdio(Claude Desktop 등)
python -m app.mcp_server.server --transport streamable-http --port 8765   # 로컬 HTTP
python scripts/mcp_smoke_client.py                                # 도구 전부 한 번씩 호출(서버 실행 중)
```

Claude Desktop 설정 예: `mcp/claude_desktop_config.example.json` · 원격 연결 예: `mcp/remote_http.example.json`. 외부에 열 때는 `AIDUL_MCP_ACCESS_TOKENS` 를 설정해야 기동됩니다.

## 7. 테스트·평가·보안 점검
### 참고: 사용 중인 PC가 Window OS인 경우 Windows PowerShell 프로그램 실행 -> winget install ezwinports.make 명령어 실행 -> make 프로그램 설치 -> VSCode 종료 및 재실행 -> VSCode 터미널 make --version 명령어 실행 -> make 설치 여부 확인 필수!

![Windows PowerShell - make 프로그램 설치](images/install_ezwinports.make.png)

```bash
# Linux, macOS 실행 명령어
make test        # pytest(커버리지) + vitest
make run         # 백엔드 서버 켜기 (켜 둔 채로 두기) Makefile에서 uvicorn을 실행하는 타깃 이름으로
make e2e         # 브라우저 E2E(서버 실행 중) / 서버가 뜬 뒤 E2E 실행 / 결과와 스크린샷은 backend/reports/e2e/ 디렉토리 저장
make eval        # 골든셋 평가 → backend/reports/eval_report.md
make security    # Bandit + pip-audit
make redteam     # Promptfoo(서버 실행 중, AIDUL_API_KEY 필요)
make quantize    # FP32 / PTQ 동적·정적 / QAT 비교 → backend/reports/quantization_report.md
make openapi     # docs/api/openapi.json

# Window 실행 명령어
make test PY=python        # pytest(커버리지) + vitest
make run PY=python         # 백엔드 서버 켜기 (켜 둔 채로 두기) Makefile에서 uvicorn을 실행하는 타깃 이름으로
make e2e PY=python         # 브라우저 E2E(서버 실행 중) / 서버가 뜬 뒤 E2E 실행 / 결과와 스크린샷은 backend/reports/e2e/ 디렉토리 저장
make eval PY=python        # 골든셋 평가 → backend/reports/eval_report.md
make security PY=python    # Bandit + pip-audit
make redteam PY=python     # Promptfoo(서버 실행 중, AIDUL_API_KEY 필요)
make quantize PY=python    # FP32 / PTQ 동적·정적 / QAT 비교 → backend/reports/quantization_report.md
make openapi PY=python     # docs/api/openapi.json
```

MySQL 통합 테스트까지 돌리려면 `backend` 디렉토리에서 아래처럼 실행합니다(`aidul_test` DB 필요). 환경 변수 지정 문법이 셸마다 다릅니다.

```bash
cd backend
# macOS·Linux·Git Bash
AIDUL_TEST_MYSQL=1 MYSQL_PASSWORD=<비밀번호> python -m pytest tests -q
```

```powershell
cd backend
# Windows PowerShell (VAR=값 명령 형식을 지원하지 않음)
$env:AIDUL_TEST_MYSQL = "1"; $env:MYSQL_PASSWORD = "<비밀번호>"; python -m pytest tests -q
# 끝난 뒤 지우기(선택)
Remove-Item Env:AIDUL_TEST_MYSQL, Env:MYSQL_PASSWORD
```

### 7.1 무슨 그림일까? 대화 평가(2026-12-14, 실제 그림은 테스트 전용)

실제 아이 그림으로 6가지 기준(시각적 단서·유아 말투·힌트 유도·힌트 반영·정답-그림 연결·촬영 상태 안정성)을 봅니다. 그림·결과는 `backend/evaluation/private/`(git·도커 제외)에만 남습니다. 자세한 기준: [DRAWING_DIALOGUE.md](DRAWING_DIALOGUE.md) §6.

```powershell
cd backend
# 1) 그림 폴더(파일 이름 = 아이 설명)를 번호(D01…)로 복사 — 파일 이름은 AI 에 보내지 않음
python -m evaluation.drawing_dialogue.import_drawings --src "D:\minjae\유치원그림"
# 2) 키 없이(규칙 엔진 기준선)
python -m evaluation.drawing_dialogue.run --engine offline
# 3) 실제 GPT + LLM 심판, 그림마다 3번
$env:OPENAI_API_KEY="<키>"; python -m evaluation.drawing_dialogue.run --engine openai --judge --repeat 3
```

결과: `evaluation/private/reports/` 의 `.md`(기준별 점수·고칠 사례·대화 전문), `.json`, `_human_review.csv`(엑셀에서 사람 점수). 그림 놀이 설정은 `.env.example` 의 '무슨 그림일까?(대화형 놀이)' 묶음(`DRAWING_*`)에 있습니다.

## 8. 수집기(크롤러)

```bash
python -m crawler.run_crawl --fixtures tests/fixtures/crawler --out data/candidates_fixture   # 오프라인 재현
python -m crawler.run_crawl --out data/candidates --mysql                                     # 실제 수집(인터넷 필요)
python -m crawler.verify_sources                                                              # 등록 문구 원문 대조
```

Selenium 은 크롬과 같은 메이저 버전의 chromedriver 가 필요합니다. `CHROMEDRIVER_PATH` 를 지정하거나 `pip install chromedriver-py==<크롬 버전>` 을 쓰세요.

### 8.1 자동 수집 — 명령을 치지 않아도 됩니다

`.env` 가 `USE_MYSQL=true` 이고 `ENV=development`(또는 `production`)이면 **FastAPI 를 켜는 것만으로** 웹크롤러 자동 수집이 켜집니다. 위 8번 명령은 직접 확인하고 싶을 때만 쓰면 됩니다. 서버 터미널에 아래 줄이 보이면 동작 중입니다.

```text
INFO app.services.crawl_scheduler: 웹크롤러 자동 수집 켜짐: 00:00~06:00 (Asia/Seoul) · 10분마다 · 소스 7곳 · 한 번에 2곳
```

| 언제 | 무엇을 | 어디에 저장 |
|---|---|---|
| 서버를 처음 켰는데 수집 기록이 하나도 없을 때(30초 뒤 한 번) | 소스 2곳 수집 | `quote_candidates` |
| 매일 00:00~05:50, 10분마다 확인 | 차례가 된 소스를 2곳씩 수집 → 다 돌면 원문 대조 1번 → 나머지 시간은 확인만 | `quote_candidates` · `quote_source_checks` · `crawl_runs` · `crawl_source_state` |
| 06:00 | 새로 시작하지 않고, 돌던 수집은 모은 후보를 저장한 뒤 정리 | |

수집기는 FastAPI 와 **다른 프로세스(낮은 CPU 우선순위)** 로 돌아서 다른 사용자의 요청 처리를 막지 않습니다. 이미 모은 페이지는 다시 받지 않고(완료 목록), 수집할 것이 없으면 새 작품을 찾습니다(§8.2). 자세한 이유·측정 결과: [웹크롤러 자동 수집 설계·운영 문서](CRAWLER_AUTOMATION.md).

```bash
cd backend
python -m crawler.auto_run --force    # 새벽까지 기다리지 않고 지금 한 칸 실행(서버가 켜져 있어도 됨, 동시 실행은 잠금으로 방지)
python -m crawler.auto_run --status   # 최근 자동 수집 기록 요약(JSON)
python -m crawler.auto_run            # 지금이 수집 시간대면 한 칸 실행(외부 작업 스케줄러가 부르는 명령)
python -m crawler.auto_run --loop     # 웹 서버 없이 스케줄러만 계속(수집 전용 서버, 멈추려면 Ctrl+C)
```

- **확인**: 화면 「연동 상태」 → 연동 점검하기 → '웹크롤러' 줄의 `자동 수집 스케줄러`(켜짐·다음 확인 시각) · `최근 자동 수집` · `최근 자동 원문 대조`.
- **설정**: `.env` 의 `CRAWL_*`(`.env.example` 주석에 기본값). 지금 바로 시험하려면 `CRAWL_WINDOW_START`·`CRAWL_WINDOW_END` 를 지금 시각으로, `CRAWL_INTERVAL_MINUTES=2` 로 바꾸고 서버 재시작 → 확인 후 원래대로. 끄려면 `CRAWL_SCHEDULE=false`.
- **PC 를 밤새 켜 둘 때**: Windows 가 절전에 들어가면 수집도 멈춥니다(놓친 칸은 건너뜀). 웹 서버를 끄고도 돌리려면 Windows 작업 스케줄러 등록 방법을 보세요([§8.1](CRAWLER_AUTOMATION.md#81-선택-웹-서버를-끄고도-수집하고-싶을-때--windows-작업-스케줄러)).
- **MySQL 통합 테스트(자동 수집)**: `AIDUL_TEST_MYSQL=1` 과 `MYSQL_PASSWORD` 가 있을 때만 돌고(없으면 건너뜀), DB 이름은 `MYSQL_TEST_DATABASE`(기본 `aidul_test`)로 지정합니다.

```powershell
cd backend
$env:AIDUL_TEST_MYSQL = "1"; $env:MYSQL_PASSWORD = "<비밀번호>"; $env:MYSQL_TEST_DATABASE = "aidul_test"; python -m pytest tests/test_crawl_scheduler_mysql.py -q
```

### 8.2 자동 발견(새 작품 찾기)과 「웹크롤러」 탭

수집 대기열이 비면 스케줄러가 **스스로 새 작품을 찾아**(OpenAI 키가 있으면 LLM, 없으면 기본 목록 → Wikidata·Gutendex·위키문헌으로 저작권·문서 확인) `backend/data/crawler/sources.yaml`(대기열)에 올리고, 수집이 끝난 페이지는 `completed_sources.yaml`(완료 목록)로 옮깁니다. 이미 모은 페이지는 다시 수집하지 않습니다. 두 YAML 은 MySQL 에서 다시 만드는 **사본**이므로 직접 고치지 않습니다. 순서·이유: [CRAWLER_AUTOMATION §14](CRAWLER_AUTOMATION.md#14-자동-발견--새-작품-찾기와-웹크롤러-탭2026-12-09-개선).

```powershell
cd backend
python -m crawler.discover --mysql                                           # 지금 새 작품 찾기(인터넷 필요, 1~3단계)
python -m crawler.discover --mysql --fixtures tests/fixtures/crawler --per-region 4   # 인터넷 없이(가짜 API)
python -m crawler.auto_run --force                                           # 대기열 2쪽 수집 → 완료 목록(4·5단계)
```

- **화면**: 「웹크롤러」 탭(「연동 상태」와 같은 계정에만 보임) → 기준 날짜 → 하루·이번 달·올해 파이 차트, 최근 12개월 선 그래프, 수집한 글 게시판. 글 제목을 누르면 오른쪽에 원문이 열리고, 열린 채로 다른 차트·검색을 계속 쓸 수 있습니다(Esc 로 닫기).
- **설정**: `CRAWL_DISCOVERY=false`(새 작품 찾기 끔), `CRAWL_DISCOVERY_LLM=seed`(LLM 안 씀), `CRAWL_RECRAWL_COMPLETED=true`(예전처럼 재수집). 나머지는 `.env.example` 의 `CRAWL_DISCOVERY_*` 주석.
- **새 테이블**: 서버를 켜면 `schema.sql` 이 `crawl_works`·`crawl_work_pages`·`crawl_api_calls` 를 자동으로 만듭니다(기존 표는 바꾸지 않음).
- **MySQL 통합 테스트(자동 발견)**: 위와 같은 환경 변수로 `python -m pytest tests/test_crawler_discovery_mysql.py -q`

### 8.3 출처형 자동 발견(공식 연설 Open API·웹 검색)과 승인 도메인

자동 발견은 세 갈래로 후보를 찾습니다: **문학 작품**(§8.2) · **공식 연설 Open API**(외교부 연설문, 국회 외빈·취임·시정연설 회의록) · **OpenAI 웹 검색**(검색 → JSON 정리 두 번 호출). 수집은 **승인된 도메인만** 하고, 새 도메인은 '승인 대기'로 쌓여 담당자가 승인합니다. 순서·이유: [CRAWLER_AUTOMATION §15](CRAWLER_AUTOMATION.md#15-출처형-자동-발견--공식-연설-open-apiopenai-웹-검색승인-도메인2026-12-10-개선).

**① 키 넣기(backend/.env)** — 비어 있으면 그 API 는 '건너뜀(인증키 없음)'으로 남고 나머지는 그대로 돌아갑니다.

| 변수 | 어디서 | 쓰는 Open API |
|---|---|---|
| `NL_CERT_KEY` | 국립중앙도서관 Open API 인증키 신청 | 14 ISBN 서지정보(출판사 소개 확인) |
| `ASSEMBLY_API_KEY` | 열린국회정보 인증키 신청 | 15 외빈연설 · 17 대통령취임연설 · 18 대통령시정연설 회의록 |
| `DATA_GO_KR_SERVICE_KEY`(기존) | 공공데이터포털에서 **외교부_연설문 활용신청** | 16 외교부 연설문 |
| `OPENAI_API_KEY`(기존) | — | 웹 검색 갈래(없으면 기본 출처 목록) |

키를 넣고 서버를 다시 시작한 뒤 「연동 상태」 → **다시 점검하기** 에서 14~18 줄이 '응답'인지 확인합니다.

**② 실행**

```powershell
cd backend
python -m crawler.discover --mysql                                   # 세 갈래 모두(인터넷 필요)
python -m crawler.discover --mysql --lanes official,web              # 공식 연설·웹 검색만
python -m crawler.discover --mysql --ignore-backlog                  # 검토 대기 후보가 500건 이상이어도 이번만 찾기
python -m crawler.discover --mysql --fixtures tests/fixtures/crawler --per-region 4 --ignore-backlog   # 인터넷 없이(가짜 API·고정 HTML/PDF)
python -m crawler.auto_run --force                                   # 대기열 2쪽씩 수집(반복)
python -c "import json;print(json.load(open('reports/crawler_status.json',encoding='utf-8'))['discover'].get('skipped'))"   # 건너뛴 이유
```

**③ 승인 대기 도메인 처리(매일)** — 양식: [`docs/templates/CRAWL_DOMAIN_APPROVAL_TEMPLATE.md`](templates/CRAWL_DOMAIN_APPROVAL_TEMPLATE.md)

```powershell
python -m crawler.domains list --status pending                     # 승인 대기(본 횟수·처음 본 주소)
python -m crawler.domains approve www.example.or.kr --types publisher_intro --note "이용약관 확인: 출처 표시 시 인용 허용" --by 홍길동
python -m crawler.domains block www.example.com --note "개인 블로그 — 원출처 아님" --by 홍길동
```

승인하면 **다음 자동 발견 실행**에서 그 도메인의 대기 출처를 다시 확인해 대기열에 넣습니다. 권리가 살아 있는 출처는 `[확인 필요·최소 수집]` 으로 들어가 후보 문장과 앞뒤 1문장만 보관하고, 「웹크롤러」 게시판에 '서비스 금지'로 표시됩니다. 서비스에 쓰려면 [`SOURCE_USAGE_REVIEW_TEMPLATE.md`](templates/SOURCE_USAGE_REVIEW_TEMPLATE.md) 로 이용 확인을 남깁니다.

**④ 화면**: 「웹크롤러」 탭 — 검색 API 13종(4개 묶음 파이, 범례·표에 14~18 이름과 건수), 출처 유형 × 이용 확인 상태 표, 게시판 거르기(출처 유형·이용 확인 상태), 원문 쪽지의 이용 상태·원출처 점수·번역 구분.

**⑤ 새 테이블·패키지**: 서버를 켜면 `crawl_page_meta`·`crawl_domains` 가 자동으로 생깁니다. 국회 회의록 PDF 를 읽으려면 `pip install -r requirements-dev.txt`(새 패키지 `pypdf`).

### 8.4 공공 데이터(Open API) — '참고' 화면과 「공공 데이터」 탭

설계·이유: [PUBLIC_DATA.md](PUBLIC_DATA.md). 명령을 따로 치지 않아도 됩니다 — 서버를 켜면 표(`openapi_calls`·`openapi_items`·`openapi_queries`)가 생기고,
연동 점검·프록시·MCP·'참고'·웹크롤러가 Open API 를 부를 때마다 호출 1번이 기록되며 응답 항목은 **중복 검사 후 새 항목만** 저장됩니다.

```powershell
cd backend
python -m app.public_data.warmup --pages 5     # (선택) 배포 직후 '참고' 목록을 미리 받아 첫 사용자 대기 없애기
python -m pytest tests/test_public_data.py -q   # MySQL 없이(가짜 기관 응답)
$env:AIDUL_TEST_MYSQL="1"; $env:MYSQL_PASSWORD="<비밀번호>"; $env:MYSQL_TEST_DATABASE="aidul_test"; python -m pytest tests/test_public_data_mysql.py -q   # 중복 검사·대시보드(MySQL)
```

- **화면**: 오늘의 문장 결과 아래·무슨 그림일까? 끝난 뒤 **'참고'** 칸(카드마다 출처: Open API 서비스 이름·기관·기준 날짜). 운영 계정에는 「공공 데이터」 탭 → 기준 날짜 → 하루·이번 달·올해 원그래프, 12개월 선그래프, 18종 표, 저장한 공공 데이터 게시판(항목을 누르면 오른쪽 원본 드로어).
- **설정**: `PUBLIC_DATA_STORE`·`PUBLIC_DATA_REFERENCES`·`PUBLIC_DATA_REFERENCE_TIMEOUT_S`·`PUBLIC_DATA_CALL_RETENTION_DAYS`·`PUBLIC_DATA_DAILY_LIMITS`·`RATE_LIMIT_PUBLIC_DATA`·`RATE_LIMIT_REFERENCES`(`.env.example` 주석).
- **매일 점검**: [`PUBLIC_DATA_DAILY_CHECK_TEMPLATE.md`](templates/PUBLIC_DATA_DAILY_CHECK_TEMPLATE.md).

## 9. 자주 겪는 문제

| 증상 | 원인 | 해결 |
|---|---|---|
| 기동 시 `JWT_SECRET … 필수` | `ENV=production` 인데 비밀값 없음 | `.env` 또는 Secret Manager 확인 |
| `/healthz` 의 store 가 `memory` | MySQL 접속 실패(개발 모드 자동 전환) | 로그의 "MySQL 초기화 실패" 확인, 계정·권한 |
| 400 Invalid host header | `ALLOWED_HOSTS` 에 접속 도메인 없음 | 도메인 추가(Cloud Run 은 `*.run.app`) |
| 429 | 속도 제한 | `RATE_LIMIT_*` 조정(운영은 신중히) |
| Open API 503 `OP_NOT_CONFIGURED` | 상세기능 경로 미설정 | 활용명세 확인 후 `OPENAPI_OPERATIONS` |
| 카드 이미지 한글 깨짐 | 서버에 CJK 글꼴 없음 | `fonts-noto-cjk` 설치 또는 `FONT_PATH` |
| Selenium `SessionNotCreated` | 크롬·드라이버 버전 불일치 | 같은 메이저 버전 드라이버 |
| 「연동 상태」 '자동 수집 스케줄러' – 꺼짐 | `ENV=test`·`USE_MYSQL=false`·`CRAWL_SCHEDULE=false` 중 하나(사유가 줄에 적혀 있음) | 사유대로 `.env` 수정 후 서버 재시작 |
| 밤새 켜 두었는데 '최근 자동 수집'이 없음 | PC 절전 · 서버를 시간대 전에 끔 | 전원 옵션 확인, 또는 `python -m crawler.auto_run --force` 로 바로 확인 |
| '최근 자동 수집' △ partial·failed | 일부 소스 접속 실패·URL 변경 | `crawl_source_state.last_error` 확인. 30분·1시간… 뒤 자동 재시도([런북](CRAWLER_AUTOMATION.md#10-장애-대응-런북)) |
| 낮에 서버를 켤 때마다 수집 | `CRAWL_ON_STARTUP=always` | 기본값 `if_empty` 로 |
| 자동 발견 `api_calls` 가 `{}`, '제안 0편' | 검토 대기 후보가 `CRAWL_DISCOVERY_REVIEW_BACKLOG`(500) 이상이라 찾기를 쉼(로그·`skipped` 에 이유) | 후보를 먼저 검토, 시험만 `--ignore-backlog` |
| Wikidata `server_busy`(maxlag) | 읽기 요청에 maxlag 를 붙였고 Wikidata 지연이 길 때 | 기본값 `CRAWL_DISCOVERY_WIKIDATA_MAXLAG=0` 유지. 일시 장애는 30분 뒤 자동 재확인 |
| Gutendex `timeout` 뒤 '건너뜀(circuit_open)' | 연속 2번 응답 없음 → 그 실행 동안 건너뜀 | 정상 동작(Wikidata·공유저작물로 확인). 계속되면 `CRAWL_DISCOVERY_GUTENDEX_TIMEOUT_S` |
| 14~18 '키가 비어 있어요' / `auth_failed` | `NL_CERT_KEY`·`ASSEMBLY_API_KEY` 없음 · 외교부 활용신청 미승인 | §8.3 ① 표대로 키·활용신청 |
| 「웹크롤러」 '승인 대기 도메인'이 늘어남 | 웹 검색이 새 도메인을 찾음 | §8.3 ③ 매일 승인·차단 |
| 그림 놀이 "아직 생각하고 있어!"(409 `SESSION_BUSY`) | 같은 그림 세션에 요청이 겹침(버튼 두 번 누름) | 잠시 뒤 다시. 계속되면 `OPENAI_TIMEOUT_S` 확인(잠금 시간 = 타임아웃×3+10초) |
| 휴대폰 사진이 "너무 커요" | 12MB 또는 한 변 8192px 초과 | 휴대폰 사진 크기를 '큰 사진'보다 한 단계 낮추기(별도 편집 불필요) |
| (운영) 팀원 모두 로그인 401 | 데모 계정 시크릿이 '없음'이거나, 운영에서 약한 비밀번호(0000)가 거부됨 | `./deploy/gcp/deploy.sh demo-accounts` → `verify-login`. Cloud Logging 에 "약한 비밀번호라 … 만들지 않았어요"가 있으면 `DEMO_ALLOW_WEAK_PASSWORD=true` 로 다시([DEMO_ACCOUNTS.md §6](DEMO_ACCOUNTS.md#6-문제-해결verify-login-결과별)) |
| 로그인 화면 "데모 계정 사용 기간이 끝났어요" | `DEMO_ACCOUNTS_EXPIRE_AT` 이 지남 | `DEMO_ACCOUNTS_EXPIRE_AT=YYYY-MM-DD ./deploy/gcp/deploy.sh demo-expiry`(로컬은 `.env` 수정 후 재시작) |
| 로컬에서 demo1~3 이 안 됨 | 예전 `.env` 에 `DEMO_ACCOUNTS` 가 없음 | `.env.example` 의 데모 계정 4줄을 `.env` 에 옮기고 재시작 → `make login-check PY=python` |
| 그림 대화에서 규칙 엔진 대답(`engine=offline-rules`)이 늘어남 | LLM 동시 호출이 가득 참(인스턴스당 `DRAWING_LLM_CONCURRENCY`) 또는 키·네트워크 문제 | 로그 "비전 LLM 동시 호출이 가득 참" 확인 → 동시 호출 수·인스턴스 수 조정 |
