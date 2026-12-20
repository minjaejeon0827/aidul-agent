# 설계 설명서

## 1. 핵심 설계 결정

| # | 결정 | 이유(근거) | 대안과 버린 이유 |
|---|---|---|---|
| D1 | **LLM 은 문장을 쓰지 않고 후보 ID 중 하나를 고른다** | PROJECT 요구 "가짜 문구 생성 금지". 응답 문장은 DB 원문에서 가져오므로 구조적으로 환각이 불가능 | LLM 이 문장을 생성하고 사후 검증 → 검증이 놓치면 그대로 노출 |
| D2 | **검증을 LangGraph 노드로 둔다**(input_guard → filter_candidates → validate_output) | 웹·MCP·배치 어느 경로든 같은 그래프를 타므로 검사가 빠지지 않음. 노드별 로그·재시도 경로를 그래프로 표현 | FastAPI 미들웨어에서만 검사 → MCP·작업 큐 경로 누락 위험 |
| D3 | **하이브리드 검색**(FAISS 밀집 + Kiwi BM25 희소 + RRF + 태그 가중) | 짧은 한국어 문장은 의미 검색만으로 "시험·수행평가" 같은 핵심어를 놓침. RRF 는 점수 척도가 달라도 합칠 수 있음 | 밀집만 → 키워드 누락, BM25 만 → 동의어 누락 |
| D4 | **벡터 DB 로 FAISS(로컬 인덱스)** | 문구 100~150개 규모에 서버형 DB 불필요. ChromaDB 1.5.x 는 onnxruntime 을 필수로 끌어와 **ONNX 금지** 조건 위반 | Chroma(ONNX 의존), 외부 벡터 DB(운영 비용) |
| D5 | **오프라인 엔진을 1급 경로로**(규칙 선택기 + 해싱 임베딩) | 키 없음·외부 장애·비용 상한에서도 서비스가 멈추지 않음. 평가·테스트가 외부망 없이 재현됨 | LLM 필수 → 장애 시 전체 중단 |
| D6 | **MySQL 을 PyMySQL + DBUtils 풀로 직접 사용** | SQLAlchemy 금지. `%s` 바인딩을 저장소 계층(Repository)에 모아 SQL 인젝션 표면을 한곳에 둠. 블로킹 I/O 는 `asyncio.to_thread` | aiomysql(유지보수 정체), ORM(금지) |
| D7 | **인증은 PyJWT + passlib(Argon2id)로 직접 구현** | FastAPI Users 는 SQLAlchemy/Beanie(NoSQL) 어댑터가 필요해 금지 조건과 충돌 | FastAPI Users, Authlib 서버(범위 대비 과함) |
| D8 | **Kanana Safeguard 는 OpenAI 호환 HTTP 로 붙이는 어댑터** | 8B 모델을 앱 컨테이너에 넣으면 Cloud Run 메모리·콜드스타트 감당 불가. vLLM 등 별도 서버로 띄우고 URL 로 연결, 없으면 규칙 가드로 동작 | 앱 내 로딩(무거움), Triton(금지) |
| D9 | **LLM Guard·Guardrails AI 는 '설치되면 쓰는' 선택 어댑터 + 자체 구현** | llm-guard 0.3.10 은 torch==2.0.1 고정으로 Python 3.13 미지원, guardrails-ai 0.11 은 openai<3 요구(본 프로젝트 openai 3.x). 같은 개념(입력 스캐너·출력 검증기)을 직접 구현 | 버전을 낮추면 다른 보안 패치를 못 받음 |
| D10 | **그림 원본 미저장, 정제본만 TTL 세션** | PROJECT "이미지 영구 저장 금지" + 아동 개인정보. 재인코딩으로 EXIF·위치 제거, 1024px 로 축소 | 객체 저장소 보관(삭제 누락 위험) |
| D11 | **작업 실행기는 Strategy**(Celery ↔ BackgroundTasks) | 로컬·소규모는 BackgroundTasks, 운영 부하 시 Celery 워커로 교체. API 는 둘 다 202 + "처리 중" + 폴링 | 항상 Celery(소규모 배포에 과함) |
| D12 | **프런트엔드는 같은 출처에서 서비스** | FastAPI 가 React 빌드를 서빙 → CORS·쿠키·CSP 단순화, Cloud Run 하나로 배포 | 별도 호스팅(CORS 설정·비용 증가) |
| D13 | **양자화는 PyTorch eager(PTQ 동적·정적, QAT) + TorchScript** | ONNX·TensorRT·Triton 금지. 주제 분류기는 보조 신호라 기본 꺼 둠 | ONNX Runtime 양자화(금지) |
| D14 | **Open API 상세기능 경로를 추측하지 않음** | 확인 못 한 경로로 호출하면 엉뚱한 오류가 운영에서 늦게 발견됨 → 503 `OP_NOT_CONFIGURED` 로 즉시 알림 | 추측 경로 하드코딩 |
| D15 | **웹크롤러 자동 수집은 '웹 서버 안 스케줄러 + 별도 프로세스 수집기', 운영은 Cloud Scheduler → Cloud Run Job** | 개발자 명령 없이 수집(웹 서버만 켜면 됨). 수집기의 CPU(크롬·lxml·Kiwi)를 별도 프로세스·낮은 우선순위로 돌려 웹 요청과 GIL·이벤트 루프를 나눠 쓰지 않음. 칸 차지(UNIQUE)+`GET_LOCK` 으로 서버가 여러 대여도 한 번만. 측정: 부하 중 오류 0건 | 요청마다 BackgroundTasks(트래픽 따라 수집 증가), 웹 프로세스 안 스레드(GIL·크롬 메모리 공유), Celery beat(사람이 따로 켜야 하고 Cloud Run 에 워커 없음) — [ADR](CRAWLER_AUTOMATION.md#3-adr-웹크롤러-자동-수집-방식) |
| D16 | **자동 발견: LLM(+기본 목록)은 '후보', 저작권 판정은 코드, 대기열·완료 목록의 원본은 MySQL(YAML 은 사본)** | LLM 이 말한 사망 연도는 틀릴 수 있어 Wikidata·Gutendex 로 확인한 값으로 국내 기준(1962년 이전 사망 또는 사후 70년)을 코드가 판정하고, 모르면 제외. 2단계는 메타데이터만 확인해 본문은 4단계에서 한 번만 받음(전문 미수집). 여러 워커·Cloud Run Job 에서 YAML 동시 수정 경합 없음 | 요청 예시 그대로(LLM 판정·2단계 전문 다운로드·YAML 원본) — [ADR-2](CRAWLER_AUTOMATION.md#142-adr-2-새-작품을-어떻게-찾고-무엇을-원본으로-둘까) |
| D17 | **출처형 자동 발견: 공식 Open API 먼저 → 웹 검색은 '검색'과 'JSON 정리' 두 번 호출 → 승인 도메인만 수집 → '확인 필요'는 최소 수집·서비스 금지** | 웹 검색 없이 Structured Outputs 만 쓰면 URL 을 지어낼 수 있어 검색 인용에 있는 URL 만 남김. 수집 허용은 사람이 도메인 단위로 한 번 결정(승인 대기), 권리·원출처는 코드가 근거와 함께 판정. `sources.yaml` 9개 필드는 그대로 두고 이용 상태는 `rights` 앞머리, 나머지는 `crawl_page_meta`. 검색 API 13종은 검증된 4색을 묶음에 쓰고 API 별 건수는 범례·표로(색 13개는 구분 불가) | LLM 한 번 호출로 URL 까지 받기(지어낸 주소·2차 출처), 새 도메인 자동 수집(커뮤니티·상담글 섞임), YAML 필드 추가(기존 수집기 형식 깨짐) — [ADR-3](CRAWLER_AUTOMATION.md#153-adr-3-출처형-자동-발견--llm-은-후보-코드사람은-판정) |
| D18 | **Open API 는 관문 하나 + 지연 동기화(필요할 때 받아 DB 에 두고 TTL 동안 재사용) + 항목 단위 중복 검사, 학생 화면에는 맥락에 맞는 것만 '참고'로** | 사용자 수와 기관 호출 수를 떼어 놓고(질의 캐시·하루 상한·장애 시 지난 데이터), 어느 경로로 불러도 같은 표·같은 중복 기준. 통계(1~5·7)는 진단처럼 읽힐 수 있어 운영 화면에만. 학생·아이 글은 외부로 보내지 않음 | 밤마다 18종 전체 내려받기(검색형 API 라 '전체'가 없음·한도 낭비·스케줄러 변경), 요청마다 기관 호출(한도 초과·느림), 18종 모두 학생 화면에(낙인·과한 정보) — [ADR-4](PUBLIC_DATA.md#7-adr-4--open-api-응답을-언제-받아-어디에-둘까) |
| D19 | **무슨 그림일까?를 '맞히기 게임'에서 '말 주고받기 놀이'로: 아니야 → 힌트 부탁, 정답 → 그림과 잇기, 마무리 질문 1개, 단계는 State 패턴 + 서버가 `allowed_actions` 를 내려 줌** | 피드백(김재희·방지형·대표 대화 구조): 목적은 정확도가 아니라 언어 상호작용. '아니야' 뒤 곧바로 다시 맞히면 아이가 말할 차례가 사라짐. 버튼 규칙을 서버가 정해 웹·MCP 가 어긋나지 않음. 말투·해석 금지는 검증 노드로 강제(LLM 실수가 아이에게 가지 않음). 자세히: [DRAWING_DIALOGUE.md](DRAWING_DIALOGUE.md) | 질문을 여러 개(아이가 지침, 비교 어려움), 대화 전부 저장(동의·최소 수집 위반), 그림 전처리(요청 '전처리 없이'와 어긋남 — EXIF 방향만 적용) |
| D20 | **데모 계정은 설정(로컬 `.env`·운영 Secret Manager)이 원본, 서버가 켜질 때 `users` 에 맞춤 — 시크릿 버전 고정 + 세대·`GET_LOCK` 으로 여러 인스턴스 경쟁 방지, 운영 약한 비밀번호는 명시적 허용 + 사용 기한, 배포 뒤 계정마다 로그인 확인** | 운영 배포가 `DEMO_PASSWORD` 를 비워 팀원이 로그인할 계정이 없었음. 계정 하나를 같이 쓰면 한 명의 실수로 모두 잠김. Cloud Run 환경 변수 시크릿은 인스턴스 시작 때 읽혀 `:latest` 면 인스턴스마다 값이 다를 수 있음(버전 고정 권장). 배포 중 옛 리비전이 늦게 켜져 새 계정을 끄는 경쟁을 로컬에서 재현. `0000` 은 시큐어코딩 '취약한 패스워드 허용' 위반이라 예외를 설정으로 드러내고 기한을 붙임. 자세히: [DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md) | 코드·이미지에 계정 넣기(하드코드된 중요정보), `--set-env-vars` 평문(설정 화면 노출), 회원가입 화면(제안서 범위 밖), Google 계정 + IAP(더 안전하지만 팀원 모두 Google 계정·추가 설정 필요 — 다음 단계 후보) |

| D21 | **배포 단계마다 '켜기 전 점검 → 켠 뒤 실제 로그인', `.env` 읽기 규칙과 로그인 확인 도구는 하나만**(2026-12-15) | Compose 기동 실패 원인은 코드가 아니라 설정(줄 끝 주석이 값·비밀번호 두 곳·예시 JWT)이었고 빌드 2~3분 뒤에야 보였음. 같은 사람이 로컬·GCP 를 오가므로 `deploy/envfile.py`(Compose·python-dotenv 와 같은 규칙), `env_check.py`(사전 점검), `verify_login.py`(로그인 확인)를 로컬·Cloud Run·Cloud Build 가 함께 씀. 새 디자인 패턴은 넣지 않음 — 점검 규칙은 메서드 목록, 실행 순서는 스크립트 한 곳(`compose.sh up`)이면 충분 | 앱 시작 때 '주석처럼 보이는 값' 전역 검사(모든 기능 설정을 건드림 — 이번 범위 밖), `docker compose up` 만 안내(실패 원인을 로그에서 찾아야 함), Compose 를 버리고 바로 Cloud Run(실패 한 번에 빌드·배포 수 분, 비용) |
| D22 | **실행 안내는 한 줄에 명령 하나 + 스크립트가 여러 명령을 띄어 쓰기로 받음, 운영 정보 탭은 강한 비밀번호 전용 계정에만**(2026-12-15 오후) | 문서의 `status \| logs \| verify \| down`('이 중 하나')을 그대로 실행해 셸 파이프가 되고, 무관한 외부 snap 까지 설치됨. 표기 실수는 사람이 다시 하므로 테스트로 막음. 운영 탭 위험은 '데모 계정'이 아니라 '약한 비밀번호'라서 판정 기준을 비밀번호 강도로 바꿈(사용자 리허설의 D04 경고). 새 패턴 없음 | 문서에 '파이프 아님' 주석만 달기(다시 복사됨), 데모 계정은 운영 탭 금지(운영 탭을 볼 방법이 없어져 결국 0000 계정에 주게 됨), 운영자용 회원가입·별도 역할 표(제안서 범위 밖, DB 변경 필요) |
| D23 | **배포는 bash 스크립트 한 벌 — 스크립트가 '어디서·무엇으로' 실행되는지(실행 위치·gcloud 종류·입력 형식)를 gcloud 전에 확인, Ubuntu 용 gcloud 는 공식 apt 저장소로 설치, 처음 배포는 `demo` 프로필(0~3대)**(2026-12-15 저녁) | 사용자 로그: 윈도 Google Cloud SDK Shell(=cmd)에서 `export`·`./…sh`·`<PROJECT_ID>`·`set A=1 B=2` 가 모두 실패/오작동. 다음 함정: WSL 이 윈도용 gcloud(`/mnt/c/…`)를 잡으면 매우 느리거나 멈춤(Google 커뮤니티 보고, 별도 설치로 해결). 공식 설치는 서명 키를 쓰는 apt 저장소. 비용: CPU 항상 할당 vCPU 1초 $0.000018 → 2 vCPU·2 GiB 1대 30일 ≈ $98(무료 한도 차감, 서울은 더 높음) — 크레딧 $300 의 1/3, Part 4 12.7 도 개인 데모는 최소 0대. 서울은 Cloud Run 도메인 매핑 미지원이라 직접 도메인은 기본값으로 두지 않음. **새 디자인 패턴 없음** — 검사는 함수, 프로필은 값 표 두 줄 | 윈도용 `deploy.cmd` 어댑터(design_patterns.py 의 어댑터처럼 deploy.sh 는 그대로 두고 윈도 창에서 WSL 로 넘김 — gcloud 는 결국 WSL 안에 설치·로그인해야 해 창 하나 줄이는 것 외 이득이 적고, 이 작업 환경에서 윈도 배치 파일을 실행해 볼 수 없어 첫 경험을 검증 안 된 코드에 맡기게 됨 → 보류), PowerShell·Python 으로 배포 스크립트 재작성(두 벌이 어긋남, Cloud Build·Cloud Shell 은 리눅스, 동작하는 스크립트를 크게 바꿈), 항상 `prod`(데모 기간 크레딧 소모), 최소 1대 + 요청 때만 CPU(카드 작업 BackgroundTasks 가 응답 뒤 CPU 를 못 받음) |
| D24 | **스크립트의 gcloud 는 '질문하지 않게'(`CLOUDSDK_CORE_DISABLE_PROMPTS=1`), 읽기 조회는 대리인 함수 `gq`(입력 닫음·60초 제한) 한 곳으로, 필요한 API 는 `REQUIRED_APIS` 한 목록 — `doctor` 는 꺼짐을 알리기만 하고 `setup` 이 켬, `doctor` 는 단계 번호(1/8…)를 찍음**(2026-12-16) | 사용자 로그: `○ 결제 계정 연결` 뒤 무출력 멈춤. 진짜 gcloud(570)로 재현: API 가 꺼지면 `PromptContinue` 가 질문을 **stderr** 에 쓰고 `input()` 으로 대기 → `>/dev/null 2>&1` 이면 질문 없이 무한 대기(15초 제한에서 rc 124), 질문 끄기면 1초 안에 실패. Google 문서: `disable_prompts` 는 모든 질문에 기본값, 스크립트용(`--quiet` 과 같음). 운영체제 수업 자료의 '입력 대기(block) 상태' 그대로. 같은 원인이 `setup`(IAM·Compute API 미포함)·`status`·`deploy` 의 확인 명령에도 있어 한 곳에서 막음. agentic_rag.py `logged_node` 처럼 단계 시작을 찍어 어디서 멈췄는지 보이게 | 멈춘 화면에서 `y` 를 누르게 안내(숨은 질문이라 사용자가 알 수 없음), `doctor` 가 API 를 자동으로 켜기(점검은 아무것도 바꾸지 않아야 함 — 과금 자원의 스위치), 명령마다 `--quiet` 붙이기(새 명령에서 빠뜨림 → 전역 환경 변수 + 테스트), `2>/dev/null` 만 지우기(질문은 보이지만 여전히 멈춤), 서버리스 VPC 커넥터 → Direct VPC egress(Google 권장·커넥터 VM 비용 없음 — 실제 GCP 에서 검증한 뒤 다음 단계 후보) |
| D25 | **이미지 빌드는 빌드 전용 계정 `aidul-build` 으로 고정 — 권한은 자원 단위 3개(빌드 버킷 Storage Admin · 이미지 저장소 Writer · Logs Writer), 소스·로그는 서울 리전 전용 버킷(소스 7일·로그 30일 자동 삭제), 처음이면 `build` 가 만들고 2분 기다림, 새 권한 직후 실패만 한 번 다시**(2026-12-16 오후) | 사용자 로그: `setup` 은 모두 성공, `build` 가 `403 …-compute@developer.gserviceaccount.com does not have storage.objects.get access`. 구글 문서: 2024년 5~6월 이후 처음 빌드하는 프로젝트는 계정을 지정하지 않으면 Compute Engine 기본 계정으로 빌드, 조직 없는 프로젝트는 예전 Cloud Build 계정을 고를 수 없음. 사용자 지정 계정은 로그를 Cloud Logging 이나 사용자 버킷에 둬야 하고(기본 로그 버킷 불가), 사용자 버킷에 로그를 쓰려면 그 버킷에 Storage Admin 이 필요. GA `gcloud builds submit` 은 Cloud Logging 전용 로그를 화면에 보여 주지 않음(gcloud 570 소스 — 'only displays logs from Cloud Storage') → 로그도 버킷에 둬야 빌드 중 화면이 멈춘 것처럼 보이지 않음(D24 의 '무출력 대기' 재발 방지). IAM 반영은 보통 2분·길면 7분 이상, 막 만든 계정은 '결국 일치'라 다시 시도 권장. 진짜 gcloud 로 요청 본문(serviceAccount·logsBucket·소스 버킷)을 확인. **새 디자인 패턴 없음** — 최소 권한 원칙과 멱등(빠진 것만 만듦)으로 충분 | Compute Engine 기본 계정에 `roles/cloudbuild.builds.builder` 추가(구글 안내 중 하나지만 VM 등 여러 서비스가 함께 쓰는 계정의 권한이 넓어짐), 프로젝트 전체 `roles/storage.admin`·편집자(모든 버킷·이미지), 예전 Cloud Build 계정으로 되돌리기(조직 없는 프로젝트는 불가), `options.logging: CLOUD_LOGGING_ONLY` 설정 파일(GA gcloud 가 로그를 보여 주지 않아 수 분간 무출력), `--default-buckets-behavior=REGIONAL_USER_OWNED_BUCKET`(버킷 이름·권한이 구글 규칙에 묶여 점검·정리가 어려움), `gcloud beta builds submit`(베타 구성요소 설치 필요) |
| D26 | **배포가 '앱이 켜질 수 있는 조건'을 맞춰 줌 — 외부 키는 값이 있을 때만 시크릿으로 연결(자리표시는 빈 값), 워커 수는 vCPU 에 맞춰 배포 프로필이 정함(demo 1·prod 2, prod 4 GiB), 시작 CPU 부스트, 버킷 마운트는 앱 사용자 uid/gid, 실패하면 그 리비전 로그를 읽어 원인 안내**(2026-12-16 저녁) | `deploy` 의 `failed to start and listen on the port … PORT=8080` 은 결과일 뿐이라 원인을 몰랐음. 같은 환경을 재현해 ① 자리표시 `unset` 을 진짜 키로 보고 시작 중 OpenAI 401 → uvicorn 이 서버 전체 종료 ② 워커 2개 × 약 1.1 GiB = 2 GiB 한도·1 vCPU 에서 워커 재시작 ③(다음 함정) 버킷 마운트 root 소유를 확인. 앱 설정 규칙(빈 키 = 키 없음)을 바꾸는 대신 배포가 빈 값을 넘겨 기능 변경 없이 고침. 워커 수는 이미지 기본 2(Compose 그대로) + 환경 변수로 덮어씀 — 이미지를 프로필마다 따로 만들지 않음. 이미지 기록에 `start-contract=2` 를 남겨 예전 이미지로 배포하면 먼저 멈춤. 대안: (가) 앱이 `unset` 을 키 없음으로 해석 — 앱 기능 변경이라 범위 밖 (나) 2 GiB 에 워커 2개 + 메모리만 늘림 — demo 비용·1 vCPU 재시작은 남음 (다) HTTP 시작 확인 — Host 검사(TrustedHost)와 맞물려 실제 GCP 확인 뒤 | 4.5, D24·D25 |
| D27 | **운영 설정의 출처는 `deploy.sh` 하나(환경 변수 + Secret Manager) — `.env` 는 운영에 가지 않으므로 키는 `keys` 명령으로 옮기고, Celery 워커는 같은 컨테이너(시작 프로그램 `serve.py`가 웹 → 워커 순서로 켜고 지켜봄), MCP 는 컨테이너 안에서 점검, 웹크롤러는 수집 전용 Job 이 하고 웹은 결과만 읽음**(2026-12-17) | 데모 영상: 「연동 상태」 6줄이 '사용 안 함·문제 있음', 사용자는 `.env` 에 다 넣었다고 함. 원인은 하나(Cloud Run 은 `.env` 를 읽지 않음 — 비밀값 보호를 위한 의도)라 '`.env` 를 이미지에 넣기'가 아니라 '배포가 같은 값을 운영 방식으로 넣기'로 고침. 같은 컨테이너 워커는 측정으로 결정: 웹 1,143 MiB + 첫 카드 작업 뒤 워커 553 MiB ≈ 1.6 GiB → demo 3 GiB. 웹이 포트를 연 뒤 워커를 켜 시작 확인(포트)에 영향이 없고, 워커가 계속 죽어도 웹은 그대로(AdaptiveJobRunner 가 BackgroundTasks 로). 브라우저 '지금 수집' 버튼은 웹 계정에 Job 실행 권한을 줘야 해 넣지 않음(최소 권한). **새 디자인 패턴 없음** — `serve.py` 는 프로세스 두 개를 켜고 지켜보는 작은 관리자(supervisor) 함수 묶음이고, 기존 AdaptiveJobRunner(전략 전환)·템플릿 메서드(`_component`)를 그대로 씀 | `.env` 를 이미지·업로드에 포함(비밀값이 Artifact Registry·빌드 버킷에 남음), 사이드카·워커 전용 서비스(§4.6 표 — 데모 규모에 비용·복잡도 대비 이득 적음), supervisord 같은 외부 관리자(이미지에 패키지·설정 파일 추가, 신호·종료 코드 처리를 다시 맞춰야 함), 웹 이미지에 크롬·수집기(사용자 요청과 자원 경쟁, 인스턴스마다 중복 수집), `.env` 전체를 Secret Manager 로(로컬 개발용 DB 비밀번호·JWT 가 운영을 덮음 → 허용 7개 키만) — [ARCHITECTURE §4.6](ARCHITECTURE.md#46-운영-설정은-어디서-오나--연동-상태-오류-6개2026-12-17) |
| D28 | **운영의 '나가는 길'과 '비밀값의 모양'도 설계 항목 — 서울 고정 IP(전용 서브넷 커넥터 + Cloud NAT)로 모든 나가는 연결을 보내고, 바꾼 뒤 DB·Redis 를 확인해 실패하면 자동 되돌림. 비밀값은 끝 줄바꿈 없이 만들고(`printf '%s'`), 이미 있는 `API_KEYS` 는 deploy 가 정리**(2026-12-17 오후) | 데모 영상 14:27: 같은 키로 내 PC 는 모두 ○, 운영은 MCP ×·공공 Open API 13개 시간 초과. 운영 서버에서 커리어넷·국립중앙도서관·odcloud 는 응답 → 서버 연결이 아니라 기관별 IP 정책(공개 측정: 해외·클라우드 노드에서 `apis.data.go.kr`·KOSIS·법제처 연결 시간 초과). 구글 문서: 기본은 공유 동적 IP 풀, IP 기반 방화벽에는 Cloud NAT 고정 IP, `--range` 커넥터의 숨은 서브넷은 NAT 설정에 못 씀, Direct VPC + NAT 는 시작 지연. MCP 는 시크릿 끝 줄바꿈을 작업 환경에서 같은 세 줄로 재현 — FastAPI(공백 제거 비교)와 MCP(그대로 헤더) 규칙 차이. MCP 서버 코드를 바꾸지 않고(범위 밖) 값의 출처(시크릿)를 고침. **새 디자인 패턴 없음** — 배포 단계는 멱등 함수, 되돌리기는 '확인 실패 → 이전 설정' 한 줄 | 지금 커넥터에 NAT(숨은 서브넷이라 불가), Direct VPC egress(NAT 와 함께 시작 지연 30초+), 내 PC·국내 서버 중계(운영이 PC 에 묶임), 기관 IP 등록만(공유 풀은 주소가 바뀜), MCP 서버가 키 공백을 지우게(동작은 맞지만 MCP 기능 변경 — 범위 밖이고 원인은 시크릿 값) — [ARCHITECTURE §4.7](ARCHITECTURE.md#47-나가는-길--서울-고정-ipcloud-nat와-비밀값-끝-줄바꿈2026-12-17-오후) |
| D29 | **자동 작업의 '쉬는 조건'은 저절로 풀려야 하고, 쉬는 것도 기록한다 — 작품 찾기의 사람 검토 속도는 '최근 7일 새 글 40편'(문장 누적 500건 대신), 스케줄러가 판단하고 자식 프로세스에는 `--ignore-backlog`, 대기열 사본은 수집 직전 DB 원본에서 다시 만들고 Job 의 작품 찾기 파일은 버킷, 칸마다 '언제·무엇을·왜'(쉼 포함)를 버킷에 남겨 「연동 상태」가 보여 주고 시간대 안에서 끊기면 경고**(2026-12-18) | 데모 영상 12-18: 00:21 원문 대조 뒤 밤새 기록 없음, 「웹크롤러」 검색 API 0(이번 달·올해도 0), 「연동 상태」 Open API 모두 ○ → API 실패가 아니라 미실행. 작업 환경에서 같은 밤을 재현: 예전 코드는 34칸 모두 `idle "검토 대기 후보 12658건 — 작품 찾기 쉼(기준 500건)"`. 문장 상태를 바꾸는 검토 기능이 없어 누적 기준은 영원히 풀리지 않음(운영체제의 기아 상태 → 에이징처럼 기간 기준). 같은 재현에서 컨테이너 디스크를 칸마다 지우면 외교부 연설문 쪽이 3번 실패(Part 4: 컨테이너가 사라지면 파일도 사라짐 → 볼륨). **새 디자인 패턴 없음** — 기존 템플릿 메서드(`run_once`)·커맨드(`command`)에 조건 한 줄·인자 하나, 기록은 함수 하나 | 숫자만 올리기(다시 멈춤), '검토 대기 글 수' 누적(검토 완료 기록이 없어 역시 기아), 검토 완료 버튼(「웹크롤러」 화면·DB 변경 — 범위 밖), 대기열 사본을 이미지에 넣기(DB 와 어긋남), '쉼'도 `crawl_runs` 에(하룻밤 34줄·요약 쿼리 의미 변경), Cloud Logging 만 보기(운영자가 브라우저에서 못 봄) — [CRAWLER_AUTOMATION §16](CRAWLER_AUTOMATION.md#16-작품-찾기가-밤새-쉰-문제--기아-상태job-디스크마지막-자동-확인2026-12-18-개선) |
| D30 | **운영 확인은 Cloud Run 이 예약하지 않은 주소(`/health`)로, 나가는 길 변경은 '바꾸기 전 확인 → 바꾸기 → 바꾼 뒤 다시 확인', 이미지마다 다른 의존성은 '빌드 때 전부 가져와 보기'(자기 점검) + 계약 시험, 자식 프로세스가 죽으면 마지막 예외를 가려서 화면에**(2026-12-18 오후) | 사용자 터미널 12:13: `egress` 6/6 → `/healthz 확인 실패: HTTPError` → 되돌림. 같은 기록의 `deploy`·`status`·`verify-login` 도 모두 `/healthz → 404` 인데 로그인은 200 → Cloud Run 공식 문서 '예약된 URL 경로(z 로 끝나는 일부 경로)'. 되돌린 값을 deploy 가 이어받아 공유 풀이 고정됨. 12:12 수집 Job: 작업 환경에서 이미지와 같은 COPY 목록·최소 의존성으로 재현 → `ModuleNotFoundError: fastapi`(app.core.errors). 두 사고 모두 시험의 가짜·환경이 운영보다 친절해서 놓침 → 가짜를 운영처럼(예약 주소 404), 이미지 폴더 구성을 시험에서 만듦. Part 4 실습·리눅스 명령 정리의 확인 주소도 `/health`. **새 디자인 패턴 없음** — 별칭 경로 하나, 확인 순서 바꾸기, AST 를 따라가는 점검 함수, 실패 이유를 뽑는 함수 | `/healthz` 이름 바꾸기(Compose·HEALTHCHECK·MCP·시험까지 바뀜), 리비전 로그 문구로 확인(늦고 깨지기 쉬움), 바꾼 뒤 확인 없애기(DB·Redis 경로 끊김을 모름), 수집 이미지에 웹 requirements 전체(이미지 비대), 오류 클래스를 웹 프레임워크와 분리(더 깔끔하지만 공용 Open API 모듈 변경 — 다음 단계) — [ARCHITECTURE §4.8](ARCHITECTURE.md#48-확인-주소와-이미지-계약--cloud-run-예약-주소-healthz수집-이미지에-빠진-라이브러리2026-12-18-오후) · [CRAWLER_AUTOMATION §17](CRAWLER_AUTOMATION.md#17-운영-첫-작품-찾기가-종료-코드-1--수집-이미지에-빠진-라이브러리2026-12-18-오후) |

| D31 | **작품 찾기는 '하룻밤 예산' — 지금 수집할 대기열이 떨어지면 다시 찾되 밤마다 3번까지, 지난 찾기가 0쪽·실패면 30분 쉼, 재시도 대기 쪽은 막지 않음, 남는 칸은 후보 문장 선별**(2026-12-20) | '성공하면 20시간 쉼'이라 하룻밤 1번 → 01:20 에 대기열이 비고 05:50 까지 26칸이 쉼. 예산·백오프는 '찾을 거리가 있을 때만 더 찾고, 없으면 멈추는' 자기 조절 규칙 | 사용자 제안 '문장 500건 미만이면 계속 찾기'(이미 19,778건 → 조건이 영원히 거짓, 0쪽이어도 10분마다 OpenAI·위키 헛호출, 원문 대조가 밀림) · `EVERY_HOURS` 만 낮춤(0쪽·실패 구분 못 함) |
| D32 | **수집 문장은 '밤에 고르고 낮에 쓴다' — 규칙 → LLM-as-a-Judge(+라벨 초안) → quotes(Q10001~, ai_screened, 원문 그대로) → 사람 승인. 결과 없음은 코드만 남겨 밤 찾기의 주제로**(2026-12-20) | 제안서 '실시간 인용문 생성 제외'·'라벨 초안은 AI, 최종은 사람'·'AI 문장을 인용문처럼 표시 금지'를 지키면서 수집 데이터를 서비스에 씀. 요청 지연·비용 그대로, 학생 글이 외부로 가지 않음 | 요청 시점 OpenAI 웹 검색(5~20초·비용, 출처 오인용·권리 미확인, 학생 글 외부 전송) · 수집 문장 전체를 바로 검색 색인에(옛말·영어·맥락 없는 조각이 답으로 나옴) · '무슨 그림일까? - AI 답변'에 인용문(아이 말투·해석 금지 규칙과 충돌, 화면 변경 필요 → 예약만) |
| D33 | **두 게시판은 '같은 뜻 = 같은 이름' — title·collected_at·usage_type·usage_labels 를 공통 필드로, 뜻이 다른 이름은 섞지 않음**(2026-12-20) | 사용자 요청의 칸 통일. 웹크롤러 `source_type`(문학·연설)과 공공데이터 '서비스 이름'은 뜻이 달라 같은 이름이면 오해 → 서비스 이름은 `source`·`service` 그대로, 공공데이터 `source_type` 에는 같은 뜻(내용 유형=묶음)을. 이용 확인 상태(권리)와 데이터 활용(쓰인 곳)도 분리 | 사용자 예시대로 서비스 이름을 `source_type` 으로(두 게시판에서 같은 이름이 다른 뜻) · DB 열 이름 변경(ALTER·다른 화면·MCP 깨짐) |

## 2. 디자인 패턴 적용 위치

필요한 곳에만 썼습니다. 패턴 이름을 붙이기 위한 추상화는 만들지 않았습니다.

2026-12-20(D31~D33)에는 바꿔 끼울 일이 실제로 있는 곳에만 전략을 더했습니다 — 작품 찾기 정책 `DiscoveryPolicy`(BudgetedRefill·NightlyOnce: 설정 한 줄로 예전 동작으로 되돌림), 판정 엔진 `CurationJudge`(OpenAI·규칙: 키가 없거나 장애일 때), 그리고 추천 후보를 통째로 바꿔 끼우는 불변 스냅숏 `QuoteSnapshot`(여러 요청이 동시에 읽는 동안 섞이지 않게). 선별 단계는 기존 `CandidatePipeline` 과 같은 파이프라인(앞 단계가 거르면 뒤 단계는 안 봄), SQL 은 `CurationRepository`·`DataUsageRepository` 에 모았습니다.

2026-12-18 오후(D30)에도 새 패턴을 넣지 않았습니다. `/health` 는 같은 함수에 경로 하나를 더한 별칭이고, egress 의 '바꾸기 전 확인'은 기존 절차의 순서를 바꾼 것이며, 수집 이미지 자기 점검(`crawler/image_check.py`)은 import 문을 따라가는 함수 몇 개입니다. 시험 쪽에서는 기존 가짜(Fake) 서비스가 운영 Cloud Run 처럼 예약 주소에 404 를 주도록 고쳤습니다 — 가짜가 진짜보다 친절하면 시험은 통과하고 운영은 실패합니다([점검표](templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md)).

2026-12-18(D29)에는 새 패턴을 넣지 않았습니다. 작품 찾기 기준은 스케줄러 템플릿 메서드(`run_once`)의 조건 하나, `--ignore-backlog` 는 커맨드(`command`)의 인자 하나, '마지막 자동 확인'은 기존 실행 기록 파일(`crawler/status.py`)에 구역 하나를 더한 함수입니다.

2026-12-16 오후(D25)에는 새 패턴을 넣지 않았습니다. '누가 빌드하는가'를 전용 계정으로 고정하고 권한을 자원 단위로 준 것은 디자인 패턴이 아니라 최소 권한 원칙이고, 준비 함수는 '빠진 것만 만든다'(멱등)는 규칙 하나면 충분했습니다. 읽기 조회는 D24 의 대리인 `gq` 를 그대로 씁니다.

2026-12-16(D24)에는 배포 스크립트의 gcloud 읽기 조회를 대리인(Proxy) 함수 `gq` 한 곳으로 모았습니다(design_patterns.py 의 '매니저가 먼저 받고 진짜 가수에게 전달' 구조 — 진짜 gcloud 앞에서 질문·입력·시간을 통제). 2026-12-15 저녁 배포 개선(D23)에는 새 패턴을 넣지 않았습니다. 윈도 실행 창을 WSL 로 잇는 어댑터를 검토했지만 이득이 작고 이 환경에서 검증할 수 없어 보류했습니다(D23 '대안').

| 패턴 | 위치 | 쓰는 이유 |
|---|---|---|
| Singleton | `KoreanTokenizer.instance()`, `MySQLPool.instance()`, `get_settings()`(lru_cache), `load_topic_classifier()` | Kiwi 로딩(≈1초)·커넥션 풀은 프로세스당 하나 |
| Strategy | `LLMProvider`(OpenAI/Offline), `EmbeddingStrategy`(OpenAI/Hashing), `JobRunner`(Celery/Background), 크롤러 `Fetcher`(httpx/Selenium), 자동 수집 `CrawlProcessRunner`(테스트에서 가짜 실행기로 교체), 자동 발견 `WorkSuggester`(OpenAI Structured Outputs → 기본 목록 순서로 시도) | 설정만으로 구현 교체, 장애 시 대체 |
| Factory Method | `create_llm_provider`, `create_embedding_strategy`, `create_store`, `create_session_store`, `create_job_runner`, MCP `build_server`, `create_suggesters`·`create_resolvers` | 환경에 맞는 구현 선택을 한곳에 |
| Abstract Factory | `GuardFactory.quote_input_chain()` / `drawing_hint_chain()` | 같은 가드 '제품군'을 기능별 설정으로 조립 |
| Builder | `QuoteIndexBuilder`(임베딩→FAISS→BM25), `QuoteGraphBuilder`, `DrawingGraphBuilder` | 단계별 조립과 캐시 재사용 |
| Chain of Responsibility | `GuardChain`(입력검증→인젝션→PII→위험), 크롤러 `CandidatePipeline` | 앞 단계가 차단하면 뒤는 실행 안 함, 정제 텍스트 전달 |
| Template Method | `Guard.run()`→`_check()`, `OpenApiClient.fetch()`→`build_request()/normalize()`, `Fetcher.fetch()`→`_fetch()`, `CrawlScheduler.run_once()`(계획→칸 차지→잠금→실행→기록 순서 고정), `WorkResolver.resolve()`(작가 확인→국내 저작권 판정→위키문헌 문서, 한국·영어권 하위 클래스), `DemoAccountProvisioner.sync()`(읽기→비밀번호 규칙→잠금·세대 확인→반영→빠진 계정 끄기→기록, 2026-12-15) | 공통 안전 절차(시간 측정·예외·호스트 검사)를 고정. 계정 동기화는 순서가 바뀌면(예: 세대 확인 전에 끄기) 옛 리비전이 새 계정을 끌 수 있어 순서를 한곳에 고정 |
| Decorator | `logged_node()`(그래프 노드 로깅·계측), `@limiter.limit` | 로직 변경 없이 관측·제한 추가 |
| Observer | `EventBus`(가드 판정 → 감사 로그·로거 구독) | 가드는 저장 방식을 모름 |
| State | `drawing_state.py`(Guessing/AwaitingHint/AwaitingReveal/Reflecting/Closed, 2026-12-14) | 3회 제한·힌트 부탁·정답 연결·마무리 질문 전이를 클래스로 강제하고, 단계마다 할 수 있는 행동(`allowed_actions`)을 화면·MCP 에 그대로 내려 줌 |
| Command | `JobCommand`(RenderCardJob, EvaluationJob), 자동 수집 `CrawlPlan` → 수집기 명령줄(`CrawlScheduler.command`) | 즉시·지연·원격 실행을 같은 객체로 |
| Facade | `QuoteService`, `DrawingService`, `Container`, MCP `AidulApiClient`, `OpenApiGateway`·`PublicDataService`(공공 데이터) | 라우터·MCP 는 복잡한 내부를 모름 |
| Adapter | `KananaSafeguardClient`, `PIIGuard`(Presidio), LLM Guard 스캐너, 자동 발견 `MediaWikiClient`·`WikidataClient`·`GutendexClient` | 외부 도구 인터페이스를 `Guard` 로 맞춤 |
| Proxy | 배포 스크립트 `gq`(gcloud 읽기 조회 대리인: 질문 끄기·입력 닫기·시간 제한, 2026-12-16), Open API `TTLCache`(캐싱 프록시) + 관문의 DB 질의 캐시·하루 상한, `SessionStore`(Redis/메모리 접근 대리), MCP 서버(원격 API 대리), 자동 발견 `PoliteApiClient`(간격·User-Agent·maxlag·재시도·호출 기록을 한곳에서) | 비용·접근 통제 |
| Proxy(Bulkhead) | `llm/bounded.py` `BoundedProvider`(그림 놀이 LLM 동시 호출 제한, 2026-12-14) | 사용자가 몰릴 때 LLM 대기열이 쌓이지 않게 인스턴스당 동시 8개, 3초 안에 자리가 없으면 규칙 엔진이 바로 대답 |
| Mediator | `DrawingService.act()`(잠금 → 상태 전이 → 대화 그래프 → 세션 저장 → 대화 기록, 2026-12-14) | 상태 기계·대화 그래프·세션 저장소·기록기가 서로를 모르게 하고 순서를 한곳에서 관리 |
| Interpreter | `rag/context.py` 의 `Rule.interpret()` | 맥락 규칙(주제·주의·위기)을 데이터처럼 선언 |
| Bridge | `llm/base.py` — '무엇을'(추천 선택·그림 추측)과 '어떻게'(OpenAI·오프라인) 분리 | 기능과 엔진을 따로 확장 |
| Repository | `CrawlRepository`, `DiscoveryRepository`, `CrawlerDashboard`(읽기 전용), `PublicDataRepository`·`PublicDataDashboard`(공공 데이터) | SQL(`%s` 바인딩)을 한곳에 모아 스케줄러·화면 로직과 분리 |
| Fake(테스트 대역) | `crawler/discovery/fixtures.FixtureTransport`, 배포 시험의 가짜 gcloud·가짜 Cloud Run 서비스(12-18 오후: 예약 주소 `/healthz` 는 404 — 운영과 같게) | 인터넷 없이 위키미디어·Gutendex 와 같은 모양의 응답(시간 초과·XML 섞음)으로 1~5단계 전체 재현 |
| Flyweight | 검색 결과는 문구 ID 만 들고 다니고 문구 객체는 한 번만 보관 | 메모리·직렬화 절약 |
| Strategy(2026-12-20) | `DiscoveryPolicy`(BudgetedRefill·NightlyOnce), `CurationJudge`(OpenAI·Heuristic, `create_judges` 팩토리) | 찾기 정책·판정 엔진을 설정·장애에 따라 바꿔 끼움, 정책은 DB 를 보지 않는 순수 함수라 시험이 쉬움 |
| Pipeline(2026-12-20) | `crawler/curation`: 규칙 검사 → LLM-as-a-Judge → 등록 → 사람 검토 | 값싼 단계가 먼저 걸러 비싼 LLM 호출을 줄임 |
| Immutable Snapshot(2026-12-20) | `QuoteSnapshot`(문구 사전·검색기·그래프)을 통째로 교체 | 후보가 바뀌어도 진행 중인 요청은 같은 한 벌로 끝남(잠금 없음) |
| Repository(2026-12-20) | `CurationRepository`, `DataUsageRepository`, `app/db/quote_pool.py` | 선별·활용·결과 없음 SQL(`%s` 바인딩)을 한곳에 |

## 3. 금지 기술 준수와 의존성 검증

| 금지 | 확인 방법 | 결과 |
|---|---|---|
| AWS | 코드·설정 검색, 배포는 GCP 전용 스크립트 | 미사용 |
| SQLAlchemy·SQLite·NoSQL | 의존성 트리(`pip-audit` 해석 152개) 검토, 저장소는 MySQL·Redis(캐시·세션 용도) | 미사용. Redis 는 세션 캐시·브로커로만 쓰고 업무 데이터 저장소로 쓰지 않음 |
| Gradio·Streamlit | 화면은 React + TypeScript 직접 구현(UI 라이브러리 없음) | 미사용 |
| Flask·Django | 백엔드 FastAPI | 미사용 |
| Triton·ONNX·TensorRT | ChromaDB 대신 FAISS, ONNX 없는 PyTorch 양자화 | 미사용 |

## 4. 프롬프트 설계(온라인 모드)

- 시스템 프롬프트에 역할·금지 사항(문장 생성 금지, 진단 금지, 후보 밖 ID 금지)을 두고, 사용자 요약은 구분자 안에 데이터로만 넣습니다.
- 후보는 ID·원문·의미·태그만 전달합니다(PUBLIC_KEYS 화이트리스트). 저작권 판단·내부 메모는 보내지 않습니다.
- `with_structured_output(..., method="json_schema")` 로 `{quote_id, reason}` 스키마를 강제하고, 검증 실패 시 1회 재시도 후 오프라인 엔진으로 대체합니다.
- 그림 추측은 1024px 정제본만 보내며 "짧은 질문형, 실력 평가·심리 해석 금지, 이전 추측 반복 금지"를 지시합니다.
- 그림 대화(2026-12-14)는 공통 말투 규칙(`DIALOGUE_STYLE`: 유아 프로그램 반말, 그림 속 글씨 읽지 않기, 손·테두리 무시, 회전 가능성)에 단계별 할 일(추측·정답 연결·마무리 반응)을 붙여 세 가지 구조화 출력(`LLMGuess`·`LLMConnection`·`LLMReflection`)으로 받습니다. 아이 말은 `<child>` 안에 데이터로만 넣습니다.

## 5. 확장 지점

| 바꾸고 싶은 것 | 고칠 곳 |
|---|---|
| 다른 LLM | `LLMProvider` 구현 추가 + `create_llm_provider` |
| 다른 임베딩 | `EmbeddingStrategy` 구현 추가(인덱스는 내용 해시로 자동 재생성) |
| 새 가드 | `Guard` 상속 → `GuardFactory` 체인에 추가 |
| 새 Open API | `OpenApiClient` 상속(허용 파라미터 정규식 필수) → `ALL_CLIENTS` |
| 자동 수집 시간대·간격·한 번에 수집할 소스 수 | `.env` 의 `CRAWL_*`(코드 수정 없음) |
| 새 수집처 | [수집처 추가 요청서](templates/CRAWL_SOURCE_REQUEST_TEMPLATE.md) 승인 → `crawler/sources.yaml` → `python -m crawler.auto_run --force` 로 확인 |
| 새 작업 | `JobCommand` 상속 → `COMMANDS` |
