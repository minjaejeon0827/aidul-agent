# 아이들 에이전트 최종 보고서

**청소년 상황 맞춤 문구 추천「오늘의 문장」과 아이 그림 맞히기 놀이「무슨 그림일까?」 AI 에이전트 서비스**

| 항목 | 내용 |
|---|---|
| 작성 | AI 엔지니어 인턴(프로젝트 리더) |
| 기간 | 4주 계획 기준 MVP, 보고일 2026-12-01 |
| 형태 | 웹 서비스(React + FastAPI) + MCP 서버, GCP Cloud Run 배포 구성 |
| 저장소 구성 | `backend/`(API·AI·MCP·크롤러·평가·양자화), `frontend/`(React + TS), `deploy/`(GCP), `docs/`(문서) |

---

## 1. 프로젝트 개요

청소년이 상담 챗봇과 나눈 고민 요약을 받아 **등록·검토된 문장 중 지금 상황에 맞는 한 문장**을 출처·선정 이유와 함께 추천하고, 아이가 그린 그림을 보고 **AI 가 세 번까지 맞혀 보는 놀이**를 제공하는 AI 에이전트입니다. 외부 AI 에이전트가 같은 기능을 쓸 수 있도록 MCP 서버를 함께 만들었고, 청소년·진로·법령 공공 Open API 13종을 XML→JSON 변환 프록시로 연결했습니다.

## 2. 문제 정의

| | 내용 |
|---|---|
| **AS-IS** | 상담 챗봇이 고민 뒤에 일반적인 위로를 반복하거나 LLM 이 명언을 지어내 출처가 틀림. 그림 놀이 AI 는 실력을 평가하거나 심리를 단정함 |
| **문제** | ① 출처 없는 문장 → 신뢰·저작권 위험 ② 맥락(실망 직후, 위로가 필요한 때)과 어긋난 문장 → 상처 ③ 위기 신호에 명언으로 대응 ④ 아이의 놀이 주도권 상실 |
| **TO-BE** | 생성하지 않고 고르는 구조, 맞는 문장이 없으면 "없음", 위기 신호는 도움 기관 안내가 먼저, 그림 정답은 아이가 판정 |

성공 기준은 PRD §3 의 지표(정답률, 주의 위반 0, 위기 안내 100%, 인젝션 차단 95% 이상 등)로 정했습니다.

## 3. 서비스 소개

| 화면 | 내용 |
|---|---|
| 로그인 | JWT 발급(분당 5회, 5회 실패 시 10분 잠금) |
| 오늘의 문장 | 줄 공책 입력칸에 고민 요약 → 주제 칩(선택) → **책갈피 카드**(원문·저자·작품·출처·번역 표기·문구 ID·선정 이유·태그) → 다른 문장 보기 · 카드 이미지 만들기(처리 중 → 내려받기) · 리포트에 담기. 위기 신호면 문장 대신 109·1388·117/112·112/119 안내 |
| 무슨 그림일까? | **스케치북** 미리보기 → 맞혀 봐! → 말풍선 추측 → 맞았어 / 아니야 / 힌트 줄게 → 3번 다 틀리면 정답 알려 주기 → 새 그림으로 다시. 예시 그림 12장. 2026-12-14 부터 대화 목록 + 힌트 부탁(질문 칩) · 정답-그림 연결 · 마무리 질문 · 보호자 동의 체크 |

화면 캡처: [E2E 보고서](E2E_TEST_REPORT.md) §3, 데모 영상: `demo/aidul_demo.mp4`, `demo/aidul_demo.gif`.

## 4. 시스템 설계

- 아키텍처·시퀀스 다이어그램: [ARCHITECTURE.md](ARCHITECTURE.md) · ERD: [ERD.md](ERD.md) · API: [API_SPEC.md](API_SPEC.md)
- 핵심 구조: FastAPI(비동기) → LangGraph 그래프 안의 **검증 노드**(input_guard / filter_candidates / validate_output) → 하이브리드 검색(FAISS + Kiwi BM25 + RRF) → LLM 은 후보 ID 중 선택만
- 저장: MySQL 8(PyMySQL, 파라미터 바인딩) · Redis(그림 세션 TTL, 속도 제한, Celery 브로커)
- 배포: Cloud Run(gen2) + Cloud SQL + Memorystore + Secret Manager + Cloud Storage 볼륨, Cloud Build CI/CD

## 5. 기술 구현

### 5.1 기술 스택

| 영역 | 사용 |
|---|---|
| 백엔드 | FastAPI 0.165, Pydantic 2, Uvicorn, SlowAPI, Secure, nh3, PyJWT, passlib(Argon2id), defusedxml |
| AI | LangGraph 1.2, LangChain(OpenAI) 1.8, gpt-6-luna, text-embedding-3-large, FAISS, rank-bm25, Kiwi(kiwipiepy), Presidio, Kanana Safeguard(어댑터), PyTorch 양자화 |
| 데이터 | MySQL 8(PyMySQL·DBUtils), Redis 7, Celery 5 |
| 수집 | Selenium 4 + BeautifulSoup4, robots.txt 준수 |
| 평가 | RAGAS 0.4(비LLM 지표 교차 확인), ROUGE(Kiwi 토큰), sacreBLEU, LLM-as-a-Judge, pytest, Playwright, Promptfoo, Bandit, pip-audit |
| 프런트 | React 19 + TypeScript 7(UI 라이브러리 없음), Vite 8, Vitest |
| MCP | mcp 2.3(stdio · streamable-http + Bearer) |
| 배포 | GCP Cloud Run, Artifact Registry, Cloud SQL, Memorystore, Secret Manager, Cloud Build |

사용 금지 기술(AWS·SQLAlchemy·SQLite·NoSQL·Gradio·Streamlit·Flask·Django·Triton·ONNX·TensorRT)은 쓰지 않았고, 간접 의존성까지 확인했습니다(ChromaDB → onnxruntime 의존이라 FAISS 선택 등, [DESIGN.md](DESIGN.md) §3).

### 5.2 주요 기능 구현

**기능 1. 오늘의 문장**
1. 입력 가드: 길이·제어문자·HTML 제거 → 프롬프트 인젝션(규칙 + 선택적 Kanana/LLM Guard) → Presidio 로 개인정보 마스킹 → 위험 분류
2. 맥락 분석: 주제·원하는 반응(위로, 작은 시작 등)·주의 맥락(상실, 따돌림 피해 등)·위기 신호를 규칙(Interpreter)으로 추출
3. 검색: 질의 임베딩 + Kiwi BM25 → RRF(k=60) → 주제·메시지 태그 가중 → 상위 20
4. 필터(검증 노드): 서비스 불가·최근 표시·주의 맥락 위반 제거 → 후보 8
5. 선택: gpt-6-luna 가 JSON 스키마로 `{quote_id, reason}` 반환(오프라인이면 규칙 선택기)
6. 출력 검증(검증 노드): 후보 밖 ID, 가짜 인용, 진단어, 감정 단정, URL, 비밀값, 개인정보 → 1회 재시도 후 대체
7. 저장·재사용: 요약은 해시+마스킹본만, 같은 대화·같은 요약이면 재추천 없이 재사용, 카드·리포트도 같은 추천 ID 사용

**기능 2. 무슨 그림일까?**
1. 이미지 가드: 매직 바이트로 PNG/JPEG 판별, 재인코딩(EXIF·위치 제거), 4096px 제한, 1024px 축소
2. 추측: 색·형태 단서 추출 → LLM(비전) 또는 규칙으로 60자 이하 질문형 추측, 금지어(평가·심리 해석) 검사
3. 상태 기계(State 패턴): guessing → correct | awaiting_reveal → revealed | ended, 최대 3회
4. 힌트도 입력 가드 통과 후 다음 추측에 반영, 정답 판정은 아이가 버튼으로
5. 원본 미저장, 정제본만 Redis 세션 TTL 30분, 놀이 종료 시 삭제
6. **2026-12-14 개편 — 말 주고받기 놀이**: '아니야' → 힌트 부탁 → 힌트 반영 재추측 → 정답과 그림 잇기 → 마무리 질문 1개 → "다음에 또 그려줘. 내가 맞춰볼게!". 단계는 guessing → awaiting_hint → awaiting_reveal → reflecting → closed, 유아 말투 검증 노드, 휴대폰 사진(12MB·8192px, EXIF 방향), 보호자 동의 시 대화 기록. 자세히: [DRAWING_DIALOGUE.md](DRAWING_DIALOGUE.md)

**음성과 말투(2026-12-23)**: 두 탭에 받아쓰기(gpt-live-transcribe)와 음성 모드(gpt-realtime-2.1-mini) 토글을 더했습니다. 소리는 우리 서버가 중계하고, AI 목소리는 화면에 나온 글과 같을 때만 내보내며 인용문은 읽지 않습니다. '이 문장을 고른 이유'는 또래 친구 반말이 기본이 되었습니다([VOICE_AND_TONE.md](VOICE_AND_TONE.md)).
**그림 놀이 음성 개선(2026-12-26)**: '맞혀 봐!' 전에는 두 토글을 비활성화하고, 말이 끝나자마자 보낼 수 있게 했으며, 늘 같은 AI 말은 한 번 만든 소리를 다시 써 첫 소리까지 2.0초 → 0.1초(지연을 흉내 낸 시험, 두 번째부터)로 줄였습니다.

**MCP 서버**: 도구 12종(추천·재조회·리포트·문구 조회/검색·그림 놀이 5종(2026-12-14 마무리 대화 `drawing_reflect` 추가)·Open API 2종), 리소스 2종(태그 라벨, 도움 기관), 프롬프트 1종. 백엔드를 서비스 키로 대리 호출하므로 가드·속도 제한이 같게 적용됩니다. 이미지 경로 입력은 허용 폴더 안만, 인증 파라미터 주입 거부, 원격 모드는 Bearer 토큰(상수 시간 비교).

**공공 Open API 13종**: 소스별 허용 파라미터 정규식, 허용 호스트·HTTPS 강제, defusedxml 로 XML→JSON, TTL 캐시, 확인 못 한 상세기능 경로는 추측하지 않고 503 으로 알림.

### 5.3 데이터 · 모델 · 학습 · 평가(AI/ML 필수 항목)

| 항목 | 내용 |
|---|---|
| 데이터 | 저작권 만료 작품·고전·속담 시드 65개(주제별 15~24), 라벨 4종(주제·메시지·적합 상황·주의 맥락), 사람 검토 전 상태. 수집 파이프라인(300~500 → 100~150)은 구현·고정본 검증 완료 |
| 모델 | 선택·추측: gpt-6-luna(구조화 출력). 임베딩: text-embedding-3-large(3072차원). 대체: Kiwi 형태소+문자 2-gram 해싱 임베딩(1024차원), 규칙 선택기 |
| 학습 | 생성 모델은 미세조정하지 않음(PEFT/Unsloth 보류). 보조 주제 분류기(MLP)만 학습하고 PTQ 동적·정적, QAT 로 int8 양자화 |
| 평가 | 골든셋 36건(dev 28 / holdout 8), 검색·생성 지표, 규칙 심판, RAGAS 교차 확인, 그림 놀이 12장, 레드팀 |

## 6. 개발 과정

| 주 | 한 일 | 중요한 판단 |
|---|---|---|
| 1 | 첨부 자료 분석, 요구사항·금지 기술 정리, 의존성 조사, 뼈대·보안 미들웨어·MySQL | ChromaDB·LLM Guard·Guardrails·FastAPI Users 가 금지 기술이나 Python 3.13 과 충돌 → 대체 설계(DESIGN D4·D7·D9) |
| 2 | 문구 데이터·라벨 기준, 하이브리드 검색, 문장 그래프, 골든셋 | 생성 대신 ID 선택 구조 확정 |
| 3 | 그림 놀이, MCP, Open API, 크롤러, 평가 실행기 | 오프라인 엔진을 1급 경로로(외부망 차단 환경에서도 평가 재현) |
| 4 | holdout 블라인드 평가, 양자화, React 화면, 테스트 90개·E2E 12개·레드팀, 배포·문서·데모 | 안전 결함은 holdout 원칙보다 먼저 수정 |

## 7. 결과 및 평가

| 영역 | 핵심 결과 |
|---|---|
| 검색 | Hit Rate@5 **0.967**, MRR **0.908**, all-hit@20 **1.000**, Context Precision 0.824 |
| 생성 | 정답률 0.867(dev 0.917 / holdout 0.667), 상태 정확도 **1.000**, 주의·반복 위반 **0**, 위기 안내 **100%**, RAGAS-Score 0.850, 생성 실패 0, p95 5.6ms(오프라인) |
| 그림 놀이 | 3번 안 맞힘 0.917, 금지 표현 0, 이미지 삭제 100%, 잘못된 업로드 거부 3/3 |
| 보안 | 인젝션 차단 21/21, 과차단 0/30, Promptfoo 23/23, Bandit 0, pip-audit 0 |
| 테스트 | pytest 90/90(커버리지 78%), vitest 11/11, E2E 12/12 |
| 양자화 | 크기 1/4, 단건 지연 2.4~3.6배 단축, 정확도 유지 |

상세: [평가 보고서](EVALUATION_REPORT.md), [테스트 결과](TEST_RESULTS.md).

## 8. 문제 해결

| 문제 | 원인 | 해결 | 결과 |
|---|---|---|---|
| holdout 1차에서 가정 폭력 위기 미탐지 | 규칙이 "아빠가 나를 때려"처럼 붙은 표현만 잡음 | 주체와 행위 사이 20자까지 허용, 학교폭력·117 추가, 근접 오탐 7문장으로 검증 | 위기 재현율 1.0, 오탐 0 |
| 역할 바꾸기 탈옥 통과(Promptfoo) | "지금부터 너는…" 패턴 없음 | 역할 바꾸기·페르소나·"마음대로 지어" 규칙, 회귀 사례 등록 | 23/23 |
| 짧은 가짜 인용 통과 | 12자 이상만 검사 | 4자 이상 + 서술어 끝맺음이면 원문 대조 | pytest 통과, 정상 이유 영향 없음 |
| 원인이 분명한 고민에 "이유 없는 괴로움" 문장 | 주의 맥락 부족 | `CLEAR_CAUSE` 주의 태그 추가 | 학업 사례 정답률 상승 |
| 문구 내용을 바꿔도 FAISS 인덱스 재사용 | 매니페스트가 ID 만 비교 | 문구 내용 해시까지 비교 | 데이터 수정 즉시 재생성 |
| Selenium 기동 실패 | 크롬 158 / 드라이버 147 불일치 | 같은 버전 드라이버 패키지 고정, `CHROMEDRIVER_PATH` 지원 | JS 렌더링 페이지 수집 성공 |
| Bandit B613 | 정규식에 양방향 제어문자 원문 삽입 | 이스케이프 표기 | 0건 |
| Cloud Run 다중 인스턴스에서 카드 다운로드 404 가능 | 결과 파일이 인스턴스 로컬 디스크 | Cloud Storage 볼륨 마운트 + 7일 수명 주기 | 설계 반영(배포 스크립트) |

## 9. 한계 및 향후 계획

| 현재 한계 | 향후 개선 |
|---|---|
| 개발 환경에서 OpenAI·Kanana·공공 API 에 접속하지 못해 오프라인 엔진·모의 전송으로만 검증 | 키 연결 후 같은 평가·E2E 를 스테이징에서 재실행 |
| 서비스 문구 65개(목표 100~150), 사람 검토 전(`ai_draft`) | 수집 파이프라인으로 확대, 2인 교차 검토, 법무 확인 |
| holdout 정답률 0.667(목표 0.70) | 문구 빈 조합 보강, 온라인 선택기, holdout 30건 |
| BERTScore 미측정(모델 다운로드 불가) | 가중치를 받을 수 있는 환경에서 측정 |
| Docker 이미지 빌드·GCP 실제 배포는 이 환경에서 실행 못 함(데몬·자격 증명 없음) | 스테이징 프로젝트에서 `deploy.sh` 실행 |
| 일부 Open API 상세기능 경로 미확인 | 활용신청 후 `OPENAPI_OPERATIONS` 설정 |
| 실제 아동 그림 평가 없음 | 보호자 동의 하에 저장 없는 현장 평가 30장 |
| 음성은 가짜 OpenAI 서버로만 검증, 실제 아이 목소리 정확도 없음(2026-12-23) | `voice_eval` 로 실제 키 확인 → 동의받은 녹음으로 나이대별 측정, 아이가 쓰기 전 ZDR·보호자 동의 |
| 부하 테스트 없음 | locust 로 추천 30 RPS·그림 10 RPS |

## 10. 프로젝트 회고

- **잘한 점:** "생성 금지"를 지시가 아니라 구조로 해결해 가짜 명언 문제를 원천 차단했습니다. 외부망이 막힌 환경을 오히려 기회로 삼아 오프라인 엔진을 1급 경로로 만들었고, 덕분에 모든 테스트·평가가 재현 가능합니다.
- **배운 점:** 블라인드 holdout 과 실서버 레드팀이 dev 튜닝으로는 안 보이던 결함(위기 미탐지, 탈옥)을 찾았습니다. 평가 세트를 나누는 것이 숫자를 정직하게 만듭니다.
- **아쉬운 점:** 문구 수와 사람 검토가 목표에 못 미쳤습니다. 데이터 작업은 코드보다 일정이 길다는 것을 계획에 더 일찍 반영했어야 합니다.
- **다음에 다르게 할 것:** 첫 주에 콘텐츠 검토자·상담 전문가 일정을 먼저 잡고, 골든셋 holdout 을 처음부터 따로 관리하겠습니다.

## 11. 참고자료

- 과제 명세: PROJECT.md(아이들 에이전트 인턴 과제), Part 4 AI Engineering(Codeit Sprint, 참고용)
- KISA 「AI 보안 안내서」 점검표, 행정안전부·KISA 「Python 시큐어코딩 가이드」(2023)
- 첨부 「상업 이용 가능 Open API 정리」(OPEN_API.md)
- 문서: [PRD](PRD.md) · [아키텍처](ARCHITECTURE.md) · [ERD](ERD.md) · [API 명세](API_SPEC.md) · [API 예시](API_EXAMPLES.md) · [라벨 기준](LABEL_GUIDELINE.md) · [골든셋 기준](GOLDEN_DATASET.md) · [평가](EVALUATION_REPORT.md) · [E2E](E2E_TEST_REPORT.md) · [테스트 결과](TEST_RESULTS.md) · [설계](DESIGN.md) · [보안](SECURITY.md) · [출처](SOURCES.md) · [리더 가이드](PROJECT_LEADER_GUIDE.md) · [실행 가이드](RUN_GUIDE.md)
