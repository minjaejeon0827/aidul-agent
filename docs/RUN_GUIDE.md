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

### 3.1 음성(받아쓰기·음성 모드, 2026-12-23)

`OPENAI_API_KEY` 만 있으면 켜집니다. 내 PC 에서는 `http://127.0.0.1:8000` 또는 `http://localhost:8000` 으로 여세요(브라우저는 https 나 이 두 주소에서만 마이크를 줍니다).

```bash
cd backend
python -m evaluation.voice_eval
```

다섯 문장이 모두 나오면 두 모델이 되는 것입니다. 배포는 평소처럼 `build` → `deploy` 이고 새 환경 변수가 필요 없습니다(2026-12-26 그림 놀이 음성 개선도 같음 — `crawler` 는 다시 하지 않아도 됩니다). 표 하나(`voice_events`)는 서버가 켜질 때 만들어집니다.
설정·한도·문제 해결: [VOICE_AND_TONE.md](VOICE_AND_TONE.md)

## 4. Docker Compose

> **이것은 GCP 배포가 아닙니다.** 내 PC(WSL Ubuntu·리눅스·맥)에서 Cloud Run 과 **같은 이미지·운영 모드(`ENV=production`)** 로 MySQL·Redis·Celery 까지 한 번에 띄워 보는 '리허설'입니다. 여기서 데모 계정 4개가 로그인되면 §5 로 Cloud Run 에 올립니다.

```bash
cp backend/.env.example backend/.env      # 값 채우기(MYSQL_PASSWORD 등)
export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호>
docker compose up --build                 # http://localhost:8080
docker compose --profile mcp up           # MCP(streamable-http :8765) 포함 — AIDUL_MCP_ACCESS_TOKENS 필요
```

이미지에 양자화 분류기(torch CPU)를 넣으려면 `docker build --build-arg WITH_ML=true -t aidul-agent:ml .`

### 4.1 권장 — 점검·기동·로그인 확인을 한 번에(2026-12-15)

위 명령은 그대로 써도 되지만, 아래처럼 하면 **빌드(몇 분)를 기다리기 전에** 설정 문제를 줄 번호와 함께 알려 주고, 뜬 뒤 데모 계정마다 실제로 로그인해 봅니다.

```bash
cp backend/.env.example backend/.env                       # (처음 한 번)
export MYSQL_PASSWORD=<비밀번호> MYSQL_ROOT_PASSWORD=<루트 비밀번호>   # (새 터미널마다)
./deploy/local/compose.sh fix        # (처음 한 번) '값=   # 주석' 줄 정리 · JWT_SECRET·API_KEYS 무작위 생성 · 백업 .env.bak-…
./deploy/local/compose.sh up         # 점검 → 빌드·기동(백그라운드) → /healthz → 워커 ping → demo·demo1~3 로그인 ○/×
./deploy/local/compose.sh up --mcp   # MCP 까지(fix --mcp 로 접속 토큰도 생성)
./deploy/local/compose.sh status     # 컨테이너 상태 + /healthz
./deploy/local/compose.sh verify     # 데모 계정 로그인만 다시 확인
./deploy/local/compose.sh logs       # API·워커 로그 따라 보기(Ctrl+C 로 나가기)
./deploy/local/compose.sh down       # 끄기(DB 데이터는 남음)
./deploy/local/compose.sh help       # 전체 명령 목록
```

> **한 줄에 명령 하나씩**(2026-12-15 오후 수정). 예전 안내의 `status | logs | verify | down` 은 '이 중 하나'라는 뜻이었지만, 셸에서 `|` 는 **파이프**라서 그대로 붙여 넣으면 `logs`·`verify`·`down` 을 '다른 프로그램'으로 찾다가 `command not found` 가 납니다. 이때 우분투가 권하는 `sudo snap install logs` 는 이 프로젝트와 무관한 외부 프로그램이니 설치하지 마세요(설치했다면 `sudo snap remove logs`). 여러 개를 한 번에 하려면 띄어 씁니다: `./deploy/local/compose.sh status verify`(왼쪽부터 차례로, `logs` 는 맨 뒤에).

| 단계 | 하는 일 | 실패하면 |
|---|---|---|
| `check`(up 이 먼저 부름) | `backend/.env` + `docker compose config`(컨테이너가 실제로 받는 값)를 점검. 비밀값은 출력하지 않음 | `×` 줄의 `→` 안내대로, 대부분 `fix` 한 번 |
| `up` | `docker compose up --build -d --wait` → `/healthz` → Celery `ping` | 로그에서 원인(`Errno 2`·`1045`·`JWT_SECRET`)을 찾아 한 줄로 알려 줌 |
| `verify` | `deploy/gcp/verify_login.py` 로 계정마다 `/auth/token` → `/auth/me` | 401 = 비밀번호·약한 비밀번호 거부, 403 = 기한 지남 |

**점검 결과의 △(경고) 읽는 법** — △ 는 '켜지기는 하지만 알아 둘 것'입니다. 오류(×)가 0 이면 `up` 이 진행됩니다.

| 코드 | 뜻 | 그대로 둬도 되나 | 하는 일 |
|---|---|---|---|
| W04 | `.env` 가 윈도 드라이브(`/mnt/…`)라 권한 600 이 안 걸림 | 예(로컬) | 파일을 메신저·메일로 공유하지 않기. WSL 폴더(`~/…`)로 옮기면 사라짐 |
| D02 | 약한 비밀번호(0000) 데모 계정을 허용 중 | 예(시연용으로 요청한 값) | 시연 뒤 끄기, Cloud Run 은 사용 기한 |
| D04 | 0000 계정이 `OPS_USERNAMES` 에도 있어 운영 정보 탭(연동 상태·웹크롤러·공공 데이터)이 0000 으로 열림 | 로컬 리허설만이면 예, **Cloud Run 은 아니오** | `./deploy/local/compose.sh ops-account` → 강한 비밀번호 `ops` 계정을 만들고 운영 탭은 그 계정에만 |
| D05 | `OPS_USERNAMES` 의 아이디가 계정 목록에 없음 | 아니오 | `ops-account` 로 만들거나 목록 정리 |
| C03 | 8080 이 모든 네트워크에 열림(`AIDUL_BIND_ADDR=0.0.0.0`) | 시연 중에만 | 끝나면 `unset AIDUL_BIND_ADDR` 후 up |
| W05 | 빈 `TOPIC_CLASSIFIER_PATH=` | 예(오류 로그만) | 줄 앞에 `#` (`fix`) |

**운영 정보 탭 전용 계정(2026-12-15 오후)** — 「연동 상태」·「웹크롤러」·「공공 데이터」 탭은 운영 모드에서 `OPS_USERNAMES` 계정에만 보입니다. 데모 계정(0000)을 넣으면 주소를 아는 누구나 운영 정보를 봅니다. 아래 한 줄이 `backend/.env` 를 백업한 뒤 무작위 20자 비밀번호의 `ops` 계정을 `DEMO_ACCOUNTS` 에 넣고, `OPS_USERNAMES` 에서 0000 계정을 빼고 `ops` 를 넣습니다(비밀번호는 화면에 출력하지 않음 — `.env` 의 `DEMO_ACCOUNTS` 에서 확인). 아이디를 바꾸려면 `OPS_ID=이름`.

```bash
./deploy/local/compose.sh ops-account
./deploy/local/compose.sh up
```

- 포트는 기본으로 **이 PC 에서만**(127.0.0.1:8080) 열립니다. 비밀번호가 0000 이라 같은 와이파이의 누구나 로그인하지 않게 하려는 것입니다. 같은 망 팀원에게 잠깐 열려면 `export AIDUL_BIND_ADDR=0.0.0.0` 후 up — 팀원 공유는 Cloud Run(§5)을 권장합니다.
- `MYSQL_PASSWORD` 는 **처음 DB 를 만들 때 값**이 볼륨에 남습니다. 나중에 바꾸면 1045 가 나므로 처음 값으로 export 하거나 `./deploy/local/compose.sh reset-db`(데이터 삭제)를 합니다.
- 윈도에서는 WSL Ubuntu 터미널에서 실행합니다(PowerShell 은 bash 스크립트를 실행하지 못함). 저장소가 `/mnt/d/…` 에 있으면 빌드가 느릴 수 있어요(WSL 폴더 `~/…` 로 옮기면 빨라짐).

**2026-12-15 기동 실패(`RuntimeError: 운영 환경에서 MySQL 연결은 필수입니다`) 원인** — 코드가 아니라 설정이었습니다. 자세히: [사고 보고 2026-12-15](incidents/2026-12-15_compose_mysql_socket.md)

1. `.env.example` 의 `MYSQL_UNIX_SOCKET=              # Cloud SQL: …` 처럼 **값이 빈 줄 뒤 같은 줄에 주석**을 달면 Docker Compose·python-dotenv 모두 `# Cloud SQL: …` 글자를 값으로 읽습니다 → 앱이 그 글자를 소켓 파일 경로로 써서 `Can't connect to MySQL server on 'localhost' ([Errno 2] …)`.
2. 1번을 고쳐도 다음에 `1045 Access denied` — MySQL 컨테이너는 셸의 `MYSQL_PASSWORD`(0000)로 계정을 만들고, API 는 `backend/.env` 의 `MYSQL_PASSWORD=change-me` 를 썼습니다.
3. (보안) 운영 모드인데 `JWT_SECRET`·`API_KEYS` 가 저장소에 공개된 예시 값(change-me…) — 누구나 로그인 토큰을 위조할 수 있었습니다.

고친 것: `.env.example`(주석을 윗줄로 — 값은 원래 뜻대로 빈 값), `docker-compose.yml`(API·워커가 mysql 과 같은 셸 변수 사용, 소켓은 항상 빈 값, 포트 127.0.0.1), 앱(운영 모드에서 예시·짧은 `JWT_SECRET` 거부), `deploy/local/`(사전 점검·한 번에 실행).

## 5. GCP Cloud Run 배포

> **어느 창에서?(2026-12-15 저녁 추가)** 아래 명령은 모두 **Ubuntu(WSL) 터미널**에서 실행합니다. 윈도 시작 메뉴의 **'Google Cloud SDK Shell'은 윈도 명령 프롬프트(cmd)** 라서 `export`·`./deploy/…sh` 를 모릅니다(`'export'은(는) 내부 또는 외부 명령 … 아닙니다`, `'.'은(는) …`). 그 창은 `gcloud` 단독 명령만 됩니다.
>
> | 창 | 프롬프트 모양 | deploy.sh |
> |---|---|---|
> | Ubuntu(WSL) — 시작 메뉴 'Ubuntu' | `minjae@PC:/mnt/d/minjae/aidul-agent$` | ○ |
> | 리눅스·맥 터미널, Google Cloud Shell(브라우저) | `…$` | ○ |
> | Google Cloud SDK Shell · 명령 프롬프트(cmd) | `D:\minjae\aidul-agent>` | × |
> | PowerShell | `PS D:\minjae\aidul-agent>` | × |
> | Git Bash | `MINGW64 …$` | × (윈도용 gcloud 가 잡혀 시험하지 않음) |

### 5.1 처음 한 번 — Ubuntu 에 gcloud 설치·로그인

윈도에 깔린 gcloud(Google Cloud SDK Shell 의 것)는 Ubuntu 에서 쓰지 않습니다. WSL 에서 그것이 잡히면(`/mnt/c/Program Files (x86)/Google/Cloud SDK/…`) 매우 느리거나 멈추는 것으로 알려져 있어, Ubuntu 용을 따로 설치합니다(공식 apt 저장소, 서명 확인 — 윈도 쪽은 그대로 둬도 됨).

```bash
cd /mnt/d/minjae/aidul-agent
./deploy/gcp/deploy.sh install-gcloud
gcloud auth login
```

- `install-gcloud` 은 sudo 비밀번호(Ubuntu 계정 비밀번호)를 묻습니다. 이미 Ubuntu 용 gcloud 가 있으면 아무것도 하지 않습니다.
- `gcloud auth login` 이 브라우저를 열지 못하면 화면에 나온 긴 주소를 윈도 브라우저에 붙여 넣습니다. 그래도 안 되면 `gcloud auth login --no-browser` → 화면의 `gcloud auth login --remote-bootstrap="…"` 한 줄을 **윈도의 Google Cloud SDK Shell** 에 붙여 넣어 로그인 → 거기 나온 결과를 Ubuntu 창에 붙여 넣습니다(공식 방법, 브라우저와 gcloud 가 있는 다른 기기에서 마무리).
- 윈도에서 한 `gcloud auth login`·`gcloud config set project` 는 Ubuntu 에 이어지지 않습니다(설정 폴더가 다름).
- (2026-12-16) `install-gcloud` 이 `이미 설치돼 있어요: /home/<계정>/google-cloud-sdk/bin/gcloud` 라고 하면 예전에 받은 Ubuntu 용(압축 파일 설치)이 있다는 뜻이라 그대로 씁니다(윈도용이 아니면 됨).
- (2026-12-16) 로그인 중 `gio: https://accounts.google.com/… Operation not supported` 는 WSL 이 브라우저를 직접 열지 못했다는 안내일 뿐, 주소를 윈도 브라우저에 붙여 넣어 로그인하면 됩니다(`You are now logged in as …` 가 나오면 성공). 브라우저가 자동으로 열리게 하려면(선택) `sudo apt-get install -y wslu` 뒤 `export BROWSER=wslview`.

### 5.2 배포 순서 — 한 줄에 명령 하나씩

```bash
export PROJECT_ID=aidul-agent        # 내 프로젝트 ID(이름 아님) — gcloud projects list 의 PROJECT_ID 열
./deploy/gcp/deploy.sh doctor
./deploy/gcp/deploy.sh setup
./deploy/gcp/deploy.sh keys
./deploy/gcp/deploy.sh build
./deploy/gcp/deploy.sh deploy
OPS_USERNAMES=ops ./deploy/gcp/deploy.sh demo-accounts
./deploy/gcp/deploy.sh egress
./deploy/gcp/deploy.sh crawler
./deploy/gcp/deploy.sh status
```

> **(2026-12-18 오후) 명령어 `egress` 를 `crawler` 보다 먼저 실행.** 수집 Job 은 배포될 때 웹 서비스의 나가는 길을 따라가므로, 먼저 고정 IP 로 바꿔 두면 `crawler` 의 '지금 한 번'(작품 찾기)이 외교부·국회 Open API 까지 부릅니다. `egress` 는 이제 바꾸기 **전에** `/health` 로 지금 서비스를 확인하고, 이 패치 전 이미지(확인 주소 없음)면 아무것도 바꾸지 않고 'build → deploy 먼저'라고 멈춥니다. 수집 Job 이 실패하면 `./deploy/gcp/crawler_job.sh logs`(버킷의 run.log 끝부분·원인 안내).

> **(2026-12-17) Cloud Run 은 `backend/.env` 를 읽지 않습니다.** `.env` 는 업로드·이미지에서 빠지므로(`.gcloudignore`·`.dockerignore`) 운영 서버의 설정은 `deploy.sh` 가 넣는 환경 변수와 **Secret Manager** 뿐입니다. `.env` 에 넣은 외부 API 키는 `keys` 로 Secret Manager 에 옮긴 뒤 `deploy` 해야 운영에 연결됩니다. `.env` 의 `JOB_RUNNER`·`AIDUL_MCP_API_KEY` 같은 값도 운영에는 가지 않으며, 운영 값은 `deploy` 가 정합니다(아래 표).

| 명령 | 하는 일 | 걸리는 시간 |
|---|---|---|
| `doctor` | 8단계(1/8 실행 위치 … 8/8 크기·비용)로 실행 위치·gcloud 종류·`PROJECT_ID` 형식·로그인·프로젝트(이름을 ID 로 쓰면 맞는 ID 를 알려 줌)·결제·**API 켜짐 여부**·비밀값·**빌드 전용 계정**·Cloud SQL 직접 접속 차단·도메인·배포 프로필 점검. 아무것도 바꾸지 않음. **처음(setup 전)에는 `△ 아직 꺼진 API 8~9개` · `비밀값 … 건너뜀` · `결과: 오류(×) 없음 — 다음: … setup` 이 정상, setup 뒤 처음에는 `△ 빌드 전용 계정 aidul-build 준비 전` · `다음: … build` 가 정상** | 몇 초 |
| `setup` | API·Artifact Registry·실행 계정·**빌드 전용 계정**·Cloud SQL·Memorystore·VPC 커넥터·버킷·비밀값(처음 한 번, 다시 해도 기존 값 유지) | 10~20분 |
| `build` | Cloud Build 로 이미지(내 PC 에 Docker 필요 없음). **빌드 전용 계정 `aidul-build` 으로** 빌드(2026-12-16 오후) — 빌드에 필요한 API 중 꺼진 것만 켜고, 계정·버킷이 없으면 먼저 만들고 권한이 퍼지기를 2분 기다림(예전 스크립트로 setup 했어도 setup 다시 할 필요 없음) | 5~10분(처음 +2분) |
| `keys` | (12-17) `backend/.env` 의 외부 API 키 **7개만**(OpenAI·공공데이터포털·KOSIS·커리어넷·생활법령·국립중앙도서관·열린국회정보) Secret Manager 로 옮김. 값은 표준 입력으로만 넘기고 화면·명령줄에 나오지 않음. 키마다 `○ .env 에만 있음 → GCP 에 넣음 … 완료` / `○ 같음 — 그대로` / `△ .env 값을 쓸 수 없음(자리표시·띄어쓰기·한글)` / `— 둘 다 없음`. DB 비밀번호·JWT 같은 운영 비밀값은 옮기지 않음 | 몇 초 |
| `deploy` | Cloud Run 배포 → `/health`(12-18 오후 — `/healthz` 는 Cloud Run 예약 주소라 404) → `/docs` 404 → 데모 계정 로그인 확인. **(12-17)** `JOB_RUNNER=auto` + 같은 컨테이너 Celery 워커, MCP 서비스 키 연결·컨테이너 안 MCP 점검, `.env` 에만 있는 키가 있으면 '먼저 `keys`' 안내, 수집 Job 이 있으면 「연동 상태」에 연결. **(12-16 저녁)** 외부 키는 `있음/없음`만 보여 주고 값이 없는(Enter = `unset`) 키는 빈 값으로 연결, 프로필에 맞춘 워커 수(demo 1개·prod 2개), **실패하면 그 리비전 로그와 '원인 안내'를 바로 보여 줌**. 예전 시작 명령의 이미지면 `build 다시` 안내 후 멈춤 | 2~4분 |
| `logs` | (12-16 저녁) 최근 리비전 로그(오래된 것 → 최근, 키·토큰은 `***`) + 원인 안내. 다른 리비전은 `REVISION=<이름>` | 몇 초 |
| `demo-accounts` | 데모 계정 입력(화면에 안 보임): `demo:0000,demo1:0000,demo2:0000,demo3:0000` → ○ 4개 | 1~2분 |
| `egress` | (12-17 오후) **서울 고정 IP(Cloud NAT)** 로 나가게: 전용 서브넷 → 커넥터 `aidul-egress` → 고정 IP → 라우터 → NAT → 웹 서비스·수집 Job 을 옮김 → `/health` 로 MySQL·Redis 확인(12-18 오후: **바꾸기 전에도** 확인 — 이 패치 전 이미지면 아무것도 바꾸지 않고 'build → deploy 먼저')(실패하면 자동 되돌림). 공공데이터포털·KOSIS·생활법령·열린국회정보가 '응답 시간 초과'일 때. 다시 해도 같음 | 5~10분 |
| `egress-cleanup` | (12-17 오후) 웹 서비스·수집 Job 이 모두 고정 IP 커넥터로 옮긴 뒤에만 예전 커넥터 `aidul-connector` 삭제(매달 VM 2대 요금). 아직 쓰고 있으면 아무것도 지우지 않음 **(12-24)** 쓰는 곳을 **확인하지 못해도** 지우지 않음, 일시 오류는 3번까지 다시, 오류는 다음 할 일과 함께 표시. 실패해도 서비스는 그대로이고 다시 실행해도 안전 | 2~5분 |
| `crawler` | (12-17) 웹크롤러 수집 전용 **Cloud Run Job**(Selenium·크롬 포함 이미지) 빌드 → 배포 → Cloud Scheduler(매일 00:00~05:50, 10분마다) → 지금 한 번 수집 → 웹 서비스에 Job 이름 연결. 처음 한 번만, 다시 해도 됨(갱신) **(12-18)** 수집 코드가 바뀌면 이 명령을 다시 해야 Job 에 반영(작품 찾기 기준 '최근 7일 새 글 40편', 작품 찾기 파일은 버킷 `/app/reports/crawler`, 칸마다 '마지막 자동 확인' 기록, 작업 시간 제한 900초). 확인: `PROJECT_ID=aidul-agent ./deploy/gcp/crawler_job.sh status` 끝의 '마지막 자동 확인' | 10~15분 |

- `export PROJECT_ID=…` 는 Ubuntu 창을 새로 열 때마다 다시 합니다. 윈도 cmd 의 `set PROJECT_ID=aidul-agent CORS_ORIGINS=…` 처럼 한 줄에 둘을 쓰면 `PROJECT_ID` 하나에 뒤 글자가 모두 들어가니(`doctor` 가 알려 줌) 쓰지 마세요.
- `CORS_ORIGINS` 는 **지금은 정하지 않습니다**(비우면 Cloud Run 기본 주소 `https://…run.app`). 화면과 API 가 같은 주소라 CORS 와 무관하고, 직접 도메인은 §5.4 를 먼저 봅니다. 이미 export 했다면 `unset CORS_ORIGINS`.
- 안내문의 `<PROJECT_ID>` 같은 `< >` 는 '여기에 실제 값'이라는 표시입니다. 셸(cmd·bash 모두)에서 `< >` 는 파일 입출력 기호라 그대로 치면 `지정된 파일을 찾을 수 없습니다`·`No such file or directory` 가 납니다.

### 5.3 배포 프로필·비용 — 데모 기간에는 `demo`

| 프로필 | 크기 | 요금이 나가는 때 | 언제 |
|---|---|---|---|
| `demo`(처음 배포 기본) | 0~3대 · 1 vCPU · **3 GiB** · 워커 1개 + Celery 워커 | 요청을 처리하는 동안과 그 뒤 잠깐(요청이 없으면 0대) | 팀 시연·리허설 기간. 쉬었다 첫 접속은 서버가 켜지느라 수십 초 |
| `prod` | 1~10대 · 2 vCPU · **4 GiB · 워커 2개** + Celery 워커 | 24시간(항상 1대 켜짐) | 실제 사용자에게 열 때, 발표 당일 |

> **워커 수와 메모리(2026-12-16 저녁)** — API 워커(uvicorn 프로세스) 1개가 문구 색인·모델·라이브러리를 각자 메모리에 올려 **약 1.1 GiB** 를 씁니다(이 작업 환경 측정: 워커 1개 1,143 MiB · 2개 2,049 MiB). 예전 이미지는 워커 2개 고정이라 2 GiB 인스턴스의 한도에 닿았습니다. 이제 `demo` 는 워커 1개(2 GiB 의 약 56%), `prod` 는 워커 2개·4 GiB(약 50%)입니다. 두 프로필 모두 **시작 CPU 부스트**(`--cpu-boost`: 켜지는 동안과 그 뒤 10초만 CPU 를 더 줌, 그 시간만 과금)를 씁니다. 로컬 Compose 는 그대로 워커 2개입니다.
>
> **(2026-12-17) Celery 워커가 같은 컨테이너에** — 카드 이미지 작업을 맡는 Celery 워커(스레드 풀, 동시 2개)가 웹과 같은 컨테이너에서 켜집니다. 측정(1 vCPU, 앱 사용자): 대기 중 웹 1,143 + 워커 57 MiB, **첫 카드 작업 뒤 워커 553 MiB**(문구 엔진을 불러옴) → 합계 약 1.6 GiB, 최고 1.66 GiB. 그래서 `demo` 를 2 → **3 GiB** 로 올렸습니다(1 vCPU 는 4 GiB 까지 가능). 메모리 1 GiB 추가 요금은 요청 처리 중에만 붙고 GiB 초당 $0.000002 수준이라, 하루 2시간 사용이면 월 약 $0.5 이하입니다. `prod`(4 GiB)는 그대로입니다.
>
> **(2026-12-17 오후) 서울 고정 IP(`egress`)** — 고정 외부 IP 시간당 $0.005(약 월 $3.7) + Cloud NAT 게이트웨이 시간당 $0.0014 × 커넥터 VM 수(2대면 약 월 $2) + NAT 처리 GiB 당 $0.045(Open API·LLM 응답은 작음). 예전 커넥터를 `egress-cleanup` 으로 지우면 커넥터 요금은 전과 같아요. 자원 정리 목록에 서브넷 `aidul-egress-subnet`·커넥터 `aidul-egress`·IP `aidul-egress-ip`·라우터 `aidul-router`(NAT 포함)를 더하세요.

```bash
PROFILE=prod ./deploy/gcp/deploy.sh scale
PROFILE=demo ./deploy/gcp/deploy.sh scale
```

- `scale` 은 크기만 바꿉니다(이미지·설정·데모 계정 그대로). 다시 `deploy` 해도 지금 프로필을 이어받습니다. 예전에 프로필 없이 배포한 서비스는 `prod` 로 봅니다(몰래 줄이지 않음).
- 왜 `demo` 가 기본인가: CPU 항상 할당 요금은 vCPU 1초당 $0.000018·GiB 1초당 $0.000002(Cloud Run 가격표 기본 요금, 서울은 Tier 2 라 더 높음)입니다. `prod` 처럼 2 vCPU·4 GiB 1대를 30일 켜 두면 무료 한도(월 24만 vCPU 초·45만 GiB 초)를 빼도 약 $109(2 GiB 때 약 $98 + 메모리 약 $10)로, 신규 크레딧 $300 의 1/3 이상이 한 달에 나갑니다. `demo` 는 하루 2시간 쓰면 무료 한도 안팎입니다. Part 4 12.7 도 개인 데모는 최소 0대를 권합니다.
- Cloud SQL·Memorystore·VPC 커넥터는 프로필과 상관없이 **켜져 있는 동안 계속** 과금됩니다. 콘솔 → 결제 → 예산 및 알림에서 예산(예: 월 $50, 50·90·100% 알림)을 걸어 두세요. 프로젝트를 끝낼 때 지울 자원: Cloud Run 서비스 `aidul-agent`, Cloud SQL `aidul-mysql`, Memorystore `aidul-redis`, VPC 커넥터 `aidul-connector`, Artifact Registry `aidul`, 버킷 `프로젝트ID-aidul-reports`·`프로젝트ID-aidul-build`(빌드 소스·로그, 2026-12-16 오후), 서비스 계정 `aidul-run`·`aidul-build`.

### 5.4 직접 도메인(예: `test-aidul-agent.co.kr`)을 쓰려면

서울 리전(`asia-northeast3`)은 Cloud Run **도메인 매핑을 지원하지 않습니다**(지원 리전: asia-east1·asia-northeast1 등 10곳). 서울에서 직접 도메인으로 열려면 아래 중 하나가 따로 필요합니다. 그 전까지는 `…run.app` 주소를 팀원에게 알립니다.

| 방법 | 특징 |
|---|---|
| 외부 Application Load Balancer + 서버리스 NEG | Google 공식 방법, 관리형 인증서. 부하 분산기 요금이 매달 추가 |
| Firebase Hosting 연결 | 무료 인증서·CDN. Cloud Run 연결 지원 리전을 먼저 확인 |

도메인을 연결한 뒤 `CORS_ORIGINS=https://test-aidul-agent.co.kr` 로 다시 `deploy` 하면 `ALLOWED_HOSTS` 에 그 도메인이 자동으로 들어갑니다(빠지면 `400 Invalid host header`). 도메인을 사지 않았다면 `doctor` 가 'DNS 없음' 으로 알려 줍니다.

### 5.5 그동안 고친 것(2026-12-15)

**2026-12-15 개선** — 처음 배포에서 실제로 막히던 곳을 고쳤습니다.

```bash
./deploy/gcp/deploy.sh doctor
./deploy/gcp/deploy.sh status
```

| 예전 | 고친 뒤 |
|---|---|
| `build` 와 `deploy` 를 따로 실행하면 태그(현재 시각)가 달라 `deploy` 가 '이미지 없음'으로 실패 | `build` 가 올린 이미지를 `deploy/gcp/.last_image` 에 기록 → `deploy` 가 그 이미지를 확인한 뒤 배포(다른 PC 는 `TAG=<태그>`, 기록이 없으면 지금 서비스 이미지로 설정만 다시 배포) |
| 처음 배포 때 `CORS_ORIGINS`(서비스 주소)를 몰라 멈춤 | 지정하지 않으면 Cloud Run 기본 주소 `https://<서비스>-<프로젝트번호>.<리전>.run.app`, 다시 배포하면 지금 값 유지(화면은 같은 출처라 CORS 와 무관) |
| `setup` 을 다시 하면 DB 비밀번호·JWT·API 키가 바뀌어 접속·로그인이 끊기고, Enter 만 누르면 OpenAI 키가 `unset` 으로 덮임 | 이미 있으면 그대로(Enter = 유지) |
| Cloud Build 업로드에 `dump.rdb`(Redis 스냅샷)·데모 영상까지 올라감 | `.gcloudignore` — 비밀값·백업·Redis 덤프·실제 아이 그림·영상 제외(두 Dockerfile 이 쓰는 경로는 그대로, 테스트로 확인) |
| 스크립트 이름만 치면 `all`(자원 만들기·빌드·배포)이 바로 실행 | 사용법만 보여 줌(`all` 은 직접 적어야 함) |
| (저녁) 윈도 Google Cloud SDK Shell 에서 bash 명령 실행 → `'export'은(는) …`·`'.'은(는) …` | 문서 첫머리에 '어느 창에서' 표, 스크립트 사용법에도 표시 |
| (저녁) WSL 에서 윈도용 gcloud(`/mnt/c/…`)가 잡히면 매우 느리거나 멈춤 | `install-gcloud`(공식 apt 저장소·서명 확인), 다른 명령은 윈도용이 잡히면 gcloud 를 부르기 전에 멈추고 설치 안내 |
| (저녁) `PROJECT_ID` 에 띄어쓰기(cmd `set A=1 B=2`)·`<자리표시>`·대문자(이름)가 들어가도 gcloud 오류로 늦게 알게 됨 | 형식을 먼저 확인해 이유와 고칠 한 줄을 보여 줌, `doctor` 는 이름을 ID 로 쓰면 맞는 ID 를 찾아 줌 |
| (저녁) 항상 1대·2 vCPU(24시간 과금) | 배포 프로필 `demo`(처음 기본, 0~3대)·`prod`, `scale` 로 크기만 바꾸기 |
| (저녁) 다시 배포하면 `ALLOWED_HOSTS` 가 `*.run.app` 으로 돌아감 | 지금 값 유지 + `CORS_ORIGINS` 의 직접 도메인 자동 포함 |
| (저녁) 0대에서 켜지는 동안 로그인 확인이 15초 만에 '접속 실패' | 첫 `/health`(12-18 오후, 예전 `/healthz`) 를 최대 120초 기다림(`verify_login.py --health-timeout`) |
| (저녁) Cloud Build 기본값이 예시 주소라 CI 배포마다 `CORS_ORIGINS` 를 덮음 | 기본은 비움(지금 값 유지) |
| (12-16) `doctor` 가 `○ 결제 계정 연결` 뒤 멈춤 — 새 프로젝트는 Secret Manager·Cloud Run API 가 꺼져 있고, gcloud 가 'API 를 켤까요? (y/N)' 를 숨겨진 화면(stderr)에 쓰고 키보드를 기다림 | gcloud 질문 끄기(`CLOUDSDK_CORE_DISABLE_PROMPTS=1`), 읽기 조회는 `gq`(입력 닫음·60초 제한), `doctor` 에 '5/8 API' 단계 — 꺼진 API 는 부르지 않고 '다음: setup' 안내 |
| (12-16) `setup` 이 켜는 API 에 Compute Engine·IAM·Resource Manager 가 빠져 있어 서비스 계정·Redis·VPC 커넥터 단계에서 다시 멈출 수 있었음 | 필수 API 를 `REQUIRED_APIS` 한 곳에서 관리, `setup` 이 꺼진 것만 켜고 30초 기다린 뒤 `default` 네트워크 확인(없으면 자동 모드로 만듦) |
| (12-16 오후) `build` 가 `403 … 123456789012-compute@developer.gserviceaccount.com does not have storage.objects.get access` — 새 프로젝트의 Cloud Build 는 계정을 지정하지 않으면 Compute Engine 기본 계정으로 빌드하는데 그 계정이 소스 버킷(`프로젝트ID_cloudbuild`)을 못 읽음 | **빌드 전용 계정 `aidul-build`**: 소스·로그 버킷 `프로젝트ID-aidul-build`(서울 리전) 하나에만 Storage Admin, 이미지 저장소 `aidul` 에만 쓰기, 로그 쓰기만. 기본 계정에는 권한을 더 주지 않음. 처음이면 `build` 가 만들고 2분 기다림, 새 권한 직후 실패면 한 번만 다시 |
| (12-16 오후) `crawler_job.sh build` 도 같은 방식이라 같은 403 이 예정 | 같은 빌드 계정·버킷으로(계정이 없으면 `deploy.sh build-account` 안내). 수집 기능은 그대로 |
| (12-16 저녁) `deploy`: `The user-provided container failed to start and listen on the port defined provided by the PORT=8080 environment variable within the allocated timeout` — ① `setup` 에서 Enter 로 넘긴 외부 키 시크릿의 자리표시 `unset` 을 그대로 연결 → 앱이 진짜 OpenAI 키로 알고 시작 중 문구 임베딩 → 401 → uvicorn 이 서버 전체를 멈춤 ② 이미지가 워커 2개 고정(1개 ≈ 1.1 GiB) → 2 GiB·1 vCPU 에서 메모리 한도·워커 재시작 | 값이 있는 키만 시크릿 연결, 없으면 빈 값(오프라인 엔진·Open API '키 없음'). 워커 수를 프로필로(demo 1·prod 2, prod 4 GiB), 시작 CPU 부스트, 워커 상태 확인 30초. 실패하면 그 리비전 로그 + 원인 안내 자동 출력, `logs` 명령. **이미지 시작 명령이 바뀌어 `build` 를 한 번 다시**(안 하면 deploy 가 안내하고 멈춤) |
| (12-16 저녁) 다음 함정 — 버킷 마운트 `/app/reports` 가 root 소유라 카드 이미지 저장이 `Permission denied` | 마운트 옵션 `uid=10001;gid=10001`(앱 실행 사용자) |
| (12-16 저녁) 빌드 로그의 `legacy builder is deprecated`·`npm notice New major version`·`debconf: unable to initialize frontend`·`Running pip as the 'root' user`·`[notice] A new release of pip` | 모두 빌드를 멈추지 않는 안내(경고)라 결과와 무관. npm·apt·pip 안내 3종은 Dockerfile 에서 끔(빌드 단계에서만), Docker 의 buildx 안내는 Cloud Build 기본 빌더가 내는 것이라 그대로 둠 |
| (12-18) 「웹크롤러 수집 조회」 12-18 00:10 뒤로 수집 없음 · 검색 API 13종 0(이번 달·올해도 0) · 「연동 상태」는 모두 정상 · '최근 자동 작품 찾기 아직 없음' | 오류가 아니라 스케줄러가 밤새 '쉼': 작품 찾기 기준이 '검토 대기 **문장** 500건'이라 구텐베르크 3권(12,658문장)으로 영원히 넘음 + '쉼'은 아무 데도 기록되지 않음. (다음 함정) Job 은 실행마다 새 컨테이너라 작품 찾기가 만든 대기열 사본·외교부 연설문 본문이 다음 칸 전에 사라짐 | 기준을 '최근 7일 새 글 40편'으로(7일 지나면 저절로 풀림), 작품 찾기 파일은 버킷(`/app/reports/crawler`)·대기열 사본은 수집 직전 DB 에서 다시, 칸마다 '언제·무엇을·왜'를 남겨 「연동 상태」 '마지막 자동 확인' 줄·`crawler_job.sh status` 에. 반영: `build` → `deploy` → `crawler` |
| (12-18 오후) `egress` 가 `/healthz 확인 실패: HTTPError` → 되돌림 → 공공 Open API 4개 키 줄 계속 시간 초과, `deploy` 를 다시 해도 공유 풀 | 확인 주소 `/health`(Cloud Run 은 `/healthz` 같은 z 로 끝나는 일부 경로를 예약 → 404), egress 는 바꾸기 전에도 확인·바꾼 뒤 4번까지 다시, `doctor` 는 '고정 IP 준비됐지만 서비스는 공유 풀'이면 △ |
| (12-18 오후) 수집 Job 작품 찾기 `종료 코드 1` — 수집 이미지에 FastAPI·SlowAPI 없음(`ModuleNotFoundError`), 화면엔 'run.log 를 확인하세요'만 | `requirements-crawler.txt` 에 추가 + `app/public_data` 4개 파일 COPY + 빌드 마지막 `python -m crawler.image_check`(빠지면 빌드 실패) · 실패 이유를 「연동 상태」·`crawler_job.sh status`·`logs` 에 |
| (12-17 오후) 「연동 상태」 MCP '서비스 키가 API_KEYS 에 없는 값' + stdio `[BACKEND_UNAVAILABLE]` — `.env` 의 두 값은 같음 | 예전 `setup` 이 `openssl rand -hex 24 \| …` 로 만든 `API_KEYS` 시크릿 끝에 줄바꿈 → FastAPI 는 지우고 비교, MCP 는 그대로 헤더에 넣어 'Illegal header value' | `deploy` 가 끝 줄바꿈을 지운 새 버전(키 값은 그대로) → MCP ○. setup 은 `printf '%s'` 로 만듦 |
| (12-17 오후) 「연동 상태」 공공데이터포털(9 중 8)·KOSIS·생활법령·열린국회정보 '응답 시간 초과 10초' — 내 PC 는 정상, 같은 운영 서버에서 커리어넷·국립중앙도서관은 정상 | Cloud Run 의 기본 나가는 IP(Google 공유 동적 IP 풀)를 이 기관 서버들이 버림 | `egress`(서울 고정 IP · Cloud NAT). 그래도 한 기관만 막히면 그 IP 로 등록 요청([요청서](templates/OPENAPI_IP_ALLOWLIST_REQUEST.md)) |
| (12-17) 「연동 상태」 Celery '사용 안 함(JOB_RUNNER=background)' — `.env` 에 `JOB_RUNNER=auto` 를 넣어도 그대로 | `deploy.sh` 가 `JOB_RUNNER=background` 를 고정으로 넣었고 Cloud Run 에는 워커 서버가 없었음 | 시작 프로그램 `scripts/serve.py` 가 웹이 뜬 뒤 같은 컨테이너에 Celery 워커(스레드 풀)를 켜고 지켜봄(죽으면 다시 켜기, 10분에 5번 넘으면 포기 — 웹은 그대로, 작업은 FastAPI 안에서 처리). `JOB_RUNNER=auto`·브로커 `redis://<Memorystore>:6379/1`. **이미지 시작 명령이 바뀌어 `build` 다시**(start-contract=3) |
| (12-17) 「연동 상태」 MCP '문제 있음(AIDUL_MCP_API_KEY 비어 있음)', stdio '개발 환경에서만' | 운영에 MCP 서비스 키·`MCP_CHECK` 를 넣지 않았음 | `API_KEYS` 시크릿(키 1개)을 MCP 서비스 키로도 연결, `MCP_CHECK=true`, MCP 가 부를 주소 `http://127.0.0.1:8080`(같은 컨테이너, `ALLOWED_HOSTS` 에 127.0.0.1 추가 — 밖에서는 이 Host 로 들어올 수 없음). HTTP 모드(8765)는 운영에서 켜지 않음(정상 '사용 안 함') |
| (12-17) 「연동 상태」 웹크롤러 '사용 안 함(이 서버에는 수집기가 없어요)' | 운영 웹 이미지에 수집기가 없는 것은 의도인데, 수집 Job 을 만드는 명령이 따로라 아무도 실행하지 않았고 화면도 Job 을 몰랐음 | `deploy.sh crawler` 한 줄(빌드 → Job → 스케줄 → 한 번 실행 → 연결), 「연동 상태」는 Job 의 실행 기록·DB 결과를 보여 줌(없으면 △ + 명령 안내). Job 버킷 마운트 uid 10001, Job 에도 외부 키 연결 |
| (12-17) 「연동 상태」 생활법령·국립중앙도서관·열린국회정보 '키 비어 있음' — `.env` 에 넣었는데도 | Cloud Run 은 `.env` 를 읽지 않음 + `deploy.sh` 가 다루는 외부 키가 4개뿐이었음 | 7개로 늘림(`aidul-easylaw-key`·`aidul-nl-cert-key`·`aidul-assembly-key` 추가), `keys` 명령으로 `.env` → Secret Manager. 화면의 '고치는 방법'도 운영에서는 `keys → deploy` 로 안내, 시각은 한국 시각 |
| (12-16 오후) `setup` 화면의 Cloud SQL `PRIMARY_ADDRESS`(공개 IP)와 '공개 IP 없이'라는 예전 안내가 달랐음 | 안내를 바로잡음 — Cloud SQL 은 기본으로 공개 IP 를 받지만 **허용 네트워크 0개**라 IP 로 직접 접속할 수 없고 앱은 Cloud SQL 커넥터로만 접속. `doctor` 6/8 이 허용 네트워크가 열리면 △ 로 알림 |

**팀원 데모 계정(2026-12-15)** — 위 `deploy` 만으로는 계정이 '없음'으로 배포됩니다. 이어서 아래를 한 번 실행하면 Secret Manager 에 계정을 넣고(화면에 보이지 않게 입력), 그 버전으로 고정한 새 리비전을 띄운 뒤 계정마다 로그인해 봅니다.

```bash
OPS_USERNAMES=ops ./deploy/gcp/deploy.sh demo-accounts   # 입력 예: demo:0000,demo1:0000,demo2:0000,demo3:0000 → 사용 기한(기본 30일 뒤)
./deploy/gcp/deploy.sh verify-login    # 언제든 다시 확인(○/×, 비밀번호 출력 없음)
DEMO_ACCOUNTS_EXPIRE_AT=2027-03-31 ./deploy/gcp/deploy.sh demo-expiry   # 기간 연장
```

팀원 안내는 [팀원 데모 계정 안내](templates/TEAM_ACCOUNT_HANDOVER_TEMPLATE.md)(비밀번호는 따로 전달), 배포 뒤 기록은 [배포 뒤 로그인 확인 기록](templates/DEPLOY_LOGIN_CHECK_TEMPLATE.md)을 씁니다. 이유·문제 해결: [DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md).

CI/CD 는 `deploy/gcp/cloudbuild.yaml`(테스트 → Bandit·pip-audit → 빌드 → 배포)을 Cloud Build 트리거에 연결합니다. 롤백: `gcloud run services update-traffic aidul-agent --region asia-northeast3 --to-revisions <이전 리비전>=100`.

웹크롤러 자동 수집(운영): 웹 이미지에는 수집기·크롬이 없으므로(의도: 웹 서버를 가볍게, 크롬 보안 업데이트를 수집 이미지에만) Cloud Scheduler(매일 00:00~05:50, 10분마다)가 수집 전용 Cloud Run Job 을 깨웁니다. **(2026-12-17) `./deploy/gcp/deploy.sh crawler` 한 줄**이 빌드 → 배포 → 스케줄 → 지금 한 번 → 웹 서비스 연결까지 합니다. Job 은 같은 Cloud SQL·버킷에 저장하므로 브라우저의 「웹크롤러」 탭(수집 통계·게시판)과 「연동 상태」 웹크롤러 줄(마지막 수집·Selenium·BeautifulSoup4·원문 대조·MySQL 건수)에서 결과를 봅니다. 따로 돌리려면 `PROJECT_ID=… ./deploy/gcp/crawler_job.sh run`(지금 한 번)·`status`·`pause`·`resume`([웹크롤러 자동 수집 §9](CRAWLER_AUTOMATION.md#9-운영gcp--cloud-scheduler--cloud-run-job)).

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

### 8.5 수집 문장 활용 — 후보 문장 선별·사람 검토(2026-12-20)

자동 수집이 밤의 빈 칸에 알아서 돕니다(명령 불필요). 직접 해 보거나 검토할 때만 아래를 한 줄씩 실행하세요.

```bash
cd backend
python -m crawler.curate --mysql --offline --limit 50
python -m crawler.curate list --stage promoted
python -m crawler.curate export --stage promoted --out reports/curation_review.csv
python -m crawler.curate approve Q10001 --by 검토자이름
python -m crawler.curate reject Q10002 --by 검토자이름 --reason "맥락 없으면 오해"
```

- `--offline` 은 LLM 없이 규칙 판정(개발 PC). 운영(`ENV=production`)은 LLM 판정 없이는 추천 후보에 올리지 않습니다.
- **(12-24) 승인한 문장만 추천에 나갑니다**(`QUOTE_POOL=reviewed` 기본). 승인하면 5분 안에 '오늘의 문장'에 들어갑니다(서버를 다시 켤 필요 없음). 예전처럼 AI 1차 선별까지 쓰려면 `QUOTE_POOL=screened ./deploy/gcp/deploy.sh deploy`(다음 배포에도 유지).
- 운영 DB 는 Cloud SQL 콘솔에서 검토 시트 §2 의 SQL 로 승인합니다.
- 되돌리기: `.env` 에 `QUOTE_POOL=off`(추천은 quotes.json 만) · `CURATION_ENABLED=false`(선별 끔) · `CRAWL_DISCOVERY_POLICY=nightly`(예전 하룻밤 1번).
- 「웹크롤러」·「공공 데이터」 게시판의 '데이터 활용' 칸에서 어디에 쓰였는지 확인합니다(docs/CRAWLER_AUTOMATION.md §18.7).

## 9. 자주 겪는 문제

| 증상 | 원인 | 해결 |
|---|---|---|
| 기동 시 `JWT_SECRET … 필수` | `ENV=production` 인데 비밀값 없음 | `.env` 또는 Secret Manager 확인 |
| `/healthz` 의 store 가 `memory` | MySQL 접속 실패(개발 모드 자동 전환) | 로그의 "MySQL 초기화 실패" 확인, 계정·권한 |
| 400 Invalid host header | `ALLOWED_HOSTS` 에 접속 도메인 없음 | 도메인 추가(Cloud Run 은 `*.run.app`) |
| 429 | 속도 제한 | `RATE_LIMIT_*` 조정(운영은 신중히) |
| 받아쓰기·음성 모드가 안 됨(2026-12-23) | 마이크 거절·https 아님·키 없음·모델 권한 | 화면에 나온 이유 → [VOICE_AND_TONE §9](VOICE_AND_TONE.md#9-문제가-생기면) |
| 「연동 상태」 웹크롤러 '확인 필요' + 최근 자동 원문 대조에 불일치(2026-12-24) | 문구가 출처 쪽에 없거나(불일치) 쪽을 못 봄(확인 못 함). 배포·네트워크 문제가 아님 | 화면의 '확인할 문구' 번호를 [원문 대조 시트](templates/SOURCE_CHECK_SHEET.md)에 적고 쪽을 고침. 대조는 밤에 하루 한 번이라 다음 날 아침에 바뀜 |
| `egress-cleanup` 이 멈춤(2026-12-24) | 권한 없음 · 구글 서비스 계정 권한 · 아직 쓰는 곳 · 일시 오류 | 화면의 '다음:' 줄대로. 서비스·수집은 영향 없음(커넥터 요금만 계속) |
| 추천이 3초를 넘음(2026-12-24) | AI 응답 시간 | [E2E 3차 조치](E2E_ROUND3_FIXES.md#6-n-07-추천-속도p95-49초--목표-3초) §6 의 SQL 로 먼저 재기. 로그에 '빠른 처리를 쓸 수 없는 계정'이 있으면 일반 처리로 돌고 있는 것 |
| Open API 503 `OP_NOT_CONFIGURED` | 상세기능 경로 미설정 | 활용명세 확인 후 `OPENAPI_OPERATIONS` |
| 카드 이미지 한글 깨짐 | 서버에 CJK 글꼴 없음 | `fonts-noto-cjk` 설치 또는 `FONT_PATH` |
| Selenium `SessionNotCreated` | 크롬·드라이버 버전 불일치 | 같은 메이저 버전 드라이버 |
| 「연동 상태」 '자동 수집 스케줄러' – 꺼짐 | `ENV=test`·`USE_MYSQL=false`·`CRAWL_SCHEDULE=false` 중 하나(사유가 줄에 적혀 있음) | 사유대로 `.env` 수정 후 서버 재시작 |
| 밤새 켜 두었는데 '최근 자동 수집'이 없음 | PC 절전 · 서버를 시간대 전에 끔 | 전원 옵션 확인, 또는 `python -m crawler.auto_run --force` 로 바로 확인 |
| '최근 자동 수집' △ partial·failed | 일부 소스 접속 실패·URL 변경 | `crawl_source_state.last_error` 확인. 30분·1시간… 뒤 자동 재시도([런북](CRAWLER_AUTOMATION.md#10-장애-대응-런북)) |
| 낮에 서버를 켤 때마다 수집 | `CRAWL_ON_STARTUP=always` | 기본값 `if_empty` 로 |
| 자동 발견 `api_calls` 가 `{}`, '제안 0편' | (수동 `python -m crawler.discover`) 검토 대기 **문장**이 `CRAWL_DISCOVERY_REVIEW_BACKLOG`(500) 이상이라 쉼(로그·`skipped` 에 이유). 자동 수집(2026-12-18~)은 '최근 7일 새 글 40편' 기준이라 이 문제로 멈추지 않음 | 수동 시험은 `--ignore-backlog` |
| Wikidata `server_busy`(maxlag) | 읽기 요청에 maxlag 를 붙였고 Wikidata 지연이 길 때 | 기본값 `CRAWL_DISCOVERY_WIKIDATA_MAXLAG=0` 유지. 일시 장애는 30분 뒤 자동 재확인 |
| Gutendex `timeout` 뒤 '건너뜀(circuit_open)' | 연속 2번 응답 없음 → 그 실행 동안 건너뜀 | 정상 동작(Wikidata·공유저작물로 확인). 계속되면 `CRAWL_DISCOVERY_GUTENDEX_TIMEOUT_S` |
| 14~18 '키가 비어 있어요' / `auth_failed` | `NL_CERT_KEY`·`ASSEMBLY_API_KEY` 없음 · 외교부 활용신청 미승인 | §8.3 ① 표대로 키·활용신청 |
| 「웹크롤러」 '승인 대기 도메인'이 늘어남 | 웹 검색이 새 도메인을 찾음 | §8.3 ③ 매일 승인·차단 |
| 그림 놀이 "아직 생각하고 있어!"(409 `SESSION_BUSY`) | 같은 그림 세션에 요청이 겹침(버튼 두 번 누름) | 잠시 뒤 다시. 계속되면 `OPENAI_TIMEOUT_S` 확인(잠금 시간 = 타임아웃×3+10초) |
| 휴대폰 사진이 "너무 커요" | 12MB 또는 한 변 8192px 초과 | 휴대폰 사진 크기를 '큰 사진'보다 한 단계 낮추기(별도 편집 불필요) |
| (운영) 팀원 모두 로그인 401 | 데모 계정 시크릿이 '없음'이거나, 운영에서 약한 비밀번호(0000)가 거부됨 | `./deploy/gcp/deploy.sh demo-accounts` → `verify-login`. Cloud Logging 에 "약한 비밀번호라 … 만들지 않았어요"가 있으면 `DEMO_ALLOW_WEAK_PASSWORD=true` 로 다시([DEMO_ACCOUNTS.md §6](DEMO_ACCOUNTS.md#6-문제-해결verify-login-결과별)) |
| 로그인 화면 "데모 계정 사용 기간이 끝났어요" | `DEMO_ACCOUNTS_EXPIRE_AT` 이 지남 | `DEMO_ACCOUNTS_EXPIRE_AT=YYYY-MM-DD ./deploy/gcp/deploy.sh demo-expiry`(로컬은 `.env` 수정 후 재시작) |
| 로컬에서 demo1~3 이 안 됨 | 예전 `.env` 에 `DEMO_ACCOUNTS` 가 없음 | `.env.example` 의 데모 계정 4줄을 `.env` 에 옮기고 재시작 → `make login-check PY=python` |
| (Compose) `Can't connect to MySQL server on 'localhost' ([Errno 2] No such file or directory)` → `운영 환경에서 MySQL 연결은 필수입니다` | `.env` 의 `MYSQL_UNIX_SOCKET=   # Cloud SQL…` 줄 — 주석 글자가 소켓 경로로 들어감(2026-12-15) | `./deploy/local/compose.sh fix` 후 `up`(새 `docker-compose.yml` 은 소켓을 항상 비움) |
| (Compose) `1045 Access denied for user` | API 와 MySQL 컨테이너의 비밀번호가 다름 / 처음 DB 를 만든 뒤 `MYSQL_PASSWORD` 를 바꿈 | 새 `docker-compose.yml` 은 둘 다 셸 변수를 씀. 처음 값으로 `export` 하거나 `compose.sh reset-db`(데이터 삭제) |
| (Compose·운영) `JWT_SECRET 이 예시 값(change-me…)이거나 32자보다 짧아요` | 운영 모드에서 저장소에 공개된 예시 키 거부(토큰 위조 방지, 2026-12-15) | `./deploy/local/compose.sh fix`(무작위 생성) — 로컬 개발(`ENV=development`)은 그대로 됨 |
| (Compose) `required variable MYSQL_PASSWORD is missing a value` | 새 터미널이라 `export` 가 없음 | `export MYSQL_PASSWORD=… MYSQL_ROOT_PASSWORD=…` |
| (Compose) `compose.sh up` 이 '8080 포트를 다른 프로그램이 쓰고 있어요' | 로컬 uvicorn·다른 컨테이너가 8080 사용 | 그 프로그램을 끄고 다시 |
| (Compose) 같은 와이파이의 팀원이 접속 못 함 | 포트가 기본으로 이 PC(127.0.0.1)에만 열림 | 팀원 공유는 Cloud Run(§5). 잠깐이면 `export AIDUL_BIND_ADDR=0.0.0.0` |
| (Compose) 켤 때 `주제 분류기 로드 실패` 오류 로그 | `TOPIC_CLASSIFIER_PATH=` 빈 값이 '현재 폴더'로 읽힘(추천은 규칙 기반으로 정상) | 줄 앞에 `#`(새 `.env.example`·`compose.sh fix` 가 처리) |
| `bash: ./deploy/…sh: /usr/bin/env: 'bash\r'` | 윈도에서 저장하며 줄바꿈이 CRLF 로 바뀜 | `sed -i 's/\r$//' deploy/gcp/*.sh deploy/local/*.sh` (`.gitattributes` 가 다시 생기지 않게 막음) |
| (GCP) `deploy` 가 `Artifact Registry 에 이미지가 없어요` | `build` 를 안 했거나 다른 PC 에서 함 | `./deploy/gcp/deploy.sh build` 후 `deploy`, 또는 `TAG=<build 가 알려 준 태그>` |
| (GCP) 무엇이 문제인지 모르겠음 | — | `./deploy/gcp/deploy.sh doctor`(설치·로그인·프로젝트·결제·비밀값 점검) |
| `compose.sh status \| logs \| verify \| down` 실행 뒤 `logs`·`verify`·`down`: command not found, 우분투가 `sudo snap install logs` 권함 | 예전 안내의 `\|` 를 그대로 실행 — 셸에서 `\|` 는 파이프라 `logs` 등을 다른 프로그램으로 찾음(2026-12-15 오후 문서 수정) | 한 줄에 하나씩(`./deploy/local/compose.sh status`), 여러 개는 띄어 쓰기(`… status verify`). 설치한 `logs` 앱은 무관한 외부 프로그램 → `sudo snap remove logs` |
| `snap` 의 `logs` 앱이 열리며 `Gtk-WARNING`·`viz_main_impl … GPU process` 오류 | 위에서 설치한 외부 GUI 앱이 WSL 에서 그래픽 장치를 못 찾음(프로젝트와 무관) | `sudo snap remove logs` |
| (GCP) `'export'은(는) 내부 또는 외부 명령, 실행할 수 있는 프로그램, 또는 배치 파일이 아닙니다.` · `'.'은(는) …` · `'deploy'은(는) …` | 윈도 **Google Cloud SDK Shell**(=명령 프롬프트 cmd)·PowerShell 에서 bash 명령을 실행(2026-12-15 저녁) | 시작 메뉴 → **Ubuntu** 를 열고 `cd /mnt/d/minjae/aidul-agent` → §5.1 부터. `call`·`/` 로 바꿔도 cmd 는 `.sh` 를 실행하지 못함 |
| (GCP) `export PROJECT_ID=<PROJECT_ID> …` 뒤 `지정된 파일을 찾을 수 없습니다`(bash: `No such file or directory`) | `< >` 는 셸의 파일 입출력 기호 — `<PROJECT_ID>` 는 '실제 값으로 바꾸라'는 표시 | `export PROJECT_ID=aidul-agent` 처럼 꺾쇠 없이 실제 ID. 혹시 생긴 이상한 파일(`CORS_ORIGINS…`)이 있으면 지우기 |
| (GCP) cmd 에서 `set PROJECT_ID=aidul-agent CORS_ORIGINS=…` 는 오류 없이 지나감 | cmd 의 `set` 은 한 줄에 변수 하나 — `PROJECT_ID` 에 뒤 글자가 모두 들어감. 또 cmd 변수는 Ubuntu 로 넘어가지 않음 | Ubuntu 에서 한 줄에 하나씩 `export`. 남은 값은 `deploy.sh` 가 '띄어쓰기가 있어요'로 멈춤 |
| (GCP) `× 윈도용 gcloud 가 잡혔어요(/mnt/c/…)` · Ubuntu 에서 gcloud 가 아주 느리거나 멈춤 | WSL 이 윈도 PATH 의 gcloud 를 찾음 | `./deploy/gcp/deploy.sh install-gcloud` → 새 Ubuntu 창에서 `command -v gcloud` 가 `/usr/bin/gcloud` |
| (GCP) `doctor`: `× 프로젝트 aidul-agent 에 접근할 수 없어요` + `'aidul-agent' 는 프로젝트 이름이에요` | 콘솔의 프로젝트 **이름**을 ID 로 씀(ID 는 `quiet-meadow-…` 처럼 자동 생성될 수 있음) | `doctor` 가 보여 준 `export PROJECT_ID=…` 한 줄을 그대로 실행 |
| (GCP) `doctor`: `△ 도메인 … 을(를) 찾을 수 없어요(DNS 없음)` | 사지 않았거나 연결하지 않은 도메인을 `CORS_ORIGINS` 에 넣음 | `unset CORS_ORIGINS`(run.app 주소 사용). 도메인은 §5.4 |
| (GCP) `doctor` 가 `○ 결제 계정 연결` 뒤 아무것도 안 나오고 멈춤(2026-12-16) | 새 프로젝트라 Secret Manager API 가 꺼져 있고, 예전 `deploy.sh` 가 gcloud 의 'API 를 켤까요? (y/N)' 질문을 숨긴 채 키보드를 기다림 | `Ctrl+C` → 이 패치의 `deploy.sh` 로 바꾸고 `doctor` 다시(1초 안에 끝남) → `setup`. 패치 전이라면 멈춘 채 `n` Enter 를 여러 번 눌러도 지나가지만 권하지 않음 |
| (GCP) `doctor` 의 `△ 아직 꺼진 API 9개` · `비밀값 … 건너뜀` | 처음(setup 전)에는 정상 | `./deploy/gcp/deploy.sh setup` 이 켜고 만듦. setup 뒤 `doctor` 는 `○ 필요한 API 11개 모두 켜짐` |
| (GCP) `setup` 중 `PERMISSION_DENIED: … API has not been used in project … or it is disabled` | API 를 막 켜서 아직 반영 전(수십 초~몇 분) | 1~2분 뒤 `./deploy/gcp/deploy.sh setup` 다시(이미 만든 것은 건너뜀) |
| (GCP) `build`: `ERROR: (gcloud.builds.submit) INVALID_ARGUMENT: could not resolve source: googleapi: Error 403: …-compute@developer.gserviceaccount.com does not have storage.objects.get access`(2026-12-16 오후) | 빌드가 Compute Engine 기본 계정으로 돌았고 그 계정이 소스 버킷을 못 읽음(2024년 이후 새 프로젝트의 기본 동작) | 이 패치의 `deploy.sh` 로 바꾸고 `./deploy/gcp/deploy.sh build` 다시 — 빌드 전용 계정을 만들고 2분 기다린 뒤 빌드. `gcloud builds submit` 을 직접 치지 않기 |
| (GCP) `build`: `× 빌드 계정 권한 오류 — 권한이 퍼지는 데 …` | 방금 준 권한이 아직 퍼지는 중(보통 2분, 길면 7분 이상) | 5분 뒤 `build` 다시. 계속되면 `doctor` 6/8 의 '빌드 전용 계정' 줄(빠진 것 이름이 나옴) → `./deploy/gcp/deploy.sh build-account` |
| (GCP) `deploy`: `The user-provided container failed to start and listen on the port defined provided by the PORT=8080 …`(2026-12-16 저녁) | 앱이 시작하다 멈춤 — 화면의 '원인 안내'가 진짜 이유. 흔한 것: `[openai_key]` 키 자리표시(`unset`)·틀린 키, `[memory]` 메모리 한도, `[worker_restart]` 1 vCPU 에 워커 여러 개, `[cloud_sql]`·`[redis]` 접속 | 새 `deploy.sh` 로 `build` 한 번 다시 → `deploy`. 원인 안내가 다르면 그 줄대로. 다시 보기: `./deploy/gcp/deploy.sh logs` |
| (GCP) `deploy`: `× 마지막 build 이미지는 예전 시작 명령(워커 2개 고정)이라 …` | 새 `deploy.sh` 와 맞지 않는 예전 이미지 | `./deploy/gcp/deploy.sh build`(3~5분) → `deploy` |
| (GCP) `logs`: `[permission] 파일 쓰기 권한 문제` | 버킷 마운트가 root 소유(예전 `deploy.sh`) | 새 `deploy.sh` 로 `deploy` 다시(마운트 uid/gid 10001) |
| (GCP) `deploy` 화면 `외부 키: OPENAI_API_KEY 없음 …` | `setup` 에서 키를 Enter 로 넘김 — 정상(오프라인 규칙 엔진, 기능은 그대로) | 키를 쓰려면 화면·기록에 남지 않게 `read -rs K; printf '%s' "$K" \| gcloud secrets versions add aidul-openai-api-key --data-file=-; unset K`(키 붙여 넣고 Enter) → `deploy` |
| (GCP) `build` 로그의 `legacy builder is deprecated` · `npm notice New major version` · `debconf: unable to initialize frontend` · `Running pip as the 'root' user` | 빌드를 멈추지 않는 안내 — `STATUS: SUCCESS` 면 정상 | 그대로(새 Dockerfile 이 npm·apt·pip 안내는 끔) |
| (GCP) `crawler_job.sh build`: `빌드 전용 계정(…)이 없어요` | 빌드 계정을 아직 만들지 않음 | `./deploy/gcp/deploy.sh build-account` 한 번 뒤 다시 |
| (GCP) `setup` 화면에 Cloud SQL `PRIMARY_ADDRESS 34.…`(공개 IP)가 보임 | Cloud SQL 은 기본으로 공개 IP 를 받음 — 허용 네트워크가 없어 IP 로는 접속할 수 없음 | 정상. `doctor` 6/8 `○ Cloud SQL 직접 접속 막힘` 확인 |
| (GCP) 로그인 중 `gio: … Operation not supported` | WSL 이 브라우저를 직접 못 엶 — 오류 아님 | 주소를 윈도 브라우저에 붙여 넣기. 자동으로 열리게 하려면(선택) `sudo apt-get install -y wslu` → `export BROWSER=wslview` |
| (GCP) 팀원이 한동안 안 쓰다 접속하면 첫 화면이 수십 초 걸림 | `demo` 프로필은 요청이 없으면 0대 — 첫 요청에 서버가 켜짐 | 정상. 발표 전에는 `PROFILE=prod ./deploy/gcp/deploy.sh scale`, 끝나면 `PROFILE=demo …` |
| 점검 △ D04 `OPS_USERNAMES 에 있어 운영 정보 탭이 … 열려요` | 0000 계정에 운영 탭 권한 | `./deploy/local/compose.sh ops-account`(GCP: 목록에 `ops:<무작위>` + `OPS_USERNAMES=ops ./deploy/gcp/deploy.sh demo-accounts`) |
| (GCP) 「연동 상태」 MCP `서비스 키 … 끝에 줄바꿈·공백`(또는 예전 화면: `API_KEYS 에 없는 값` + stdio `[BACKEND_UNAVAILABLE]`)(2026-12-17 오후) | `API_KEYS` 시크릿 끝 줄바꿈 | `./deploy/gcp/deploy.sh deploy`(줄바꿈을 지운 새 버전 → 다시 배포). 화면에 'API_KEYS 시크릿 끝의 줄바꿈을 지운 새 버전을 넣었어요' |
| (GCP) 「연동 상태」 Open API `실패. 응답 시간 초과 10초` 가 여러 기관에서(내 PC 는 정상) | 운영 서버의 나가는 IP(공유 풀)를 기관이 막음 | `./deploy/gcp/deploy.sh egress` → 연동 점검하기. 끝에 나온 고정 IP 로도 한 기관만 막히면 [IP 등록 요청서](templates/OPENAPI_IP_ALLOWLIST_REQUEST.md). `status` 의 '나가는 IP' 줄로 지금 상태 확인 |
| (GCP) 「웹크롤러 수집 조회」 검색 API 가 모두 0 · 00:00~00:20 뒤로 새 글 없음(2026-12-18) | 예전 수집 이미지: 작품 찾기가 '검토 대기 문장 500건' 기준으로 밤새 쉼(오류 아님) | `./deploy/gcp/deploy.sh build` → `deploy` → `crawler`(마지막 '지금 한 번'이 바로 작품 찾기). 「연동 상태」 '마지막 자동 확인'에 쉬는 이유가 보임 |
| (GCP) 「연동 상태」 웹크롤러 '마지막 자동 확인' △ "N분 동안 확인 기록이 없어요" · "지난 시간대에 확인 기록이 없어요" | Cloud Scheduler 가 멈춤(PAUSED) 또는 Job 이 시작 전에 실패 | `PROJECT_ID=aidul-agent ./deploy/gcp/crawler_job.sh status` → 스케줄 state 와 실행 기록. PAUSED 면 `resume`, 실패면 콘솔 → Cloud Run → 작업 → 로그 |
| (GCP) '마지막 자동 확인' ○ "쉼 — 최근 7일 동안 새로 모은 글 N편" | 정상: 사람 검토 속도에 맞춰 쉼(안내된 시각 이후 저절로 다시 찾음) | 주 1회 검토표로 검토. 더 자주 찾으려면 `CRAWL_DISCOVERY_REVIEW_PAGES` 를 올림(수집 Job 환경 변수) |
| (GCP) `egress` 가 `/healthz 확인 실패: HTTPError` → '되돌렸어요'로 끝남(2026-12-18 오후) | 예전 `deploy.sh`: 확인 주소 `/healthz` 가 Cloud Run 예약 주소라 늘 404 → 늘 되돌림(DB·Redis 문제 아님) | 새 `deploy.sh` 로 `build` → `deploy` → `egress` 를 한 줄씩. 새 `egress` 는 `/health` 로 확인하고, 이 패치 전 이미지면 아무것도 바꾸지 않고 멈춤 |
| (GCP) 새 `egress` 가 `/health: status=ok · store=memory …` → '되돌렸어요' | 고정 IP 로 바꾼 뒤 MySQL·Redis 를 못 씀(네트워크 경로) | 서비스는 예전대로 동작. `./deploy/gcp/deploy.sh logs` 의 원인 안내 |
| (GCP) `deploy`·`status`·`verify-login` 의 `/healthz → 404`·`curl: (22) … 404`(로그인은 200) | Cloud Run 이 z 로 끝나는 일부 경로를 예약(앱에 닿지 않음) — 서비스 장애 아님 | 새 `deploy.sh` 는 `/health` 로 확인(같은 응답) |
| (GCP) 「연동 상태」 웹크롤러 '최근 자동 작품 찾기' × `수집기 종료 코드 1`(이유 `ModuleNotFoundError: … 'fastapi'` 또는 'run.log 를 확인하세요')(2026-12-18 오후) | 예전 수집 이미지에 FastAPI·SlowAPI 가 없음(작품 찾기가 공식 연설 Open API 클라이언트를 가져올 때 필요) | 새 `deploy.sh crawler` — 빌드 끝 `○ 수집 이미지 점검 통과` 확인. 다른 이유면 `./deploy/gcp/crawler_job.sh logs` |
| (GCP) 「연동 상태」 Celery `사용 안 함 — JOB_RUNNER=background`(2026-12-17) | 예전 `deploy.sh` 로 배포(운영은 `.env` 를 읽지 않음) | 새 `deploy.sh` 로 `build` → `deploy`. 배포 직후 '워커 응답 없음'은 워커가 켜지는 중(몇 초) — 1분 뒤 다시 점검, 계속되면 `./deploy/gcp/deploy.sh logs` 의 'Celery 워커' 줄 |
| (GCP) 「연동 상태」 MCP `AIDUL_MCP_API_KEY 비어 있음` | 같은 이유 | 새 `deploy.sh` 로 `deploy`(API_KEYS 시크릿을 MCP 키로도 연결). `API_KEYS` 에 키가 여러 개면 자동 연결하지 않음 → 콘솔 → Cloud Run → 변수 및 보안 비밀에서 `AIDUL_MCP_API_KEY` 를 그중 하나로 |
| (GCP) 「연동 상태」 웹크롤러 `사용 안 함` 또는 `△ 수집 작업(Cloud Run Job)이 아직 없어요` | 수집 전용 Job 을 만들지 않음(웹 이미지에는 수집기·크롬을 넣지 않음) | `./deploy/gcp/deploy.sh crawler`(한 번, 10~15분) → 「연동 상태」·「웹크롤러」 탭 새로고침 |
| (GCP) 「연동 상태」 생활법령·국립중앙도서관·열린국회정보 `키 비어 있음`(`.env` 에는 있음) | 운영은 `.env` 를 읽지 않음 | `./deploy/gcp/deploy.sh keys` → `./deploy/gcp/deploy.sh deploy`. `keys` 가 `△ .env 값을 쓸 수 없음` 이면 `.env` 의 그 줄(따옴표·띄어쓰기·예시 문구) 확인 |
| 그림 대화에서 규칙 엔진 대답(`engine=offline-rules`)이 늘어남 | LLM 동시 호출이 가득 참(인스턴스당 `DRAWING_LLM_CONCURRENCY`) 또는 키·네트워크 문제 | 로그 "비전 LLM 동시 호출이 가득 참" 확인 → 동시 호출 수·인스턴스 수 조정 |
