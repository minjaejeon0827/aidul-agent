# 아이들 에이전트 (Aidul Agent)

청소년의 고민에 맞는 **검증된 한 문장**을 골라 주는 「오늘의 문장」과, 아이가 그린 그림을 AI 가 세 번까지 맞혀 보는 「무슨 그림일까?」를 제공하는 AI 에이전트 서비스입니다. 외부 AI 에이전트용 **MCP 서버**와 공공 Open API 18종(XML→JSON 변환, 2026-12-10 국립중앙도서관 ISBN·국회 연설 회의록 3종·외교부 연설문 추가) 연동을 포함하고, 화면의 「연동 상태」 탭에서 FastAPI·MySQL·Redis·Celery·MCP 서버·웹크롤러·Open API 키를 버튼 하나로 점검할 수 있습니다.

## 핵심 원칙

- **만들지 않고 고른다** — LLM 은 검색된 후보 ID 중 하나를 고르고 이유만 씁니다. 화면의 문장은 항상 등록된 원문입니다.
- **없으면 없다고 한다** — 맞는 문장이 없으면 `no_result`.
- **안전이 먼저** — 위기 신호(자해·학대·학교폭력)면 문장 대신 109·1388·117/112 안내.
- **아이가 정한다** — 그림 정답은 아이가 판정하고, AI 는 실력 평가·심리 해석을 하지 않습니다. 그림 원본은 저장하지 않습니다.

## 결과 한눈에(오프라인 엔진 기준, 2026-12-01)

| 영역 | 결과 |
|---|---|
| 검색 | Hit Rate@5 0.967 · MRR 0.908 · all-hit@20 1.000 |
| 추천 | 정답률 0.867(dev 0.917 / holdout 0.667) · 주의·반복 위반 0 · 위기 안내 100% · RAGAS-Score 0.850 |
| 그림 놀이 | 3번 안 맞힘 11/12 · 금지 표현 0 · 이미지 삭제 100% |
| 보안 | 인젝션 차단 21/21 · 과차단 0/30 · Promptfoo 23/23 · Bandit 0 · pip-audit 0 |
| 테스트 | pytest 90/90(커버리지 78%) · vitest 11/11 · E2E 12/12 |

OpenAI·Kanana·공공 API 는 개발 환경에서 외부 접속이 막혀 있어 코드 경로만 구현했고, 수치는 오프라인 엔진(규칙 선택기 + 해싱 임베딩)으로 측정했습니다. 키를 연결하면 같은 명령으로 다시 측정합니다.

## 빠른 시작

```bash
cd backend && python -m pip install -r requirements-dev.txt && cp .env.example .env
# .env: API_KEYS, JWT_SECRET, DEMO_PASSWORD 를 채우고, DB 없이 띄우려면 USE_MYSQL=false, REDIS_URL= 로
python scripts/build_quote_dataset.py && python scripts/build_golden.py \
  && python scripts/make_sample_drawings.py && python scripts/publish_samples.py
cd ../frontend && npm ci && npm run build
cd ../backend && python -m uvicorn app.main:app --port 8000     # http://127.0.0.1:8000
```

MySQL·Redis·Docker·GCP·MCP 실행은 [실행 가이드](docs/RUN_GUIDE.md)를 보세요.

로그인 데모 계정(2026-12-15): `demo`·`demo1`·`demo2`·`demo3` / `0000`(`.env.example` 기본). 운영(GCP Cloud Run)에서는 `./deploy/gcp/deploy.sh demo-accounts` 로 Secret Manager 에 넣고 `verify-login` 으로 계정마다 로그인을 확인합니다 — [데모 계정 문서](docs/DEMO_ACCOUNTS.md).

배포 전 리허설(2026-12-15): 내 PC(WSL·리눅스·맥)에서 운영과 같은 이미지로 `export MYSQL_PASSWORD=… MYSQL_ROOT_PASSWORD=…` → `./deploy/local/compose.sh fix` → `./deploy/local/compose.sh up`(사전 점검 → MySQL·Redis·Celery 기동 → 4계정 로그인 확인). GCP 는 **Ubuntu(WSL) 터미널**에서(윈도 Google Cloud SDK Shell·PowerShell 은 안 됨) `install-gcloud`(처음 한 번) → `doctor` → `setup` → `build` → `deploy` → `demo-accounts` 순서로 `./deploy/gcp/deploy.sh 명령` 을 한 줄에 하나씩, 처음 배포는 쓸 때만 과금되는 `demo` 프로필 — [실행 가이드 §4·§5](docs/RUN_GUIDE.md).

## 구조

```
aidul-agent/
├── backend/
│   ├── app/
│   │   ├── core/            설정·로깅(PII 마스킹)·보안(JWT·API 키)·미들웨어(보안 헤더·본문 제한)·속도 제한·오류
│   │   ├── guards/          입력검증·인젝션·PII(Presidio)·위험(Kanana)·출력검증·이미지 가드
│   │   ├── rag/             Kiwi 토크나이저·임베딩 전략·FAISS·하이브리드 검색·맥락 규칙·int8 주제 분류기
│   │   ├── llm/             gpt-6-luna 공급자·오프라인 공급자·그림 특징 추출
│   │   ├── graphs/          LangGraph: 오늘의 문장·그림 추측(검증 노드 포함)
│   │   ├── voice/           받아쓰기 중계·AI 낭독(OpenAI Realtime)·이용권
│   │   ├── services/        퍼사드·그림 상태 기계·세션 저장소(Redis)·DI 컨테이너
│   │   ├── tasks/           작업(Command)·Celery/BackgroundTasks
│   │   ├── openapi_clients/ 공공 Open API 18종·XML→JSON·TTL 캐시
│   │   ├── mcp_server/      MCP 서버(도구 11·리소스 2·프롬프트 1)
│   │   ├── db/              MySQL 스키마·풀·저장소
│   │   └── routers/         REST API v1
│   ├── crawler/             Selenium + BeautifulSoup4 수집·정제·원문 대조
│   ├── evaluation/          검색·생성 지표, RAGAS 교차 확인, LLM-as-a-Judge, 보안·그림 평가
│   ├── quantization/        PTQ 동적·정적, QAT 실험
│   ├── data/                문구(JSON·CSV)·골든셋·예시 그림
│   ├── redteam/             Promptfoo 설정
│   ├── e2e/                 Playwright E2E
│   ├── tests/               pytest 90개
│   └── reports/             평가·테스트·보안 점검 결과
├── frontend/                React 19 + TypeScript(UI 라이브러리 없음), Vitest
├── mcp/                     MCP 클라이언트 설정 예시
├── deploy/gcp/              Cloud Run 배포 스크립트·Cloud Build
├── demo/                    데모 영상(MP4·GIF)
├── docs/                    문서
├── Dockerfile · docker-compose.yml · Makefile
```

## 문서

| 문서 | 내용 |
|---|---|
| [PRD](docs/PRD.md) | 문제·사용자·요구사항·성공 지표·출시 조건 |
| [아키텍처·시퀀스](docs/ARCHITECTURE.md) | **처음이면 §0 지도부터** — 구성도, LangGraph 노드, 시퀀스 다이어그램 4종, GCP 구성 |
| [ERD](docs/ERD.md) | MySQL 스키마 |
| [API 명세](docs/API_SPEC.md) · [OpenAPI JSON](docs/api/openapi.json) · [호출 예시](docs/API_EXAMPLES.md) | REST·MCP |
| [라벨 기준](docs/LABEL_GUIDELINE.md) · [골든셋 기준](docs/GOLDEN_DATASET.md) | 데이터 기준 |
| [평가 보고서](docs/EVALUATION_REPORT.md) · [E2E 보고서](docs/E2E_TEST_REPORT.md) · [테스트 결과](docs/TEST_RESULTS.md) | 품질 |
| [설계 설명서](docs/DESIGN.md) · [보안](docs/SECURITY.md) | 결정 근거·디자인 패턴·KISA 점검표 대응 |
| [출처 목록](docs/SOURCES.md) | 문구·그림·글꼴 출처와 권리 근거 |
| [공공 데이터](docs/PUBLIC_DATA.md) | Open API 18종 쓰는 곳, '참고' 화면, 호출 기록·중복 검사 저장, 「공공 데이터」 탭, ADR-4 |
| [음성·말투](docs/VOICE_AND_TONE.md) | 2026-12-23: 받아쓰기·음성 모드(gpt-live-transcribe · gpt-realtime-2.1-mini), '고른 이유' 친구 말투, 비용·개인정보·문제 해결. **2026-12-26 그림 놀이 음성 개선은 §11** |
| [무슨 그림일까? 대화 설계·평가](docs/DRAWING_DIALOGUE.md) | 2026-12-14 개편: 아니야 → 힌트 부탁, 정답-그림 연결, 마무리 질문, 유아 말투 검증 노드, 6가지 기준 평가(실제 그림은 테스트 전용) |
| [사고 보고 2026-12-15 Compose 기동 실패](docs/incidents/2026-12-15_compose_mysql_socket.md) | `.env` 줄 끝 주석이 MySQL 소켓 값이 된 원인·재현·재발 방지(사전 점검·compose.sh) |
| [사고 보고 2026-12-18 오후 egress 되돌림·수집 이미지](docs/incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) · [내 PC ↔ Cloud Run 차이 점검표](docs/templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md) | Cloud Run 예약 경로(`/healthz`)로 확인해 늘 되돌리던 원인, 수집 이미지에 빠진 라이브러리를 빌드 때 잡는 자기 점검, 운영 차이 14가지 |
| [데모 계정·Cloud Run 로그인](docs/DEMO_ACCOUNTS.md) | 2026-12-15: 팀원별 데모 계정(demo·demo1~3), Secret Manager 버전 고정, 인스턴스 경쟁 방지, 약한 비밀번호 예외·기한, 배포 뒤 로그인 확인 |
| [수집 데이터 활용(2026-12-20)](docs/CRAWLER_AUTOMATION.md#18-0550-까지-수집하기--모은-문장-쓰기--게시판-칸-통일2026-12-20) · [수집 문장 검토 시트](docs/templates/CURATION_REVIEW_SHEET.md) | 밤 36칸을 찾기 예산·후보 문장 선별로 채움, 모은 문장을 '오늘의 문장' 추천 후보로(원문 그대로·사람 검토), 두 게시판 '데이터 활용' 칸, error.png 결과 없음 해결 |
| [E2E 2차 조치 + '고른 이유' 말투(2026-12-22)](docs/E2E_ROUND2_FIXES.md) · [E2E 3차 점검표](docs/templates/E2E_ROUND3_CHECKLIST.md) · [청소년 선호 기록지](docs/templates/TONE_PREFERENCE_TEST_SHEET.md) | 원문은 그대로 두고 '이 문장을 고른 이유'만 가벼운 고민은 발랄(MZ)·무거운 맥락은 차분, E2E 2차 결함 14건(조언보다 위로·원문 대조 일치율·그림 대체 추측·시집 하위 문서 등) |
| [**E2E 3차 조치(2026-12-24)**](docs/E2E_ROUND3_FIXES.md) · [E2E 4차 점검표](docs/templates/E2E_ROUND4_CHECKLIST.md) · [위기 표현 검토 시트](docs/templates/CRISIS_EXPRESSION_REVIEW_SHEET.md) | 돌려 말한 위기 표현 두 겹 그물, 사람이 승인한 문장만 추천, AI 호출 한 번, 원문 대조 '확인 필요' 원인과 해결, `egress-cleanup` 안전장치 |
| [프로젝트 리더 가이드](docs/PROJECT_LEADER_GUIDE.md) · [문서 양식](docs/templates/) | 운영 방법·양식 |
| [최종 보고서](docs/FINAL_REPORT.md) | 문제 → 해결 → 결과 → 회고 |
| [실행 가이드](docs/RUN_GUIDE.md) | 로컬·Docker·GCP·MCP·테스트 |

## 사용 금지 기술

AWS · SQLAlchemy · SQLite · NoSQL · Gradio · Streamlit · Flask · Django · Triton · ONNX · TensorRT 를 쓰지 않습니다(간접 의존성 포함, [설계 설명서](docs/DESIGN.md) §3).

## 출시 전 남은 일

문구 100~150개 사람 검토·법무 확인, OpenAI·Kanana 연결 후 재평가, 공공 API 상세기능 경로 설정, 스테이징 배포·E2E. 자세한 목록은 [프로젝트 리더 가이드](docs/PROJECT_LEADER_GUIDE.md) §6.
