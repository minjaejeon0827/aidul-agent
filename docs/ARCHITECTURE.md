# 아키텍처와 시퀀스 다이어그램

## 0. 어디부터 보나 — 읽는 순서와 고칠 곳(2026-12-23)

문서가 길어 처음부터 읽을 필요가 없습니다. 아래에서 하려는 일을 찾아 그 줄만 따라가세요.

| 하려는 일 | 그림 | 코드 | 시험 |
|---|---|---|---|
| 처음 왔다 — 전체를 5분에 | §1 → §2 → §3.1 | `backend/app/main.py` · `services/container.py` | `python -m pytest -q tests/test_quote_flow.py` |
| 위기 표현 더하기·빼기 | **§10.2** | `app/rag/crisis.py` | `tests/test_e2e_round3_fixes.py` · `evaluation.crisis_eval` |
| '고른 이유' 말투·유행어 바꾸기 | §2 | `app/llm/tone.py` · `app/llm/base.py` 규칙 6 | `tests/test_reason_tone.py` · `evaluation.tone_eval` |
| 받아쓰기·음성 모드 고치기 | **§9** · 그림 놀이는 **§11** | `app/voice/` · `frontend/src/voice/` | `tests/test_voice.py` · `tests/test_drawing_voice.py` · `npm test` |
| 그림 놀이 단계·말 바꾸기 | §3.3 · [DRAWING_DIALOGUE](DRAWING_DIALOGUE.md) | `services/drawing_state.py` · `graphs/drawing_graph.py` | `tests/test_drawing_dialogue.py` |
| 원문 대조할 쪽 정하기 | **§10.4** | `data/quotes/verify_pages.json` | `tests/test_e2e_round3_fixes.py` |
| 추천 문장 후보 늘리기·빼기 | §7 | `crawler/curation/` · `db/quote_pool.py` | `tests/test_curation.py` · `tests/test_quote_pool.py` |
| 새 공공 데이터 붙이기 | §6 | `app/openapi_clients/` · `app/public_data/` | `tests/test_public_data.py` |
| 배포가 실패함 | §4.5 → §4.8 | `deploy/gcp/deploy.sh` | `tests/test_deploy_gcp.py` |
| 표를 하나 더하기 | [ERD](ERD.md) '표 묶음 지도' | `app/db/schema.sql` · `app/db/store.py` | `tests/test_mysql_integration.py` |

**요청 하나가 지나는 층은 다섯 개뿐입니다.** 새 기능도 이 순서를 지키면 어디에 무엇이 있는지 모두가 압니다.

```mermaid
flowchart LR
  UI["화면<br/>pages · components · voice"] --> RT["라우터<br/>인증 · 속도 제한 · 형식"]
  RT --> SV["서비스(Facade)<br/>순서 · 한도 · 저장"]
  SV --> GR["LangGraph<br/>판단 · 검증 노드"]
  GR --> AD["전략·어댑터<br/>LLM · 검색 · 음성 · Open API"]
  SV --> DB[("MySQL · Redis")]
```

| 층 | 하는 일 | 하지 않는 일 |
|---|---|---|
| 라우터 | 누구인지, 너무 많이 부르는지, 형식이 맞는지 | 판단·SQL·외부 호출 |
| 서비스 | 한 요청의 순서, 여러 사용자를 위한 잠금·한도, 저장 | 프롬프트·화면 글 |
| LangGraph | 무엇을 할지 정하고 **결과를 검증** | SQL·HTTP |
| 전략·어댑터 | 바깥(OpenAI 등)과 말하는 법, 장애 때 대신할 것 | 업무 규칙 |

## 1. 전체 구성

```mermaid
flowchart LR
  subgraph Client["사용자"]
    B["브라우저<br/>React + TypeScript"]
    M["MCP 클라이언트<br/>(Claude Desktop 등)"]
  end
  subgraph Run["Cloud Run (asia-northeast3)"]
    API["FastAPI<br/>미들웨어: RequestID · TrustedHost · CORS · 본문 크기 · 보안 헤더 · SlowAPI"]
    QG["LangGraph<br/>오늘의 문장 그래프"]
    DG["LangGraph<br/>그림 추측 그래프"]
    GD["가드 체인<br/>입력검증 → 인젝션 → PII(Presidio) → 위험(Kanana)"]
    RAG["하이브리드 검색<br/>FAISS + BM25(Kiwi) + RRF"]
    JOB["작업 실행기<br/>Celery 또는 BackgroundTasks"]
    OA["Open API 관문·프록시<br/>XML→JSON · 캐시 · 호출 기록 · 중복 검사 저장"]
    VO["음성 서비스(§9)<br/>받아쓰기 중계 · 낭독 일치 검사"]
  end
  MCPS["MCP 서버<br/>stdio / streamable-http"]
  SQL[("Cloud SQL<br/>MySQL 8")]
  R[("Memorystore<br/>Redis")]
  GCS[("Cloud Storage<br/>카드 결과")]
  LLM["OpenAI gpt-6-luna<br/>text-embedding-3-large"]
  RTM["OpenAI Realtime<br/>gpt-live-transcribe<br/>gpt-realtime-2.1-mini"]
  KS["Kanana Safeguard<br/>(vLLM, 선택)"]
  GOV["공공 Open API 18종"]
  CSCH["Cloud Scheduler<br/>00:00~05:50 10분마다(KST)"]
  CJOB["Cloud Run Job<br/>웹크롤러 자동 수집<br/>Selenium·BS4(§5)"]
  PUB["공개 출처<br/>위키문헌(한국어·중국어)·구텐베르크"]

  B -->|HTTPS · JWT| API
  B <-->|"말소리 · WebSocket"| VO
  API --> VO <-->|키 있을 때| RTM
  M --> MCPS -->|X-API-Key| API
  API --> GD
  API --> QG & DG
  QG --> GD & RAG
  QG & DG -.->|키 있을 때| LLM
  GD -.->|설정 시| KS
  API --> JOB --> GCS
  API --> OA --> GOV
  API --> SQL
  API --> R
  JOB --> SQL
  CSCH -->|OAuth · run.invoker| CJOB
  CJOB -->|robots.txt 준수 · 3초 간격| PUB
  CJOB -->|quote_candidates · quote_source_checks · crawl_runs| SQL
```

웹크롤러는 운영(GCP)에서 웹 서비스와 **다른 컨테이너(Cloud Run Job)** 로 돌아 사용자 요청과 CPU·메모리를 나눠 쓰지 않습니다. 로컬 PC·단일 서버에서는 FastAPI 안의 자동 수집 스케줄러가 같은 일을 합니다(§5).

핵심 원칙은 세 가지입니다.

1. **생성하지 않고 고른다.** LLM은 검색된 후보 ID 목록 안에서 하나를 고르고 이유만 씁니다. 응답의 문장 본문은 항상 DB 원문에서 가져옵니다.
2. **검증 노드를 그래프 안에 둔다.** 입력 가드와 출력 검증이 LangGraph 노드라서 웹·MCP 등 어느 경로로 들어와도 같은 검사를 거칩니다.
3. **LLM이 없어도 돈다.** 키가 없거나 외부 호출이 실패하면 오프라인 규칙 엔진과 해싱 임베딩으로 자동 전환됩니다(Strategy 패턴).

## 2. 오늘의 문장 — LangGraph 노드

```mermaid
flowchart TD
  S((START)) --> IG[input_guard<br/>검증 노드]
  IG -->|blocked| BR[blocked_response]
  IG -->|safety| SR[safety_response<br/>109·1388·117 안내]
  IG -->|continue| AC["analyze_context<br/>주제·원하는 반응·주의 맥락·위기<br/>+ 고른 이유 말투·연출 결정<br/>(친구 반말 — 발랄 4가지·차분)"]
  AC -->|safety| SR
  AC -->|continue| RT[retrieve<br/>FAISS + BM25 + RRF]
  RT --> FC[filter_candidates<br/>검증 노드: 서비스 불가·주의 맥락 제외<br/>이번에 본 문장은 seen 표시]
  FC -->|후보 없음/범위 밖| NR[no_result]
  FC -->|"select(본 문장은 seen 표시)"| SQ["select_quote<br/>LLM 또는 규칙 엔진<br/>위험 신호 + ID + 말투에 맞춘 이유<br/>(추천 한 번에 AI 호출 한 번)"]
  SQ --> VO["validate_output<br/>검증 노드: <b>위험 신호 먼저</b> → ID 범위·가짜 인용·진단어·PII·URL<br/>→ 말투: 존댓말·훈계·결과 장담·유행어 수·비속어·이모지 수·원문 비틀기"]
  VO -->|retry 1회| SQ
  VO -->|done| E((END))
  VO -->|safety| SR
  VO -->|no_result| NR
  BR & SR & NR --> E
```

## 3. 시퀀스 다이어그램

### 3.1 문장 추천

```mermaid
sequenceDiagram
  autonumber
  actor U as 사용자(교사·청소년)
  participant W as React 화면
  participant A as FastAPI
  participant G as 가드 체인
  participant Q as 문장 그래프
  participant R as 하이브리드 검색
  participant L as LLM(gpt-6-luna)
  participant D as MySQL

  U->>W: 고민 요약 입력, [문장 추천받기]
  W->>A: POST /api/v1/quotes/recommend (Bearer JWT, recent_quote_ids)
  A->>A: 인증 · 속도 제한(30/분) · 본문 크기 확인
  A->>D: conversation_id + 요약 해시로 기존 추천 조회
  alt 같은 대화·같은 요약
    D-->>A: 저장된 추천
    A-->>W: 200 (reused=true, 재추천 없음)
  else 새 요청
    A->>Q: ainvoke(summary, recent_ids, topic_tags)
    Q->>G: 입력검증 → 인젝션 → PII 마스킹 → 위험 분류
    alt 인젝션
      G-->>Q: blocked
      Q-->>A: status=blocked
    else 위기 신호
      G-->>Q: safety
      Q-->>A: status=no_result + 도움 기관
    else 통과(마스킹된 요약)
      Q->>R: 질의 임베딩(스레드 — 다른 사용자가 멈추지 않음, 같은 고민은 재사용) + BM25 → RRF → 태그 가중
      R-->>Q: 상위 20개
      Q->>Q: 필터(주의 맥락) → 새 후보 8개 + 이번에 본 문장 최대 3개(seen)
      Q->>Q: 고른 이유 말투·연출 결정(코드 — 기본 발랄, 놀림·상실·가족 갈등·위로만 원함 등은 차분)
      Q->>L: 후보 ID·태그 + 말투·연출, JSON 스키마로 1개 선택+이유
      L-->>Q: {risk, quote_id, reason}
      opt risk 가 none 이 아님(규칙이 놓친 위기 표현)
        Q-->>A: status=no_result + 도움 기관(문장을 골랐더라도)
      end
      Q->>Q: 출력 검증(ID ∈ 후보, 가짜 인용·진단어 없음) → 말투 검증
      opt 말투·정책 위반
        Q->>Q: 규칙 엔진으로 1번 더 → 그래도 위반이면 말투 정책의 대체 문장
      end
      Q-->>A: status=ok, quote_id, reason, reason_tone
    end
    A->>D: 추천 저장(요약은 해시+마스킹본만)
    A-->>W: 200 RecommendResponse
  end
  W-->>U: 책갈피 카드(원문 그대로·저자·작품·출처·이유, 말투 표시)
```

> 2026-12-22: 화면의 원문 문장은 말투와 상관없이 저장 원문입니다. 말투가 바뀌는 것은 AI 가 쓰는 '이 문장을 고른 이유'뿐입니다(D34).
> 2026-12-23: 두 말투 모두 또래 친구 반말로 바꾸고 발랄을 기본으로 했습니다(D38). 음성 모드면 이 응답의 `speech_ticket` 으로 이유만 읽습니다(§9).
> '다른 문장 보기'가 결과 없음이면 화면은 보던 카드를 그대로 두고 안내만 보여 줍니다(§8.2).

### 3.2 카드 이미지(비동기 작업)

```mermaid
sequenceDiagram
  autonumber
  participant W as React 화면
  participant A as FastAPI
  participant J as 작업 실행기(Celery/BackgroundTasks)
  participant D as MySQL
  participant S as 결과 저장소(GCS 마운트)

  W->>A: POST /api/v1/jobs/card {recommendation_id}
  A->>D: 작업 생성(queued)
  A-->>W: 202 {job_id, message:"카드를 만들고 있어요", status_url}
  A->>J: RenderCardJob 실행(Command)
  J->>D: 저장된 추천 조회(재추천 없음)
  J->>S: PNG 저장
  J->>D: status=done, result_path
  loop 0.7초마다
    W->>A: GET /api/v1/jobs/{job_id}
    A-->>W: progress / done + download_url
  end
  W->>A: GET /api/v1/jobs/{job_id}/download (인증 필요)
  A-->>W: image/png
```

### 3.3 무슨 그림일까? — 말 주고받기 놀이(2026-12-14 개편)

추측 → (아니야) 힌트 부탁 → 힌트 반영 재추측 → (맞았어·정답 알려 주기) 정답과 그림 잇기 → 마무리 질문 1개 → "다음에 또 그려줘. 내가 맞춰볼게!" 순서입니다. 단계(상태 기계)·대화 그래프(검증 노드)·말투 기준·평가 방법은 [무슨 그림일까? 대화 설계·평가](DRAWING_DIALOGUE.md)에 있습니다.

```mermaid
sequenceDiagram
  autonumber
  actor C as 아이(+보호자)
  participant W as React 화면
  participant A as FastAPI(DrawingService)
  participant I as 이미지 가드
  participant G as 대화 그래프(LangGraph)
  participant L as 비전 LLM(동시 호출 제한)
  participant R as Redis 세션(TTL 30분)
  participant D as MySQL

  C->>W: 그림 선택(미리보기), 보호자 동의(선택)
  W->>A: POST /api/v1/drawing/sessions (multipart image, consent_dialogue)
  A->>I: 형식·매직 바이트·크기(12MB·8192px), EXIF 방향 바로 세움, 재인코딩(메타데이터 제거), 1024px JPEG
  A->>G: intent=guess(1번째)
  G->>L: 그림 + 대화 규칙(유아 말투 · 보이는 단서 · 글씨 읽지 않기)
  L-->>G: guess, subject, clues, observations
  G->>G: validate_guess(말투·보이는 단서·반복·평가어)
  A->>R: 세션 저장(소유자 해시 · 대화 기록 · JPEG)
  A-->>W: "와, 뭘 그린 걸까? 내가 한번 맞춰볼게. …일까?" + allowed_actions
  alt 아니야
    W->>A: feedback=wrong
    A-->>W: "아니라구? 음~ 그럼 힌트를 좀 줄래?" (awaiting_hint, LLM 호출 없음)
    C->>W: 힌트(누가 나와? / 어디야? / 뭐 하고 있어?) 또는 [힌트 없이 다시 맞혀 봐]
    W->>A: feedback=hint(hint_text) 또는 retry
    A->>G: guard_input(인젝션·PII·위험) → generate_guess(이전 추측·힌트·처음 본 것)
    A-->>W: "아~ 그렇구나! …일까?" (3번째도 틀리면 awaiting_reveal → 정답 요청)
  else 맞았어 / 정답 알려 주기
    W->>A: feedback=correct 또는 POST /reveal
    A->>G: connect_answer(정답 + 처음 본 것 + 그림) → validate_connection
    A->>R: 그림 즉시 삭제(drop_image)
    A-->>W: "아~ ○○를 그린 거였구나! 네 말을 듣고 보니 여기 △△도 있고, □□도 있네!" + 마무리 질문
    C->>W: 대답 또는 [다음에 말할래]
    W->>A: POST /reflect
    A->>G: guard_input → reflect_answer → validate_reflection(해석·평가 금지)
    A-->>W: "…구나! 다음에 또 그려줘. 내가 맞춰볼게!" (closed)
    A->>R: 세션 삭제
  end
  A->>D: drawing_sessions · drawing_dialogues(요약), drawing_turns(동의 시 글자, 아니면 길이·형태소 수만)
  Note over A,R: 같은 세션 요청은 Redis 잠금(SET NX PX)으로 하나씩만(겹치면 409 SESSION_BUSY). 남의 세션은 404.
  Note over A,L: LLM 동시 호출은 인스턴스당 8개. 3초 안에 자리가 없으면 규칙 엔진이 바로 대답(Bulkhead).
  C->>W: 새 그림 선택
  W->>A: 이전 세션 end, 새 세션 생성(기록 초기화)
```

<details>
<summary>개편 전 흐름(2026-12-13 까지, 기록용 — 지금은 위 흐름으로 동작)</summary>

```mermaid
sequenceDiagram
  autonumber
  actor C as 아이(+보호자)
  participant W as React 화면
  participant A as FastAPI
  participant I as 이미지 가드
  participant G as 그림 그래프
  participant L as LLM 비전 / 오프라인 특징
  participant R as Redis 세션(TTL 30분)

  C->>W: 그림 선택(미리보기)
  W->>A: POST /api/v1/drawing/sessions (multipart image)
  A->>I: 크기·매직 바이트·해상도 확인, 재인코딩(메타데이터 제거), 1024px 축소
  I-->>A: 정제 PNG(메모리)
  A->>G: 1번째 추측
  G->>L: 그림 + "짧은 질문형 추측, 평가·해석 금지"
  L-->>G: guess, clues
  G->>G: validate_guess(길이·금지어·중복)
  A->>R: 세션 저장(추측 기록 + 정제 PNG, TTL 30분)
  A-->>W: {session_id, round:1, message, image_stored:false}
  Note over A,R: 원본 파일은 저장하지 않음. 다음 추측에 필요한 정제 PNG 만 Redis 에 TTL 로 두고,<br/>놀이가 끝나면(맞음·공개·종료) 즉시 지움. 디스크·DB·로그에는 남기지 않음
  alt 맞았어
    C->>W: [맞았어]
    W->>A: feedback=correct
    A-->>W: status=correct (아이가 판정)
  else 아니야(3번째가 아니면)
    W->>A: feedback=wrong
    A->>G: 다음 추측(이전 추측 제외)
  else 힌트 줄게
    W->>A: feedback=hint, hint_text
    A->>G: guard_hint(인젝션·PII·위험) → 힌트 반영 추측
  end
  opt 3번 모두 틀림
    A-->>W: status=awaiting_reveal
    C->>W: 정답 입력
    W->>A: POST /reveal
    A-->>W: status=revealed, 감사 인사
  end
  C->>W: 새 그림 선택
  W->>A: 이전 세션 end, 새 세션 생성(기록 초기화)
```

</details>

### 3.4 MCP 도구 호출

```mermaid
sequenceDiagram
  autonumber
  participant H as MCP 호스트(LLM 에이전트)
  participant M as 아이들 MCP 서버
  participant A as FastAPI 백엔드

  H->>M: initialize / tools/list
  M-->>H: 도구 12종 + instructions(생성 금지·위기 우선·그림 놀이 allowed_actions 따르기)
  H->>M: tools/call recommend_quote {summary, recent_quote_ids}
  M->>M: 입력 형식 검증(ID 정규식·길이)
  M->>A: POST /api/v1/quotes/recommend (X-API-Key, X-Request-ID)
  A-->>M: RecommendResponse(가드·그래프 동일 적용)
  M-->>H: structured result
  Note over M,A: 5xx·네트워크 오류는 지수 백오프 재시도, 4xx 는 친절한 ToolError 로 변환
```

### 3.5 로그인·데모 계정(2026-12-15)

팀원마다 데모 계정(demo·demo1~3)을 주고, 계정 원본은 설정(로컬 `.env`, 운영 Secret Manager)에 둡니다. 서버가 켜질 때 `users` 에 맞추며, 여러 인스턴스·배포 중 옛 리비전이 서로 덮어쓰지 않도록 MySQL `GET_LOCK` 안에서 더 새 세대(시크릿 버전 번호)만 반영합니다. 계정을 넣고 바꾸는 순서는 [데모 계정 문서 §3.1](DEMO_ACCOUNTS.md#31-시퀀스--계정-넣기바꾸기운영)에 있습니다.

```mermaid
sequenceDiagram
  autonumber
  actor T as 팀원(demo2)
  participant G as Google 프런트엔드
  participant A as FastAPI(아무 인스턴스)
  participant L as SlowAPI(Redis)
  participant DB as MySQL users

  T->>G: https://…run.app 로그인(demo2 / 0000)
  G->>A: X-Forwarded-For: <사용자가 보낸 값>, <실제 접속 IP>
  A->>L: 키 = ip:<맨 오른쪽 실제 IP>(TRUSTED_PROXY_HOPS=1), 운영 10/분
  A->>DB: get_user(demo2)
  alt 잠김(5번 실패 → 10분)
    A-->>T: 423 "잠시 잠겼어요"(demo1·demo3 는 영향 없음)
  else 비밀번호 틀림·꺼진 계정
    A->>DB: 실패 +1
    A-->>T: 401
  else 맞음 + 데모 사용 기한 지남
    A-->>T: 403 "데모 계정 사용 기간이 끝났어요"
  else 맞음
    A->>DB: 실패 0
    A-->>T: JWT(60분) — 화면이 /auth/me 로 확인
  end
  Note over A: 로그: 결과·데모 아이디·IP 해시 8자만(비밀번호·토큰 없음)
```

**운영 정보 탭 권한(2026-12-15 오후).** 운영 모드에서 「연동 상태」·「웹크롤러」·「공공 데이터」 탭은 `OPS_USERNAMES` 계정에만 열립니다. 위험한 것은 '데모 계정'이 아니라 '짐작하기 쉬운 비밀번호'이므로, 0000 계정에는 주지 않고 강한 비밀번호 전용 계정(`ops`, 데모 사용 기한 함께 적용)으로만 줍니다. 서버는 켜질 때 '약한 비밀번호 + 운영 탭'만 오류 로그로 알리고, 사전 점검(D04)·`deploy.sh demo-accounts` 도 같은 기준으로 경고합니다.

## 4. 배포 구성(GCP)

| 구성 요소 | GCP 서비스 | 설정 |
|---|---|---|
| API + 정적 화면 | Cloud Run (gen2) | 동시성 40, CPU 항상 할당, **시작 CPU 부스트**(12-16 저녁). **배포 프로필**(2026-12-15 저녁): `demo`(처음 배포 기본) 0~3대 · 1 vCPU · **3 GiB**(12-17, 같은 컨테이너 Celery 워커 포함) · **웹 워커 1개** — 요청이 없으면 0대 / `prod` 1~10대 · 2 vCPU · **4 GiB · 웹 워커 2개**(12-16 저녁, 워커 1개 ≈ 1.1 GiB). 서비스 환경 변수 `DEPLOY_PROFILE`·`UVICORN_WORKERS` 에 기록해 다시 배포해도 유지, `deploy.sh scale` 로 크기만 변경(§4.5). 시작 프로그램 `scripts/serve.py`(§4.6) |
| 카드 작업 실행기(2026-12-17) | 같은 컨테이너의 Celery 워커 + Memorystore(브로커 DB 1) | `JOB_RUNNER=auto` · `RUN_CELERY_WORKER=true` · 스레드 풀 동시 2개 · 인스턴스마다 다른 워커 이름. 워커가 없으면 FastAPI BackgroundTasks 로 자동 전환(AdaptiveJobRunner) — 서비스는 멈추지 않음(§4.6) |
| MCP 점검(2026-12-17) | 같은 컨테이너 | `MCP_CHECK=true` — 「연동 상태」 점검 때 MCP 서버를 stdio 로 잠깐 띄워 도구 목록 + `http://127.0.0.1:8080` 왕복. 서비스 키 = `API_KEYS` 시크릿(키 1개일 때). HTTP 모드(8765)는 운영에서 열지 않음 |
| 이미지 저장소 | Artifact Registry (asia-northeast3) | 커밋 SHA 태그 |
| DB | Cloud SQL for MySQL 8.0 | Cloud SQL 커넥터(유닉스 소켓·IAM 인증·암호화)로만 접속. 공개 IP 는 기본으로 붙지만 **허용 네트워크 0개**라 IP 로 직접 접속할 수 없음(2026-12-16 오후 바로잡음 — 예전 표의 '공개 IP 없이'는 틀린 설명, `doctor` 6/8 이 확인) |
| 세션·속도 제한 | Memorystore for Redis 7 | 서버리스 VPC 커넥터, private-ranges-only(고정 IP 를 켜면 all-traffic — §4.7) |
| 나가는 IP(2026-12-17 오후) | 전용 서브넷 + 서버리스 VPC 커넥터 `aidul-egress` + Cloud Router + Cloud NAT + 서울 고정 외부 IP | `deploy.sh egress` — 웹 서비스·수집 Job 의 **모든** 나가는 연결을 커넥터 → NAT(고정 IP)로. 기본(공유 IP 풀)은 공공데이터포털·KOSIS·생활법령·열린국회정보가 막아 시간 초과. **바꾸기 전·바꾼 뒤 `/health` 로** MySQL·Redis 확인, 실패하면 자동 되돌림(§4.7·§4.8 — `/healthz` 는 Cloud Run 예약 주소라 404) |
| 카드 결과 | Cloud Storage 볼륨 마운트 | 인스턴스 간 공유, 7일 수명 주기 삭제. 마운트 옵션 `uid=10001;gid=10001`(앱 실행 사용자 — 기본은 root 소유라 쓰기 불가, 12-16 저녁) |
| 비밀값 | Secret Manager | `--set-secrets` 로 주입, 이미지·저장소에 비밀값 없음. **값 끝 줄바꿈 없이**(`printf '%s'` — 12-17 오후, `deploy` 가 `API_KEYS` 끝 줄바꿈을 정리). 외부 키 **7개**(OpenAI·공공데이터·커리어넷·KOSIS + 12-17 생활법령·국립중앙도서관·열린국회정보)는 **값이 있을 때만** 연결, 자리표시(`unset`)는 빈 값(12-16 저녁, §4.5). **운영은 `backend/.env` 를 읽지 않음** — `.env` 의 키는 `deploy.sh keys`(값은 표준 입력으로만)로 옮김(12-17, §4.6) |
| 데모 계정(팀원 로그인, 2026-12-15) | Secret Manager `aidul-demo-accounts` | `--set-secrets` 로 **버전 번호 고정** 연결 + `DEMO_ACCOUNTS_VERSION`, 서버 시작 시 `users` 동기화, 운영 기본 사용 기한 30일, 배포 뒤 계정마다 로그인 확인([DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md)) |
| 확인 주소(2026-12-18 오후) | 앱 `/health`(= `/healthz` 와 같은 응답) | Cloud Run 공개 주소에서는 `/health` 만 — `/healthz` 처럼 z 로 끝나는 일부 경로는 Google 프런트엔드가 404 로 답하고 컨테이너에 닿지 않음. 컨테이너 안·내 PC·Compose 는 `/healthz` 그대로(§4.8) |
| 클라이언트 IP | Google 프런트엔드가 붙인 `X-Forwarded-For` 맨 오른쪽 | `TRUSTED_PROXY_HOPS=1`(로그인 속도 제한 키, 왼쪽 위조 값 무시), 로그인 10/분 |
| CI/CD | Cloud Build | 테스트 → Bandit·pip-audit → 빌드 → 배포 |
| 배포할 이미지(2026-12-15) | Artifact Registry | `deploy.sh build` 가 올린 이미지를 기록(`deploy/gcp/.last_image`) → `deploy` 가 존재 확인 뒤 그 이미지로(태그를 다시 계산하지 않음) |
| 빌드 업로드(2026-12-15) | Cloud Build 소스 업로드 | `.gcloudignore` — `.gitignore` + 비밀값·`.env` 백업·Redis 덤프(`*.rdb`)·실제 아이 그림·영상 제외 |
| 배포 전 리허설(2026-12-15) | 내 PC Docker Compose(운영 모드) | 같은 이미지·`ENV=production` + MySQL·Redis·Celery. `deploy/local/compose.sh up` = 사전 점검 → 기동 → 데모 계정 로그인 확인. 포트는 기본 127.0.0.1 |
| 배포 명령 실행 위치(2026-12-15 저녁) | 개발자 PC 의 bash(WSL Ubuntu·리눅스·맥) 또는 Cloud Shell | `deploy.sh` 는 bash 전용. 윈도 Google Cloud SDK Shell(cmd)·PowerShell 은 불가. WSL 에서는 Ubuntu 용 gcloud(`install-gcloud`, 공식 apt 저장소) — 윈도용(`/mnt/c/…`)이 잡히면 gcloud 를 부르기 전에 멈춤 |
| 접속 주소·허용 호스트(2026-12-15 저녁) | Cloud Run 기본 주소 `…run.app` | 서울 리전은 Cloud Run 도메인 매핑 미지원 → 직접 도메인은 외부 Application Load Balancer(서버리스 NEG) 또는 Firebase Hosting. `ALLOWED_HOSTS` 는 다시 배포해도 유지 + `CORS_ORIGINS` 의 직접 도메인 자동 포함 |
| 필수 API(2026-12-16) | Service Usage | `deploy.sh` 의 `REQUIRED_APIS` 12개(run·artifactregistry·cloudbuild·sqladmin·secretmanager·redis·vpcaccess·**compute·iam·cloudresourcemanager**·storage·logging(12-16 오후)) — `doctor` 가 켜짐/꺼짐을 보여 주고 `setup` 이 꺼진 것만 켬. 스크립트의 gcloud 는 질문하지 않음(`CLOUDSDK_CORE_DISABLE_PROMPTS=1`), 읽기 조회는 입력을 닫고 60초 제한(`gq`) |
| 이미지 빌드 계정(2026-12-16 오후) | Cloud Build + 서비스 계정 `aidul-build` | 계정을 지정하지 않으면 새 프로젝트의 Cloud Build 는 Compute Engine 기본 계정으로 빌드(2024년 변경) → 빌드 전용 계정으로 고정. 권한은 자원 단위 3개: 버킷 `PROJECT_ID-aidul-build`(소스 7일·로그 30일, 서울 리전) Storage Admin · 저장소 `aidul` Writer · Logs Writer. `deploy.sh build`·`crawler_job.sh build` 공통(§4.4) |
| 시작 실패 진단(2026-12-16 저녁) | Cloud Logging | `deploy` 가 실패하면 그 리비전 로그를 읽어(`gcloud logging read`) `deploy/gcp/run_logs.py` 가 시간 순서·키 가림·원인 안내로 요약. 같은 기능을 `deploy.sh logs` 로 언제든 |
| 웹크롤러 자동 수집 | Cloud Run Jobs + Cloud Scheduler | `*/10 0-5 * * *`(Asia/Seoul), 1 vCPU · 2 GiB, 작업 제한 900초(12-18), 재시도 0, 수집 전용 이미지(`Dockerfile.crawler`, 크롬 포함, **빌드 마지막에 `python -m crawler.image_check` — 빠진 모듈·라이브러리가 있으면 빌드 실패, 12-18 오후 §4.8**). **(12-17) `deploy.sh crawler` 한 줄**로 빌드 → Job → 스케줄 → 한 번 실행 → 웹 서비스에 `CRAWLER_JOB` 연결. 같은 Cloud SQL·버킷(uid 10001 마운트)에 저장 → 웹의 「웹크롤러」 탭·「연동 상태」가 읽음 |

스크립트: `deploy/gcp/deploy.sh`, 파이프라인: `deploy/gcp/cloudbuild.yaml`, 웹크롤러 Job: `deploy/gcp/crawler_job.sh`.

데모 계정: `deploy/gcp/deploy.sh demo-accounts`(넣기·바꾸기) · `demo-expiry`(기한) · `verify-login`(로그인 확인, `deploy/gcp/verify_login.py`). Cloud Build 는 배포 뒤 `verify-demo-login` 단계로 같은 확인을 합니다(실패해도 빌드는 성공, 경고로 남김).

### 4.1 배포 파이프라인 — 같은 이미지, 같은 확인 도구(2026-12-15)

2026-12-15 Compose 기동 실패는 코드가 아니라 **설정**(`.env` 의 줄 끝 주석·MySQL 비밀번호 두 곳·예시 JWT 키)에서 났고, 빌드를 2~3분 기다린 뒤에야 보였습니다. 그래서 단계마다 '켜기 전에 점검 → 켠 뒤 실제 로그인'을 두고, **점검·로그인 확인 도구를 로컬·Cloud Run·Cloud Build 가 함께** 씁니다. `.env` 를 읽는 규칙도 한 곳(`deploy/envfile.py` = Docker Compose·python-dotenv 와 같은 규칙)에 둡니다. 자세히: [사고 보고](incidents/2026-12-15_compose_mysql_socket.md)

```mermaid
flowchart LR
  subgraph PC["내 PC(WSL·리눅스·맥)"]
    ENV[".env<br/>(.env.example 복사)"] --> CHK["사전 점검 env_check.py<br/>주석 값·예시 비밀값·데모 계정·<br/>컨테이너 최종값(compose config)"]
    CHK -->|"× 있으면 멈춤 → fix"| ENV
    CHK -->|"○"| UP["docker compose up --wait<br/>MySQL·Redis·API·Celery<br/>(ENV=production, 127.0.0.1)"]
    UP --> VL1["verify_login.py<br/>demo·demo1~3 → ○/×"]
  end
  subgraph GCP["GCP"]
    DOC["deploy.sh doctor<br/>gcloud·로그인·프로젝트·결제·비밀값·빌드 계정"] --> BLD["deploy.sh build<br/>빌드 전용 계정 aidul-build<br/>Cloud Build(.gcloudignore)<br/>→ Artifact Registry"]
    BLD -->|".last_image"| DEP["deploy.sh deploy<br/>이미지 확인 → Cloud Run<br/>/health · /docs 404"]
    DEP --> ACC["deploy.sh demo-accounts<br/>Secret Manager 버전 고정"]
    ACC --> VL2["verify_login.py<br/>(같은 도구) → ○/×"]
  end
  VL1 -->|"4/4 ○ 면"| DOC
  VL2 --> TEAM["팀원에게 주소·아이디<br/>(비밀번호는 따로)"]
```

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(WSL)
  participant S as compose.sh up
  participant C as env_check.py
  participant DC as docker compose
  participant A as API 컨테이너(ENV=production)
  participant M as MySQL 컨테이너
  participant V as verify_login.py

  D->>S: export MYSQL_PASSWORD=… → ./deploy/local/compose.sh up
  S->>DC: config --format json(컨테이너가 받을 최종 값, 화면에 출력 안 함)
  DC-->>C: api·worker·mysql 환경 변수
  C->>C: 주석이 값인 줄? 예시 JWT·API 키? 소켓 빈 값? mysql 과 같은 계정·비밀번호? 약한 비밀번호 허용?
  alt 오류
    C-->>D: × 줄 번호·이유·→ 고치는 방법(빌드 전에 멈춤)
  else 통과
    S->>DC: up --build -d --wait
    DC->>M: 셸 MYSQL_PASSWORD 로 계정 생성
    DC->>A: 같은 MYSQL_USER·PASSWORD, MYSQL_UNIX_SOCKET="" (TCP mysql:3306)
    A->>M: 스키마·데모 계정 동기화(GET_LOCK)
    A-->>DC: /healthz 200 (healthy)
    S->>DC: exec worker celery inspect ping → pong
    S->>V: --base http://127.0.0.1:8080 --env-file backend/.env
    V->>A: 계정마다 /auth/token → /auth/me
    V-->>D: ○ demo ○ demo1 ○ demo2 ○ demo3
  end
```

### 4.2 배포 명령은 어디서 — 윈도 PC 의 첫 배포(2026-12-15 저녁)

2026-12-15 저녁, `deploy.sh` 명령을 윈도의 Google Cloud SDK Shell(= 명령 프롬프트 cmd)에서 실행해 `export`·`./`·`<…>` 가 모두 실패했습니다. 코드 문제가 아니라 **실행 위치**와 **입력 값** 문제였고, 다음 단계에서 WSL 이 윈도용 gcloud 를 잡아 느려지거나 멈출 위험도 있었습니다. 그래서 '어디서 실행하는가'를 구성의 한 층으로 두고, `deploy.sh` 가 gcloud 를 부르기 전에 확인합니다. 자세히: [사고 보고](incidents/2026-12-15_gcp_windows_shell.md)

```mermaid
flowchart LR
  subgraph WIN["윈도 PC"]
    SDK["Google Cloud SDK Shell(cmd)·PowerShell<br/>gcloud 단독 명령만 — deploy.sh ×"]
    subgraph WSL["Ubuntu(WSL) bash"]
      G["Ubuntu 용 gcloud(/usr/bin)<br/>install-gcloud: 공식 apt 저장소·서명 확인"]
      D["deploy.sh<br/>① 입력 형식(PROJECT_ID·CORS·PROFILE)<br/>② gcloud 종류(윈도용이면 멈춤)<br/>③ doctor: 프로젝트 ID·결제·도메인·프로필"]
    end
    SDK -.->|"로그인 마무리만(--no-browser, 선택)"| G
  end
  D --> G
  G --> CB["Cloud Build → Artifact Registry"]
  G --> CR["Cloud Run<br/>demo 0~3대 / prod 1~10대"]
  G --> SM["Secret Manager<br/>데모 계정 버전 고정"]
  CR --> URL["https://…run.app<br/>(서울: 도메인 매핑 없음)"]
```

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(윈도 PC)
  participant U as Ubuntu(WSL) bash
  participant S as deploy.sh
  participant G as gcloud(Ubuntu 용)
  participant C as GCP(Cloud Build·Cloud Run·Secret Manager)
  participant V as verify_login.py

  D->>U: 시작 메뉴 'Ubuntu' → cd /mnt/d/minjae/aidul-agent
  D->>S: ./deploy/gcp/deploy.sh install-gcloud (처음 한 번)
  S->>S: Ubuntu·Debian? 이미 Ubuntu 용 있음? (윈도용만 있으면 설치 진행)
  S->>U: sudo apt-get … (공식 저장소 + signed-by 키) → google-cloud-cli
  D->>G: gcloud auth login (브라우저 · 안 되면 --no-browser)
  D->>S: export PROJECT_ID=aidul-agent → ./deploy/gcp/deploy.sh doctor
  S->>S: 실행 위치·gcloud 종류·PROJECT_ID 형식(띄어쓰기·< >·대문자) — gcloud 호출 전
  alt 형식 오류 · 윈도용 gcloud
    S-->>D: × 이유 + 고칠 한 줄(종료 코드 2, gcloud 호출 0번)
  else 통과
    S->>G: auth list · projects describe · billing · secrets
    alt 프로젝트 이름을 ID 로 씀
      G-->>S: 접근 불가
      S->>G: projects list(ID → 이름)
      S-->>D: 'aidul-agent' 는 이름 — 목록의 ID 로 export PROJECT_ID=…
    else 정상
      S-->>D: ○ … · CORS 직접 도메인 DNS·서울 도메인 매핑 △ · 배포 프로필 demo
    end
  end
  D->>S: setup → build → deploy(PROFILE 없음 = 처음이면 demo)
  S->>C: gcloud run deploy --min-instances 0 --max-instances 3 --cpu 1 … DEPLOY_PROFILE=demo
  D->>S: demo-accounts (demo:0000,demo1:0000,demo2:0000,demo3:0000 — 화면에 안 보임)
  S->>C: secrets versions add → services update(버전 고정)
  S->>V: 시크릿 값을 표준 입력으로
  V->>C: /health(0대면 켜질 때까지 최대 120초, 12-18 오후 — 예전 /healthz 는 예약 주소) → 계정마다 /auth/token → /auth/me
  V-->>D: ○ demo ○ demo1 ○ demo2 ○ demo3
  Note over D,C: 발표 전 PROFILE=prod deploy.sh scale(1~10대), 끝나면 PROFILE=demo deploy.sh scale
```

### 4.3 점검·준비가 멈추지 않게 — 숨은 질문·꺼진 API(2026-12-16)

2026-12-16, 새 프로젝트에서 `doctor` 가 `○ 결제 계정 연결` 다음에 아무 출력 없이 멈췄습니다. 새 프로젝트는 Secret Manager·Cloud Run API 가 **꺼져** 있고, gcloud 는 이때 `API [...] not enabled … Would you like to enable and retry? (y/N)` 를 **표준 오류(stderr)** 에 쓰고 키보드 입력을 기다립니다(`console_io.PromptContinue` → `input()`). 확인 명령이 `>/dev/null 2>&1` 로 stderr 를 숨겨 질문은 보이지 않고 프로세스는 '입력 대기(block) 상태'로 남았습니다. 그래서 ① 스크립트의 gcloud 는 질문하지 않고 기본값으로 바로 실패하게 하고, ② 읽기 조회는 한 곳(`gq`)에서 입력을 닫고 시간 제한을 두며, ③ 필요한 API 를 한 목록으로 관리해 `doctor` 는 '꺼짐'을 알려 주기만 하고 `setup` 이 켭니다. 자세히: [사고 보고](incidents/2026-12-16_doctor_hidden_prompt.md)

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(Ubuntu)
  participant S as deploy.sh
  participant Q as gq(읽기 조회 대리인)
  participant G as gcloud(질문 꺼짐)
  participant API as Google API

  D->>S: doctor
  S->>Q: 4/8 로그인·프로젝트·결제
  Q->>G: CLOUDSDK_CORE_DISABLE_PROMPTS=1 · 입력 /dev/null · 60초 제한
  G->>API: 조회
  API-->>G: 200(결제 연결 True)
  S->>Q: 5/8 services list --enabled
  Q-->>S: 켜진 API 목록
  alt 새 프로젝트(Secret Manager·Cloud Run 꺼짐)
    S-->>D: △ 꺼진 API 9개 · 6/8 비밀값 확인 건너뜀 · 결과: 오류 없음 — 다음 setup
    Note over S,G: secrets·run 은 아예 부르지 않음. 불렀더라도 질문 꺼짐 → 기본값 N → 1초 안에 실패
  else 모두 켜짐(setup 뒤)
    S->>Q: secrets describe ×4 · run services describe
    S-->>D: ○ … 결과: 배포할 준비가 됐어요
  end
  D->>S: setup
  S->>Q: services list --enabled
  S->>G: services enable(꺼진 것만, compute·iam 포함) → 30초 반영 대기
  S->>Q: compute networks describe default(최대 6번)
  alt default 네트워크 없음
    S->>G: compute networks create default --subnet-mode=auto
  end
  S->>G: Artifact Registry · 서비스 계정 · Cloud SQL · Redis · VPC 커넥터 · 버킷 · 비밀값(이미 있으면 건너뜀)
  Note over D,API: 예전: gcloud secrets describe … >/dev/null 2>&1 → 403 API 꺼짐 → '(y/N)?' 를 숨긴 화면에 쓰고 키보드 대기 → 멈춤
```

### 4.4 누가 빌드하는가 — 빌드 전용 계정(2026-12-16 오후)

2026-12-16 오후, `setup` 은 모두 성공했지만 `build` 가 `403 … PROJECT_NUMBER-compute@developer.gserviceaccount.com does not have storage.objects.get access` 로 실패했습니다. 소스를 올린 것은 **사람 계정**이고, 그 소스를 읽어 빌드하는 것은 **서비스 계정**입니다. 2024년 5~6월 이후 처음 빌드하는 프로젝트는 계정을 지정하지 않으면 Compute Engine 기본 계정으로 빌드하는데, 이 프로젝트에서는 그 계정이 업로드 버킷(`PROJECT_ID_cloudbuild`)을 읽지 못했습니다. 그래서 '누가 빌드하는가'를 기본값에 맡기지 않고, 빌드에 필요한 것만 가진 계정으로 고정합니다(실행 계정 `aidul-run` 과 같은 원칙). 자세히: [사고 보고](incidents/2026-12-16_build_default_service_account.md)

```mermaid
flowchart LR
  U["개발자 계정(Owner)<br/>소스 업로드 · 로그 보기 · 빌드 계정 사용"]
  subgraph SA["서비스 계정 — 하는 일마다 따로, 자원 단위 권한"]
    BSA["aidul-build<br/>이미지 빌드만"]
    RSA["aidul-run<br/>Cloud Run 실행만"]
  end
  BKT[("gs://PROJECT_ID-aidul-build<br/>source/ 7일 · logs/ 30일 · 서울")]
  AR[("Artifact Registry aidul")]
  LOG[("Cloud Logging")]
  SQL[("Cloud SQL")]
  SM[("Secret Manager")]
  RPT[("gs://PROJECT_ID-aidul-reports")]
  CEDEF["Compute Engine 기본 계정<br/>(빌드에 쓰지 않음 · 권한 추가 없음)"]
  U -->|"--service-account"| BSA
  U -->|"업로드"| BKT
  BSA -->|"Storage Admin(이 버킷만)"| BKT
  BSA -->|"Writer(이 저장소만)"| AR
  BSA -->|"Logs Writer"| LOG
  RSA -->|"cloudsql.client"| SQL
  RSA -->|"secretAccessor"| SM
  RSA -->|"objectUser(이 버킷만)"| RPT
  CEDEF -. "예전: 계정 지정 없음 → 403" .-> BKT
```

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(Ubuntu)
  participant S as deploy.sh build
  participant I as IAM·Storage·Artifact Registry
  participant G as gcloud builds submit
  participant B as 버킷 PROJECT_ID-aidul-build
  participant CB as Cloud Build(계정 aidul-build)
  participant AR as Artifact Registry(aidul)

  D->>S: build
  S->>I: 읽기 조회(gq): 계정 · 버킷 · 버킷 권한 · 저장소 권한 · 로그 권한
  alt 빠진 것 있음(처음 한 번)
    S->>I: 계정 만들기 · 버킷(서울·공개 차단·자동 삭제) · 권한 3개(빠진 것만, 막 만든 계정은 간격을 늘리며 다시)
    S->>S: 120초 기다림(IAM 반영 — 보통 2분, 길면 7분 이상)
  end
  S->>G: --service-account …/aidul-build@… · --gcs-source-staging-dir gs://…/source · --gcs-log-dir gs://…/logs
  G->>B: 소스 업로드(.gcloudignore 제외, 사람 계정)
  G->>CB: 빌드 요청(serviceAccount · logsBucket)
  CB->>B: 소스 읽기
  CB->>AR: 이미지 푸시
  CB->>B: logs/log-빌드ID.txt
  G-->>D: 빌드 로그 실시간 표시(사람 계정이 버킷에서 읽음)
  alt 권한 오류 + 방금 준 권한
    S->>S: 120초 뒤 한 번만 다시
  else 그 밖의 실패
    S-->>D: 원인별 한 줄(기본 계정 · 권한 · 시간 초과 · 실패 단계)
  else 성공
    S->>S: .last_image 기록 → 다음: deploy
  end
  Note over G,CB: 예전: 계정 지정 없음 → Compute Engine 기본 계정 → gs://PROJECT_ID_cloudbuild 읽기 403
```

`doctor` 6/8 은 같은 읽기 조회로 빌드 계정이 준비됐는지만 알려 주고(바꾸지 않음), `setup` 도 빌드 계정을 준비합니다. 웹크롤러 이미지(`crawler_job.sh build`)도 같은 계정·버킷을 씁니다. CI(Cloud Build 트리거)는 배포 권한까지 필요해 트리거를 만들 때 별도 계정을 지정합니다(다음 단계, [리더 가이드 §6](PROJECT_LEADER_GUIDE.md#6-남은-일사람이-해야-하는-것)).

### 4.5 켜지기까지 — 시작 순서·크기·실패 진단(2026-12-16 저녁)

2026-12-16 저녁, `build` 는 성공했지만 `deploy` 가 `The user-provided container failed to start and listen on the port defined provided by the PORT=8080 environment variable within the allocated timeout` 로 실패했습니다. 이 문장은 '앱이 포트를 열기 전에 멈췄다'는 결과만 말하고 이유는 리비전 로그에 있습니다. 이 작업 환경에서 같은 환경 변수·비밀값·실행 사용자(uid 10001)·1 CPU 로 이미지 시작 명령을 그대로 실행해 원인을 재현했습니다. 자세히: [사고 보고](incidents/2026-12-16_deploy_container_failed_to_start.md)

| 원인 | 어떻게 실패로 이어졌나 | 고친 곳(배포만, 앱 기능 변경 없음) |
|---|---|---|
| ① 외부 키 자리표시 `unset` | `setup` 에서 Enter = 시크릿 값 `unset` → 그대로 `OPENAI_API_KEY` 로 연결 → 앱이 '키 있음'으로 보고 시작 중 문구 임베딩 → OpenAI 401 → 시작 실패 → uvicorn 이 부모 프로세스까지 멈춤 → 컨테이너 종료 | `deploy.sh` 가 키마다 값을 판정(값은 화면·변수에 남기지 않음)해 **있으면 시크릿, 없으면 빈 값**. 빈 값 = 지금까지의 '키 없음' 동작(오프라인 규칙 엔진·Open API '키 없음') |
| ② 워커 2개 고정 | 워커 1개 ≈ 1.1 GiB(문구 색인·모델·라이브러리를 워커마다 올림) → 2개 ≈ 2.0 GiB = demo 한도 2 GiB. 1 vCPU 에서는 무거운 import 중 부모의 워커 상태 확인(기본 5초)에 늦어 워커 재시작 반복 | 이미지 시작 명령 `--workers ${UVICORN_WORKERS:-2}`·`--timeout-worker-healthcheck 30`. 배포가 프로필로 정함: demo 1개(1 vCPU·2 GiB), prod 2개(2 vCPU·4 GiB). Compose 는 기본 2개 그대로 |
| 다음 함정: 버킷 마운트 소유자 | Cloud Storage 볼륨은 기본 root 소유 → 앱 사용자(uid 10001)가 카드 PNG 를 못 씀(`Permission denied`) | `mount-options=uid=10001;gid=10001` |

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(Ubuntu)
  participant S as deploy.sh deploy
  participant SM as Secret Manager
  participant CR as Cloud Run
  participant I as 인스턴스(컨테이너)
  participant A as uvicorn 부모 → 워커
  participant L as Cloud Logging

  D->>S: deploy
  S->>S: .last_image 에 start-contract=2 확인(없으면 'build 다시' 후 멈춤)
  S->>SM: 외부 키 4개 값 판정(versions access → 바로 python 판정, 출력 없음)
  SM-->>S: 있음/없음만
  S->>CR: run deploy — 워커 수(UVICORN_WORKERS) · --cpu-boost · 있는 키만 --set-secrets · 없는 키는 빈 값 · 버킷 uid/gid
  CR->>I: 새 리비전 인스턴스(시작 CPU 부스트)
  I->>I: 버킷 마운트 /app/reports(uid 10001)
  I->>A: sh -c "exec uvicorn … --workers N --timeout-worker-healthcheck 30"
  A->>A: lifespan: 설정 검사 → MySQL(Cloud SQL 소켓) → Redis → 문구 색인(키 없음 = 오프라인)
  alt 시작 성공(이 작업 환경 측정: 워커 1개 6.9초·1.14 GiB, 2개 7.0초·2.05 GiB)
    A-->>CR: 포트 8080 열림 → 시작 확인(TCP) 통과
    CR-->>S: 리비전 Ready · 트래픽 100%
    S->>CR: /health → /docs 404 → 데모 계정 로그인 확인(○ 4개)
  else 시작 실패(예전: 가짜 키 401 · 메모리 한도 · 워커 재시작)
    A->>L: Application startup failed → Child process failed to start, stopping the parent process
    CR-->>S: failed to start and listen on the port … PORT=8080
    S->>CR: 최근 만든 리비전 이름
    S->>L: logging read(그 리비전, 1일, JSON)
    L-->>S: 로그(최신 → 과거)
    S-->>D: run_logs.py: 시간 순서 · 키·토큰 *** · 원인 안내 [openai_key] [memory] … → 고친 뒤 deploy
  end
```

```mermaid
flowchart LR
  K{"외부 키 시크릿<br/>최신 값"} -->|"진짜 값"| SEC["--set-secrets<br/>ENV=시크릿:latest"]
  K -->|"빈 값 · unset · none · -"| EMP["--set-env-vars<br/>ENV= (빈 값)"]
  SEC --> APP1["앱: 온라인 기능(OpenAI·Open API)"]
  EMP --> APP2["앱: '키 없음' 동작<br/>(오프라인 규칙 엔진 · Open API 키 없음)"]
  W{"배포 프로필"} -->|"demo"| W1["1 vCPU · 2 GiB · 워커 1개<br/>메모리 약 56%"]
  W -->|"prod"| W2["2 vCPU · 4 GiB · 워커 2개<br/>메모리 약 50%"]
```

**많은 사용자 — 워커를 늘리지 않고 인스턴스를 늘림.** 한 인스턴스의 워커 수는 vCPU 수에 맞추고(1→1, 2→2), 사용자가 늘면 Cloud Run 이 인스턴스를 늘립니다(동시성 40 × 최대 인스턴스: demo 120 · prod 400 동시 요청). 워커를 vCPU 보다 많이 두면 메모리만 늘고(워커마다 색인 복사본) CPU 는 나눠 쓰므로 처리량이 늘지 않습니다. 메모리 여유(약 44~50%)는 카드 그리기·그림 대화 이미지 처리 같은 요청 중 메모리에 씁니다.

**더 나은 다음 단계(지금 하지 않은 이유).** ① 시작 확인을 TCP 대신 HTTP `/health` 로 하면(12-18 오후: `/healthz` 는 Cloud Run 예약 주소라 외부 확인에 쓰지 않음 — §4.8) 'DB·Redis 까지 준비됨'을 더 정확히 볼 수 있지만, 확인 요청의 Host 가 `ALLOWED_HOSTS`(TrustedHost)에 없으면 400 으로 거꾸로 배포를 막을 수 있어 실제 GCP 에서 한 번 확인한 뒤 켭니다. ② 워커마다 색인을 따로 올리는 구조를 공유 메모리로 바꾸면 prod 도 2 GiB 로 줄일 수 있지만 앱 코드 변경이라 이번 범위(배포만) 밖입니다. ③ VPC 커넥터 대신 Direct VPC egress 는 커넥터 인스턴스 요금이 없지만 IP 대역 계획이 필요합니다.

### 4.6 운영 설정은 어디서 오나 — 「연동 상태」 오류 6개(2026-12-17)

2026-12-17 데모 영상의 「연동 상태 → 연동 점검하기」에서 Celery·MCP·웹크롤러·생활법령·국립중앙도서관·열린국회정보 6줄이 '사용 안 함·문제 있음'이었습니다. `backend/.env` 에는 `JOB_RUNNER=auto`·`AIDUL_MCP_API_KEY`·세 키가 다 있었습니다. **공통 원인은 하나: Cloud Run 은 `.env` 를 읽지 않습니다.** `.gcloudignore`·`.dockerignore` 가 `.env` 를 업로드·이미지에서 빼므로(비밀값 보호, 의도) 운영 설정은 `deploy.sh` 의 환경 변수와 Secret Manager 뿐인데, 예전 `deploy.sh` 가 그 6가지를 넣지 않았습니다. 자세히: [사고 보고](incidents/2026-12-17_integration_check_cloud_run.md)

```mermaid
flowchart LR
  subgraph PC["개발자 PC"]
    ENV[".env<br/>(로컬 개발 · Compose 전용)"]
    K["deploy.sh keys<br/>허용 7개 키만 · 값은 표준 입력"]
    D["deploy.sh deploy"]
  end
  subgraph GCP["GCP"]
    SM[("Secret Manager<br/>aidul-*-key · aidul-api-keys")]
    RUN["Cloud Run 서비스<br/>환경 변수 + 시크릿"]
  end
  ENV -. "업로드·이미지에서 제외<br/>(.gcloudignore · .dockerignore)" .-x RUN
  ENV --> K --> SM
  D -- "값 있는 시크릿만 --set-secrets<br/>JOB_RUNNER=auto · RUN_CELERY_WORKER=true<br/>MCP_CHECK=true · CRAWLER_JOB" --> RUN
  SM --> RUN
```

| 「연동 상태」 줄 | 원인 | 고친 곳 |
|---|---|---|
| Celery 작업 워커 — 사용 안 함 | `deploy.sh` 가 `JOB_RUNNER=background` 고정, Cloud Run 에 워커 서버 없음 | 시작 프로그램 `scripts/serve.py`: uvicorn + 같은 컨테이너 Celery 워커. `JOB_RUNNER=auto`(워커가 있으면 Celery, 없으면 BackgroundTasks) |
| MCP 서버 — 문제 있음 | MCP 서비스 키·`MCP_CHECK` 를 운영에 넣지 않음 | `AIDUL_MCP_API_KEY` ← `API_KEYS` 시크릿(키 1개일 때), `MCP_CHECK=true`, MCP → FastAPI 주소 `http://127.0.0.1:8080` + `ALLOWED_HOSTS` 에 `127.0.0.1` |
| 웹크롤러 — 사용 안 함 | 웹 이미지에 수집기 없음(의도). 수집 Job 을 만드는 명령이 따로라 실행되지 않았고, 화면이 Job 을 몰랐음 | `deploy.sh crawler`(Job·스케줄·한 번 실행·연결), 「연동 상태」 가 Job 의 기록(같은 버킷의 `reports/crawler_status.json`)·DB 를 보여 줌 |
| 생활법령·국립중앙도서관·열린국회정보 — 키 비어 있음 | `.env` 를 읽지 않음 + `deploy.sh` 가 외부 키 4개만 다룸 | 외부 키 7개 + `deploy.sh keys` |

```mermaid
sequenceDiagram
  autonumber
  actor O as ops(브라우저)
  participant W as uvicorn(웹)
  participant C as Celery 워커(같은 컨테이너)
  participant R as Memorystore(브로커 /1)
  participant M as MCP 서버(stdio, 점검 때만)
  participant B as 버킷 /app/reports
  participant DB as Cloud SQL
  Note over W,C: serve.py: 웹이 포트를 연 뒤 워커 시작(nice 5) · 워커가 죽으면 5초 뒤 다시(10분 5회 한도)
  O->>W: 연동 점검하기(GET /api/v1/integrations/status)
  W->>R: Celery PING
  R-->>C: ping
  C-->>W: 워커 1개(aidul@<리비전>-<무작위>) → AdaptiveJobRunner 가 Celery 로 전환
  W->>M: python -m app.mcp_server.server --transport stdio
  M->>W: GET http://127.0.0.1:8080/… (X-API-Key = 서비스 키, Host 127.0.0.1)
  W-->>M: 200 → 도구 12개 · 왕복 성공
  W->>B: reports/crawler_status.json(수집 Job 이 남긴 기록)
  W->>DB: crawl_runs · quote_candidates
  W-->>O: Celery ○ · MCP ○ · 웹크롤러 ○(Job 기록) · 키 줄(운영용 '고치는 방법')
```

**왜 같은 컨테이너인가(대안 비교).**

| 방법 | 장점 | 단점 | 판단 |
|---|---|---|---|
| **같은 컨테이너(serve.py)** | 배포 명령·이미지 하나, 추가 서비스 없음, 인스턴스가 늘면 워커도 같이 늘어남 | 웹과 메모리를 나눠 씀(측정: 첫 카드 작업 뒤 워커 553 MiB → demo 3 GiB) | **채택** — 데모·소규모에 비용·단순함이 가장 좋음 |
| 사이드카 컨테이너 | 컨테이너별 CPU·메모리 한도 | 서비스 YAML 로 배포해야 해 스크립트·문서가 복잡, 같은 인스턴스라 비용 차이 없음 | 워커 메모리를 따로 묶어야 할 때 다음 단계 |
| 워커 전용 Cloud Run 서비스·VM | 웹과 완전히 분리 | 항상 켜 둬야 해 24시간 과금, 인증·네트워크 추가 | 작업량이 커질 때 |
| `JOB_RUNNER=background` 유지 | 가장 단순 | 「연동 상태」 Celery 가 늘 '사용 안 함', 재시도·작업 분리 없음 | 기각(요구: Celery 사용) |

**웹크롤러를 웹 서버에서 돌리지 않는 이유.** 크롬과 수집기를 웹 이미지에 넣으면 이미지가 커지고 사용자 요청과 CPU·메모리를 다투고, 크롬 보안 업데이트마다 웹을 다시 배포해야 하며, 인스턴스가 여러 대면 같은 시각에 여러 번 수집합니다. 그래서 수집은 Job(한 번에 하나, 600초 제한)이 하고, 웹은 같은 DB·버킷에서 결과만 읽습니다. 브라우저의 「웹크롤러」 탭(통계·게시판)과 「연동 상태」는 로컬과 같은 화면·같은 API 로 동작합니다. 브라우저에 '지금 수집' 버튼을 두지 않은 이유: 인터넷에 열린 웹 서비스 계정에 Job 실행 권한(`run.jobs.run`·인자 변경 권한)을 줘야 해 최소 권한 원칙에 어긋납니다. 지금 한 번은 `crawler_job.sh run`(개발자 계정)으로 합니다.

**많은 사용자.** 인스턴스가 늘면 각 인스턴스에 워커가 하나씩 생기고 모두 같은 브로커(Memorystore DB 1)에서 작업을 가져갑니다. 카드 PNG 는 같은 버킷에 쓰므로 어느 인스턴스가 만들어도 어느 인스턴스에서나 내려받습니다. 워커 이름에 리비전 + 무작위 6자를 넣어 「연동 상태」의 워커 수가 인스턴스 수와 맞습니다.

### 4.7 나가는 길 — 서울 고정 IP(Cloud NAT)와 비밀값 끝 줄바꿈(2026-12-17 오후)

오전 패치 뒤 운영 「연동 상태」에서 Celery·웹크롤러는 ○ 가 됐지만, MCP 와 공공 Open API 13개가 남았습니다(내 PC 는 모두 ○). 원인은 둘이고, 둘 다 '내 PC 와 운영이 다른 점'입니다. 자세히: [사고 보고](incidents/2026-12-17_pm_mcp_key_newline_and_egress.md)

| 다른 점 | 내 PC | 운영(이전) | 운영(이후) |
|---|---|---|---|
| 서비스 키 값 | `.env` — 줄바꿈 없음 | `API_KEYS` 시크릿 끝에 줄바꿈(예전 setup 의 `openssl rand` 출력) → MCP 키 ≠ FastAPI 키, 헤더 오류 | `deploy` 가 끝 줄바꿈을 지운 새 버전, setup 은 `printf '%s'` |
| 인터넷으로 나가는 IP | 국내 통신사 IP | Google 공유 동적 IP 풀 → 일부 기관 방화벽이 버림(연결 시간 초과) | 서울 리전 **고정 외부 IP**(Cloud NAT) — 필요하면 기관에 이 IP 등록 요청 |

```mermaid
flowchart LR
  subgraph CR["Cloud Run(웹 서비스 · 수집 Job)"]
    APP["FastAPI · Celery · MCP 점검 · 수집기"]
  end
  subgraph VPC["VPC default(서울)"]
    OLD["커넥터 aidul-connector<br/>(숨은 서브넷 10.8.0.0/28 —<br/>NAT 가 볼 수 없음)"]
    NEW["커넥터 aidul-egress<br/>서브넷 aidul-egress-subnet 10.8.1.0/28<br/>비공개 Google 액세스"]
    NAT["Cloud Router aidul-router<br/>+ Cloud NAT aidul-nat"]
    IP(["고정 외부 IP aidul-egress-ip<br/>(서울)"])
    REDIS[("Memorystore")]
  end
  GOV["공공데이터포털 · KOSIS · 생활법령 · 열린국회정보<br/>(공유 IP 풀은 버림)"]
  OTHER["커리어넷 · 국립중앙도서관 · OpenAI · 위키문헌"]
  POOL(["Google 공유 IP 풀"])
  APP -. "이전: private-ranges-only<br/>공개 주소는 공유 풀" .-> POOL
  POOL -. "시간 초과" .-x GOV
  APP -- "이후: all-traffic" --> NEW
  NEW --> REDIS
  NEW --> NAT --> IP
  IP --> GOV
  IP --> OTHER
  APP -. "이전: 내부 주소만" .-> OLD --> REDIS
```

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(Ubuntu)
  participant S as deploy.sh egress
  participant N as Compute(서브넷·커넥터·IP·라우터·NAT)
  participant R as Cloud Run 웹 서비스
  participant H as /health
  participant J as 수집 Job
  D->>S: ./deploy/gcp/deploy.sh egress
  S->>N: 없을 때만 만듦: 서브넷(비공개 Google 액세스) → 커넥터(--subnet, 2~3대) → 고정 IP → 라우터 → NAT(포트 1024/VM)
  S->>N: 커넥터 READY? NAT 있음?
  alt 아직 준비 중
    S-->>D: 2~3분 뒤 다시(만든 것은 그대로)
  else 준비됨
    S->>R: services update --vpc-connector aidul-egress --vpc-egress all-traffic · EGRESS_MODE=static · EGRESS_IP
    alt 새 리비전이 켜지지 않음
      R-->>S: 실패 — 예전 리비전이 계속 서비스(Cloud Run 기본 동작)
    else 켜짐
      S->>H: status=ok · store=mysql · session_store=redis ?(12-18 오후: 바꾸기 전에도 한 번 — §4.8)
      alt 아니오(DB·Redis 경로 문제)
        S->>R: 공유 풀로 되돌림(private-ranges-only · EGRESS_MODE=shared)
        S-->>D: 되돌렸어요 + 원인 보기(logs)
      else 예
        S->>J: jobs update(같은 커넥터 · all-traffic)
        S-->>D: 나가는 IP = 고정 IP · 「연동 상태」 다시 점검 · 예전 커넥터는 egress-cleanup
      end
    end
  end
```

**왜 이렇게(대안 비교).**

| 방법 | 판단 |
|---|---|
| **커넥터(전용 서브넷) + Cloud NAT 고정 IP — 채택** | 구글이 '고정 아웃바운드 IP'로 안내하는 방법. 지금 쓰는 커넥터 방식 그대로라 Redis 경로가 같고, 구글은 NAT 와 함께 쓸 때 시작 지연이 적은 커넥터를 권장. 서울 리전 주소라 기관이 IP 등록을 요구해도 한 주소로 신청 |
| 지금 커넥터에 NAT 만 붙이기 | 커넥터를 `--range` 로 만들면 서브넷이 숨겨져 NAT 설정에 쓸 수 없음(구글 문서) → 전용 서브넷 커넥터를 새로 만듦 |
| Direct VPC egress + NAT | 커넥터 요금은 없지만 NAT 와 함께 쓰면 인스턴스 시작이 30초 이상 늦어질 수 있음(구글 문서) — demo 프로필(0대에서 시작)에 불리 |
| Open API 를 내 PC·국내 서버에서 대신 부르기(중계) | 운영이 개인 PC 에 묶이고 서버가 하나 더 생김 — 기각 |
| 기관마다 IP 등록만 요청 | 공유 풀은 주소가 계속 바뀌어 등록할 수 없음 — 고정 IP 가 먼저 |

**비용·운영.** 고정 외부 IP $0.005/시간(약 월 $3.7), NAT 게이트웨이 $0.0014 × 커넥터 VM 수/시간(2대면 약 월 $2), 데이터 처리 $0.045/GiB(Open API·LLM 응답은 작음). 예전 커넥터를 `egress-cleanup` 으로 지우면 커넥터 요금은 전과 같습니다. 되돌리기: `EGRESS=shared ./deploy/gcp/deploy.sh deploy`.

**많은 사용자.** 커넥터 VM 당 NAT 포트 1024개(최대 3대 → 3,072 동시 연결, 고정 IP 하나는 약 6만 4천 포트), 기관 호출은 「공공 데이터」 관문의 질의 캐시·하루 상한을 그대로 거칩니다. 인스턴스가 늘어도 나가는 주소는 하나라 기관이 보기에 '한 서버'입니다.

### 4.8 확인 주소와 이미지 계약 — Cloud Run 예약 주소 `/healthz`·수집 이미지에 빠진 라이브러리(2026-12-18 오후)

오전 패치 뒤 `egress` 가 `/healthz 확인 실패: HTTPError → 되돌렸어요` 로 끝나 공공 Open API 4개 키 줄이 계속 시간 초과였고, 수집 Job 의 첫 작품 찾기는 `수집기 종료 코드 1` 이었습니다. 둘 다 '내 PC 와 운영이 다른 점'이고, 둘 다 시험이 운영보다 친절해서 놓쳤습니다. 자세히: [사고 보고](incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) · 점검표: [내 PC ↔ Cloud Run 차이](templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md)

| 다른 점 | 내 PC·시험 | 운영(이전) | 운영(이후) |
|---|---|---|---|
| 확인 주소 | `/healthz` 200 | Cloud Run 이 'z 로 끝나는 주소' 일부를 예약 → Google 프런트엔드 404(컨테이너에 닿지 않음) → egress 가 늘 되돌림, 되돌린 값(`EGRESS_MODE=shared`)을 deploy 가 이어받음 | 배포 스크립트는 `/health`(같은 함수·같은 응답). egress 는 **바꾸기 전에** 확인 도구부터, 바꾼 뒤 4번까지 다시 확인 |
| 수집 이미지 라이브러리 | 개발 의존성 전부(FastAPI 포함) | `requirements-crawler.txt` 만 — 작품 찾기 → `app.core.errors` → `fastapi`·`slowapi` 없음 → `ModuleNotFoundError`(0.5초) | 두 라이브러리 추가 + 빌드 마지막 `python -m crawler.image_check`(빠지면 **빌드 실패**) + 계약 시험 |
| 수집 이미지 파일 | 저장소 전체 | `app/public_data` 없음 → 작품 찾기의 Open API 호출이 「공공 데이터」 표에 안 남음(조용히 건너뜀) | 필요한 4개 파일 COPY |
| 실패 이유 | 터미널에 Traceback | 자식 출력은 버킷의 run.log 에만 → 화면엔 'run.log 를 확인하세요' | run.log 마지막 예외를 가려서 실행 기록·「연동 상태」에 + 고치는 방법, `crawler_job.sh logs` |

```mermaid
flowchart TD
  E["deploy.sh egress"] --> P{"0/6 지금 서비스 /health<br/>(바꾸기 전)"}
  P -- "404(이 패치 전 이미지)" --> X1["아무것도 바꾸지 않음<br/>→ build → deploy 먼저(종료 2)"]
  P -- "store≠mysql 또는 오류" --> X2["바꾸지 않음<br/>→ deploy.sh logs(종료 1)"]
  P -- "ok · mysql · redis" --> N["1/6~5/6 서브넷 · 커넥터 · 고정 IP · 라우터 · NAT<br/>(없을 때만 만듦)"]
  N --> S["6/6 서비스 → 커넥터 all-traffic<br/>EGRESS_MODE=static"]
  S --> C{"/health 다시(최대 4번 · 5·10·15초)"}
  C -- "ok · mysql · redis" --> J["수집 Job 도 같은 길 → 완료"]
  C -- "끝내 실패(HTTP 상태 표시)" --> R["공유 풀로 되돌림(EGRESS_MODE=shared)"]
```

```mermaid
sequenceDiagram
  autonumber
  actor D as 개발자(Ubuntu)
  participant CB as Cloud Build(빌드 전용 계정)
  participant IMG as 수집 이미지 빌드 단계
  participant AR as Artifact Registry
  participant J as Cloud Run Job
  participant S as 스케줄러(auto_run)
  participant C as 자식 프로세스(discover)
  participant B as 버킷 /app/reports
  participant W as 웹 「연동 상태」

  D->>CB: deploy.sh crawler → crawler_job.sh build
  CB->>IMG: pip install -r requirements-crawler.txt · COPY(…app/public_data 4개…)
  IMG->>IMG: RUN python -m crawler.image_check(진입점 5개 → import 따라가기 → 전부 가져와 보기)
  alt 빠진 모듈·라이브러리
    IMG-->>D: × 파일 없음·라이브러리 없음(위치) → 빌드 실패(배포되지 않음)
  else 통과
    IMG->>AR: ○ 수집 이미지 점검 통과 → 이미지 푸시
    D->>J: Job 배포 → 지금 한 번
    J->>S: python -m crawler.auto_run --force
    S->>C: python -m crawler.discover --ignore-backlog
    alt 결과 없이 비정상 종료
      C-->>S: 종료 코드 1(run.log 끝 예외)
      S->>S: crash_reason(키·경로·개인정보 가림) + with_hint(고치는 방법)
    end
    S->>B: crawler_status.json auto_run · crawler_runs/…/run.log
    W->>B: '마지막 자동 확인' = 결과(실패면 예외 — 고치는 방법)
    D->>B: crawler_job.sh logs → run.log 끝부분(가림) + 원인 안내
  end
```

**왜 이렇게(대안 비교).**

| 대안 | 판단 |
|---|---|
| **`/health` 별칭 추가 + 배포 스크립트만 `/health` — 채택** | 앱의 응답·인증·제한은 그대로(같은 함수). 컨테이너 안·Compose·이미지 HEALTHCHECK·Vite 프록시의 `/healthz` 는 손대지 않음. Part 4 실습과 리눅스 명령 정리의 확인 주소도 `/health` |
| `/healthz` 를 `/health` 로 바꾸기(이름 변경) | Compose·HEALTHCHECK·MCP·시험 등 운영과 무관한 곳까지 바뀜 — 범위 밖 |
| egress 확인을 리비전 로그('준비 완료 store=mysql')로 | 로그 반영이 수십 초 늦고 문구가 바뀌면 깨짐 — 응답으로 확인하는 편이 정확 |
| egress 의 '바꾼 뒤 확인'을 없앰 | DB·Redis 경로가 끊겨도 모름(12-17 설계 이유 그대로) — 기각 |
| 수집기가 `app.core.errors` 대신 별도 오류 모듈을 쓰도록 구조 변경 | 수집 이미지에서 웹 프레임워크를 뺄 수 있는 더 깔끔한 방향이지만 웹·「공공 데이터」·「연동 상태」 공용 모듈(Open API 클라이언트)까지 바뀜 → 다음 단계 후보. 지금은 라이브러리 4개(약 수 MB)를 더하고 빌드 점검으로 재발을 막음 |
| 수집 이미지에 웹 `requirements.txt` 전체 | LangChain·Presidio·FAISS 까지 들어가 이미지가 커지고 느려짐 — 기각 |

**많은 사용자·유지보수.** `/health` 는 인증 없이 구성 요소 종류만 답하고(비밀값·주소 없음) 기본 속도 제한을 그대로 받습니다. 이미지 점검은 빌드 때 한 번(수 초)이라 실행 비용이 없고, 수집기에 새 import 를 더한 개발자는 시험(`tests/test_crawler_image.py`)이 어느 파일·줄이 무엇을 빠뜨렸는지 알려 줍니다.

## 5. 웹크롤러(Selenium·BS4) 수집 구성

오늘의 문장 후보를 공개 출처(저작권 만료 작품·고전)에서 모으고(`run_crawl`), 등록 문구가 출처 원문과 같은지 대조(`verify_sources`)합니다. 개발자가 명령을 치지 않아도 **이용이 적은 00:00~06:00 에 10분마다** 할 일을 확인해 돌고, 결과는 모두 MySQL 에 남습니다. 설계 근거·설정·운영 절차는 [웹크롤러 자동 수집 설계·운영 문서](CRAWLER_AUTOMATION.md)에 있습니다.

### 5.1 실행 경로 — 누가 깨우든 같은 코드

```mermaid
flowchart LR
  subgraph Triggers["깨우는 곳"]
    L["FastAPI lifespan<br/>자동 수집 스케줄러<br/>(로컬 PC·단일 서버, 기본)"]
    G["Cloud Scheduler → Cloud Run Job<br/>python -m crawler.auto_run<br/>(운영 GCP)"]
    W["Windows 작업 스케줄러 · 수집 전용 서버<br/>python -m crawler.auto_run [--loop]"]
    M["개발자 직접 실행<br/>python -m crawler.run_crawl … --mysql<br/>python -m crawler.verify_sources"]
  end
  subgraph Core["CrawlScheduler.run_once (템플릿 메서드)"]
    P["계획 CrawlPlanner<br/>수집할 소스 2곳 → 원문 대조 → 쉼"]
    C["칸 차지<br/>crawl_runs.slot_key UNIQUE"]
    K["잠금<br/>MySQL GET_LOCK"]
    X["별도 프로세스 실행<br/>CrawlProcessRunner<br/>nice 10 · BELOW_NORMAL"]
    RC["기록<br/>crawl_runs · crawl_source_state"]
  end
  CRAWL["수집기 프로세스<br/>crawler.run_crawl / verify_sources"]
  DB[("MySQL")]
  ST[["reports/crawler_status.json<br/>reports/crawler_runs/*/run.log"]]
  TAB["React 「연동 상태」<br/>웹크롤러 줄"]

  L --> P
  G --> P
  W --> P
  P --> C --> K --> X --> CRAWL
  CRAWL --> DB
  CRAWL --> ST
  X --> RC --> DB
  M --> CRAWL
  DB --> TAB
  ST --> TAB
```

| 경로 | 언제 | 사람이 할 일 |
|---|---|---|
| 웹 서버 안 스케줄러 | `uvicorn` 을 켜 두면 항상(테스트 환경 제외, MySQL 필요) | 없음 |
| Cloud Scheduler → Cloud Run Job | 운영. 웹 이미지에는 수집기·크롬이 없음 | `./deploy/gcp/deploy.sh crawler` 한 번(12-17, 내부에서 `crawler_job.sh all`) |
| Windows 작업 스케줄러 | 웹 서버를 끄고도 밤에 수집하고 싶을 때 | `schtasks` 로 한 번 등록 |
| 개발자 직접 실행 | 수집처를 고친 직후 확인 등 | 기존 명령 그대로 |

### 5.2 수집기 내부 — 한 소스를 처리하는 순서

```mermaid
flowchart TD
  Y["sources.yaml<br/>소스 ID · URL · mode · selector · 권리 근거"] --> RB{"robots.txt 허용?<br/>허용 호스트?<br/>(RobotsGate · FetchPolicy)"}
  RB -->|아니오| BL["blocked 기록 후 건너뜀"]
  RB -->|예| MD{"mode"}
  MD -->|static| HX["httpx<br/>요청 간격 3초 · 최대 3MB"]
  MD -->|selenium| SE["헤드리스 크롬(Selenium)<br/>선택자 나타날 때까지 대기"]
  HX --> BS["BeautifulSoup(lxml)<br/>selector 로 본문 문단 추출"]
  SE --> BS
  BS --> PL["CandidatePipeline(책임 연쇄)<br/>문장 분리 → 길이 8~160자 → 안내문 제외<br/>→ 난이도 → 정규화 해시 완전 중복<br/>→ Kiwi Jaccard 0.8 근접 중복 → 민감 표현 표시 → 태그 제안"]
  PL --> CSV["data/candidates/candidates.csv"]
  PL --> QC[("quote_candidates<br/>INSERT IGNORE(해시+소스 UNIQUE)")]
  PL --> RES[["result.json(소스별 ok·blocked·failed·stopped)<br/>crawler_status.json"]]
```

### 5.3 시퀀스 — 자동 수집 한 칸(로컬 PC, 웹 서버 안 스케줄러)

```mermaid
sequenceDiagram
  autonumber
  participant U as 사용자들(동시 요청)
  participant A as FastAPI 이벤트 루프
  participant S as 자동 수집 스케줄러(asyncio 태스크)
  participant D as MySQL
  participant T as 대기 전용 스레드
  participant C as 수집기 프로세스(nice 10)
  participant W as 공개 출처 사이트

  Note over A,S: 서버 시작(lifespan) → 스케줄러 시작. 다음 확인 시각(00:00, 00:10 …)까지 잠듦
  S->>D: 오래된 running 정리 · 소스 상태 조회(asyncio.to_thread, 수 ms)
  S->>S: 계획: 수집할 차례 소스 2곳
  S->>D: INSERT IGNORE crawl_runs(slot_key='schedule:00:10')
  alt 다른 서버가 이미 차지
    D-->>S: 0행 → 이번 칸 건너뜀(claimed_elsewhere)
  else 차지 성공
    S->>D: GET_LOCK('aidul_crawler_schedule', 0) (전용 연결)
    S->>T: 수집기 실행·대기 위임(공용 스레드 풀 사용 안 함)
    T->>C: python -m crawler.run_crawl --mysql --only 소스1 소스2 --trigger schedule
    par 수집하는 동안에도
      U->>A: 문장 추천·그림 놀이 요청
      A-->>U: 정상 응답(이벤트 루프·GIL 을 수집기와 나눠 쓰지 않음)
    and
      C->>W: robots.txt 확인 → 페이지(3초 간격, 크롬은 Selenium)
      W-->>C: HTML
      C->>C: BS4 추출 → 정제(중복·난이도·민감 표현)
      C->>D: INSERT IGNORE quote_candidates
      C-->>T: 종료 코드 0 + result.json
    end
    T-->>S: 결과
    S->>D: crawl_runs 완료(done·partial·failed) · crawl_source_state(다음 수집 = 20시간 뒤, 실패 = 30분·1시간…)
    S->>D: RELEASE_LOCK
  end
  S->>S: 다음 확인 시각까지 잠듦(06:00 이후는 다음 날 00:00)
```

### 5.4 시퀀스 — 06:00 마감·서버 종료 때 정리

```mermaid
sequenceDiagram
  autonumber
  participant S as 스케줄러
  participant T as 대기 스레드
  participant C as 수집기 프로세스
  participant B as 헤드리스 크롬
  participant D as MySQL

  S->>T: 실행(마감 = min(시작+9분, 06:00))
  T->>C: 수집 시작
  C->>B: 페이지 열기
  alt 마감 도착 또는 서버 종료(Ctrl+C·배포)
    T->>C: 정리 신호(리눅스 SIGTERM / Windows CTRL_BREAK)
    C->>C: CrawlStopped → 진행 중인 소스만 stopped
    C->>D: 그때까지 모은 후보 저장
    C->>B: driver.quit()(finally)
    C-->>T: 종료 코드 143 + result.json
    opt 15초 안에 안 끝나면
      T->>C: 프로세스 묶음 강제 종료(killpg / taskkill /T)
    end
  end
  T-->>S: timeout · stopped
  S->>D: crawl_runs 상태 기록, 서버 종료로 멈춘 소스는 다음 칸에 바로 재시도
```

### 5.5 시퀀스 — 운영(GCP): Cloud Scheduler → Cloud Run Job

```mermaid
sequenceDiagram
  autonumber
  participant CS as Cloud Scheduler
  participant J as Cloud Run Job(aidul-crawler)
  participant SQL as Cloud SQL(MySQL 8)
  participant W as 공개 출처 사이트
  participant WEB as Cloud Run 웹 서비스
  actor O as 운영자

  participant B as 버킷 /app/reports(웹·Job 공용)

  CS->>J: 00:00, 00:10 … 05:50 · POST …/jobs/aidul-crawler:run(OAuth, run.invoker 만)
  J->>J: python -m crawler.auto_run → 지금 칸 = 00:10(몇 초 늦게 떠도 같은 칸)
  J->>SQL: 계획(소스 상태·대기열·최근 7일 새 글 수) · 칸 차지 · 잠금
  alt 할 일 없음(쉼)
    J->>B: crawler_status.json auto_run = 언제·쉼·이유(12-18)
    J-->>CS: 종료 코드 0(수 초)
  else 수집 · 작품 찾기 · 원문 대조
    J->>W: 수집(크롬 포함 이미지) · 검색 API(작품 찾기)
    J->>B: 대기열 사본·Open API 본문(crawler/) · 실행 기록
    J->>SQL: quote_candidates · quote_source_checks · crawl_runs · 게시판 저장
    J->>B: auto_run = 언제·무엇을·결과
    J-->>CS: 종료 코드 0(실패면 1 → Job 실행 기록에 실패 표시)
  end
  O->>WEB: 「연동 상태」 점검
  WEB->>SQL: crawl_runs · crawl_source_state 요약 조회
  WEB->>B: crawler_status.json(마지막 수집·마지막 자동 확인)
  WEB-->>O: Job 줄 + 마지막 자동 확인(시간대 안에서 끊기면 △) + 최근 자동 수집·원문 대조
```

### 5.6 시퀀스 — 원문 대조(verify_sources)

```mermaid
sequenceDiagram
  autonumber
  participant S as 스케줄러(소스가 모두 최신이고 마지막 대조가 20시간 전)
  participant V as verify_sources 프로세스
  participant W as 대조할 쪽(verify_pages.json → 없으면 source_url)
  participant D as MySQL

  S->>V: python -m crawler.verify_sources --mysql --trigger schedule
  V->>V: quotes.json 의 서비스 문구(65개) → 대조할 쪽(같은 쪽은 1회만 요청)
  loop 쪽마다(3초 간격, 앞쪽에서 찾으면 뒤쪽은 열지 않음)
    V->>W: GET(robots 확인, 자동 접속을 금지한 사이트는 허용 목록에 없음)
    W-->>V: HTML
    opt 본문 대신 '사람인지 확인' 화면
      V->>V: unreachable(불일치로 세지 않음)
    end
  end
  V->>V: 원문 일치 점수(엄격 → 띄어쓰기·이체자 무시 → 대사 가운데 설명 허용) ≥ 90 → verified, 아니면 mismatch / 쪽 없음 no_source
  V->>D: quote_source_checks 문구별 1행 저장(ON DUPLICATE KEY UPDATE)
  Note over V,D: quotes.servable 은 바꾸지 않음 — mismatch 문구는 사람이 확인(라벨 기준서 §1 ⑥, 사고 대응 §4.5)
  V-->>S: 결과 요약 → crawl_runs(task=verify)
```

### 5.7 소스 하나의 상태 변화

```mermaid
stateDiagram-v2
  [*] --> 미수집
  미수집 --> 수집중: 확인 시각 + 차례(처음은 sources.yaml 순서)
  수집중 --> 최신: ok(후보 저장)
  수집중 --> 금지: blocked(robots·허용 밖 호스트)
  수집중 --> 재시도대기: failed·timeout(연속 실패 +1)
  수집중 --> 재시도대기: stopped(서버 종료) — 실패로 세지 않고 다음 칸에 바로
  최신 --> [*]: 완료 목록(completed_sources.yaml) — 다시 수집하지 않음(CRAWL_RECRAWL_COMPLETED=false 기본)
  최신 --> 수집중: 기본 수집처인데 문장 0개 → 3일 뒤 다시(2026-12-24)
  최신 --> 수집중: CRAWL_RECRAWL_COMPLETED=true 일 때만 마지막 시도 + 20시간 뒤
  금지 --> 수집중: 20시간 뒤 다시 확인
  재시도대기 --> 수집중: 30분 → 1시간 → 2시간 …(최대 20시간)
```

### 5.8 자동 발견 — 새 작품 찾기(1~5단계)와 「웹크롤러」 탭

같은 페이지를 밤마다 다시 받는 대신, **수집 대기열이 비면 새 작품을 찾아 대기열에 올리고, 모은 페이지는 완료 목록으로 옮겨 다시 받지 않습니다.** LLM 답은 '후보'일 뿐이고, 저작권 판정은 코드가 Wikidata·Gutendex 로 확인한 사망 연도로 합니다. 대기열·완료 목록의 원본은 MySQL 이고 YAML 두 개는 사본입니다. 설계 근거는 [CRAWLER_AUTOMATION §14](CRAWLER_AUTOMATION.md#14-자동-발견--새-작품-찾기와-웹크롤러-탭2026-12-09-개선).

```mermaid
flowchart TD
  T{"10분마다 한 칸<br/>(CrawlPlanner — 위에서부터 하나)"}
  T -->|"① 기본 수집처 중 미수집"| CC["run_crawl --config crawler/sources.yaml"]
  T -->|"② 대기열에 차례인 페이지"| QC["run_crawl --config data/crawler/sources.yaml<br/>--texts-dir (본문 보관용)"]
  T -->|"③ 대기열 비었고 20시간 지남<br/>검토 대기 후보 < 500"| DS["python -m crawler.discover"]
  T -->|"④ 20시간마다"| VF["verify_sources"]
  T -->|"⑤"| ID["쉼"]

  subgraph D["crawler.discover (1~3단계, 별도 프로세스)"]
    S1["1 작품 제안(전략 패턴)<br/>OpenAI Structured Outputs(strict JSON) → 모자라면 seed_works.yaml<br/>이미 아는 작품 목록을 함께 보냄"]
    S2["2 실제 확인(어댑터 + 템플릿 메서드)<br/>Wikidata P31·P570 / Gutendex copyright=false → 국내 저작권 판정(rights.py)<br/>MediaWiki Action API: 검색 → 문서 크기·작가 연결 → 하위 문서(장·시)<br/>XML 응답 → defusedxml → JSON 모양 맞춤"]
    S3["3 중복 확인<br/>작품 키(정규화 작가+작품) · URL 해시<br/>완료·대기·최근 제외·기본 수집처 제외"]
    S1 --> S2 --> S3
  end
  DS --> S1
  S3 --> W[("crawl_works · crawl_work_pages(queued)<br/>crawl_api_calls")]
  W --> Y1[["data/crawler/sources.yaml<br/>(대기열 사본: id·name·url·language·author·work·rights·mode·selector)"]]
  Y1 --> QC
  CC --> QCAND[("quote_candidates")]
  QC --> QCAND
  QC --> FIN["5 수집 완료 반영(스케줄러)<br/>페이지 collected / 3회 실패 failed · 본문 5만 자 · 호출 기록"]
  CC --> FIN
  FIN --> W
  W --> Y2[["data/crawler/completed_sources.yaml<br/>(완료 목록 사본)"]]
  W --> API["GET /api/v1/crawler/*<br/>(읽기 전용, 연동 상태와 같은 권한)"]
  API --> TAB["React 「웹크롤러」 탭<br/>하루·이번 달·올해 파이 · 12개월 선 그래프 · 게시판 + 원문 드로어"]
```

```mermaid
sequenceDiagram
  autonumber
  participant S as 자동 수집 스케줄러
  participant D as MySQL
  participant P as crawler.discover(별도 프로세스)
  participant O as OpenAI(Structured Outputs)
  participant K as Wikidata / Gutendex
  participant M as 위키문헌 MediaWiki API
  participant C as crawler.run_crawl(별도 프로세스)

  S->>D: 대기열 페이지? 마지막 작품 찾기? 검토 대기 후보 수?
  D-->>S: 대기열 0쪽, 21시간 전, 120건
  S->>D: crawl_runs 칸 차지(task=discover) + GET_LOCK
  S->>P: python -m crawler.discover --mysql --run-id N --per-region 10
  P->>D: 아는 작품·URL(완료·대기·최근 제외·기본 수집처)
  P->>O: "영어권 국가, 대한민국 저작권법 기준 … 20권 … JSON 으로" + 이미 수집한 작품 목록
  O-->>P: {works:[{title, author, region, author_death_year…}]}
  Note over P: 키가 없거나 실패·모자람 → seed_works.yaml 로 채움(이유를 호출 기록에 남김)
  loop 작품마다(1초 간격, maxlag=5)
    P->>K: 사망 연도(P570) / 미국 퍼블릭 도메인
    P->>P: 국내 판정: 1962년 이전 사망 또는 사망+70 < 올해 → 만료, 모름 → 제외
    P->>M: 검색 → 문서 크기·작가 연결 → 하위 문서(XML 이면 JSON 으로)
  end
  P->>D: crawl_works · crawl_work_pages(queued) · crawl_api_calls
  P->>P: sources.yaml(대기열)·completed_sources.yaml 다시 만들기(임시 파일→바꿔치기)
  P-->>S: result.json(제안·대기열·제외 사유)
  S->>D: crawl_runs 기록
  Note over S: 다음 칸부터
  S->>C: run_crawl --config data/crawler/sources.yaml --texts-dir … --only 2쪽
  C->>D: quote_candidates(소스별 새로 저장 수)
  C-->>S: result.json + 본문 파일
  S->>D: 페이지 collected·본문 / 작품 상태 / 수집 호출 기록
  S->>S: YAML 사본 갱신(완료 목록 +2, 대기열 -2) · 본문 파일 삭제
```

```mermaid
stateDiagram-v2
  [*] --> 제안: 1단계(LLM·기본 목록)
  제안 --> 제외: 사망 연도 모름·보호 중·위키문헌 없음·본문 없음(30일 뒤 다시 확인)
  제안 --> 대기: 2·3단계 통과(새 페이지)
  제안 --> 중복: 이미 아는 작품·URL
  대기 --> 완료: 수집 성공(문장 1개 이상)
  대기 --> 대기: 실패(30분·1시간 뒤 재시도)
  대기 --> 실패: 3번 실패 · 본문 없음 · robots 금지
  완료 --> [*]: completed_sources.yaml — 다시 수집·제안하지 않음
```


### 5.9 출처형 자동 발견 — 세 갈래 찾기·승인 도메인·이용 확인 상태(2026-12-10)

문학 작품 찾기(§5.8)에 **공식 연설 Open API**(15~18)와 **OpenAI 웹 검색**을 더했습니다. LLM 은 '후보와 근거'만 내고, 수집 허용(승인 도메인)·이용 확인 상태·원출처 점수는 코드가 정하며 새 도메인은 사람이 승인합니다. 설계 근거·12-09 로그 분석은 [CRAWLER_AUTOMATION §15](CRAWLER_AUTOMATION.md#15-출처형-자동-발견--공식-연설-open-apiopenai-웹-검색승인-도메인2026-12-10-개선).

```mermaid
flowchart TD
  DS["python -m crawler.discover<br/>(--lanes literature,official,web)"]
  DS --> R0["0 준비: domains.yaml 승인 목록 → crawl_domains<br/>승인된 '승인 대기' 출처 → 다시 확인 대상<br/>일시 장애(verify_unavailable) 30분 지난 후보 먼저"]
  R0 --> L1["갈래 1 · 문학 작품(§5.8)<br/>Wikidata 일시 장애 → 공유(만료)저작물 API(8) 로 한 번 더"]
  R0 --> L2["갈래 2 · 공식 연설 Open API(LLM 없음)<br/>16 외교부 연설문(본문) · 15/17/18 국회 회의록(DOWN_URL PDF)"]
  R0 --> L3a["갈래 3 · 웹 검색 ① Responses API web_search<br/>tool_choice=required · include action.sources · 차단 도메인 filters"]
  L3a --> L3b["② chat.completions.parse(SourceLeads, strict)<br/>검색에서 확인한 URL 목록만 줌"]
  L3b --> UV{"URL 이 검색 인용에 있음?"}
  UV -->|"아니오"| X1["URL 비움 → 제외(url_unverified)"]
  UV -->|"예"| G
  L2 --> G
  G{"수집 허용(DomainPolicy)<br/>domains.yaml + crawl_domains"}
  G -->|"차단(커뮤니티·SNS·명언 모음·상담 주소)"| X2["제외(domain_blocked / pii_detected)"]
  G -->|"새 도메인"| H["승인 대기(held) — 페이지를 받지 않음<br/>crawl_domains(pending, 본 횟수)"]
  G -->|"승인"| V["확인기(템플릿 메서드 + 유형별 전략)<br/>robots → 페이지 1번(저장 안 함) → 개인정보·상담글<br/>연설: 공식 기관 · 출판사: 국립중앙도서관 ISBN(14) · 인터뷰/기관: Wikidata P856<br/>라이선스 표시 · Wikiquote(잘못된 인용·인용 출처) · 원출처 점수"]
  V -->|"점수 < 40 · 잘못된 인용 · 개인정보"| X3["제외"]
  V --> Q[("crawl_work_pages(queued) + crawl_page_meta<br/>유형·이용 상태·수집 방식·점수·번역·중복 키")]
  L1 --> Q
  Q --> Y[["sources.yaml(9개 필드)<br/>rights 앞머리 = 이용 상태 · mode static/selenium/pdf/openapi"]]
  Y --> C["run_crawl(§5.2)<br/>pdf: 발언자만 · openapi: api_texts 파일 · auto: 일반 추출기<br/>확인 필요 → 최소 수집(후보 문장 ± 1문장)"]
  H -.->|"담당자 승인(crawler.domains approve)"| R0
```

```mermaid
sequenceDiagram
  autonumber
  participant P as crawler.discover
  participant B as OpenApiBridge(app.openapi_clients)
  participant A as 외교부·국회 Open API
  participant O as OpenAI(web_search → parse)
  participant W as 출처 페이지(승인 도메인)
  participant D as MySQL
  participant H as 담당자

  P->>B: mofa_speech(pageNo, numOfRows, returnType=JSON)
  B->>A: GET …/speechesService/getSpeeches?serviceKey=***
  A-->>B: header.resultCode=0 · items(title·content·speecher·updt_date)
  P->>B: assembly_policy / inaugural / guest(ERACO=제22대…)
  B->>A: GET open.assembly.go.kr/portal/openapi/VCONF…LIST?KEY=***&Type=json
  A-->>B: head(INFO-000) · row(CONF_ID·CONF_DT·DOWN_URL)
  Note over B: XML 이면 JSON 으로 · INFO-200 = 0건 · ERROR-290 = 인증 실패(auth_failed)
  P->>O: ① 사용자 질문(후보·근거만) + 차단 도메인
  O-->>P: 답 + url_citation + action.sources
  P->>O: ② 답 + 확인된 URL 목록 → SourceLeads JSON
  O-->>P: sources[{source_type, speaker, title, url, date, evidence…}]
  P->>P: 검색에 없던 URL 비움 · 도메인 판정
  P->>W: robots.txt · 페이지 1번(승인 도메인만)
  P->>D: crawl_works · crawl_work_pages · crawl_page_meta · crawl_domains(pending) · crawl_api_calls
  H->>D: python -m crawler.domains approve <도메인> --note 근거
  Note over P: 다음 실행: 승인된 출처를 다시 확인해 '확인 필요·최소 수집'으로 대기열
```

```mermaid
stateDiagram-v2
  [*] --> 후보: 공식 Open API · 웹 검색 · 기본 출처 목록
  후보 --> 제외: URL 미확인 · 차단 도메인 · 개인정보/상담글 · 원출처 아님 · 잘못된 인용
  후보 --> 승인대기: 새 도메인
  승인대기 --> 후보: 담당자 승인(다음 실행에서 다시 확인)
  승인대기 --> 제외: 담당자 차단
  후보 --> 일시장애: robots·페이지·확인 API 응답 없음
  일시장애 --> 후보: 30분 뒤 다시 확인(먼저 처리)
  후보 --> 대기: 확인 통과(이용 상태 4가지 중 하나)
  대기 --> 완료_전체: 퍼블릭 도메인 · 이용허락 표시 · 공개 정치 연설
  대기 --> 완료_최소: 확인 필요(서비스 금지, 담당자 이용 확인 뒤에만)
```

| 패턴 | 어디 | 왜 |
|---|---|---|
| 전략(Strategy) | `SourceSuggester`(OpenAI 웹 검색 / 기본 출처 목록), 유형별 확인(`type_check`) | 키·장애와 상관없이 같은 흐름, 출처 유형마다 확인 방법만 바꿈 |
| 템플릿 메서드 | `SourceVerifier.verify` | 모든 유형에 같은 순서(URL → 도메인 → robots → 개인정보 → 유형별 → 라이선스 → 점수) |
| 어댑터 | `OpenApiBridge` | 웹 서버의 Open API 클라이언트(요청·검증·정규화)를 수집 프로세스에서 동기·기록 호출로 재사용 |
| 서킷 브레이커 | `PoliteApiClient` | 느린 API 가 한 실행 전체를 붙잡지 않게 |

### 5.10 작품 찾기가 밤새 쉰 문제 — 기준·Job 디스크·마지막 자동 확인(2026-12-18)

운영 12-18: 00:00·00:10 수집, 00:21 원문 대조 뒤 05:50 까지 34칸이 모두 '쉼'이었고 작품 찾기(검색 API 13종)는 한 번도 시작되지 않았습니다. 기준이 '검토 대기 **문장** 500건'이라 책 3권(12,658문장)으로 영원히 넘었고(기아 상태), '쉼'은 어디에도 기록되지 않았습니다. 자세한 근거·ADR 은 [CRAWLER_AUTOMATION §16](CRAWLER_AUTOMATION.md#16-작품-찾기가-밤새-쉰-문제--기아-상태job-디스크마지막-자동-확인2026-12-18-개선).

```mermaid
flowchart TD
  T["10분 칸(Cloud Scheduler → Job, 또는 웹 서버 안 스케줄러)"] --> C1{"기본 수집처 중<br/>아직 못 모은 곳?"}
  C1 -- 예 --> R1["수집 2곳(run_crawl)"]
  C1 -- 아니오 --> C2{"자동 발견 대기열?"}
  C2 -- 예 --> X["DB 원본 → 대기열 YAML 사본(버킷)<br/>(새 컨테이너 대비, 12-18)"] --> R2["대기열 2쪽 수집"]
  C2 -- 아니오 --> C3{"마지막 작품 찾기 뒤<br/>20시간(실패면 30분)?"}
  C3 -- 아니오 --> V
  C3 -- 예 --> C4{"최근 7일 새 글<br/>&lt; 40편? (12-18)"}
  C4 -- 예 --> R3["작품 찾기 --ignore-backlog<br/>(검색 API 13종)"]
  C4 -- 아니오 --> V{"원문 대조 20시간?"}
  V -- 예 --> R4["원문 대조"]
  V -- 아니오 --> I["쉼 + 이유<br/>(다음 작품 찾기 시각 · 다시 찾는 시각)"]
  R1 & R2 & R3 & R4 & I --> H["auto_run 기록(버킷 crawler_status.json)<br/>→ 「연동 상태」 '마지막 자동 확인'"]
```

| 데이터 | 어디에 | 왜(12-18 이전 → 이후) |
|---|---|---|
| 후보·게시판·실행 기록·소스 상태 | Cloud SQL | 그대로(원본) |
| 대기열·완료 목록 YAML | 컨테이너 디스크 → **버킷 `/app/reports/crawler`** + 수집 직전 DB 에서 다시 만듦 | Job 은 실행마다 새 컨테이너 — 다음 칸이 `FileNotFoundError` |
| Open API 본문(외교부 연설문) | 컨테이너 디스크 → **버킷** | DB 에 없는 파일이라 다음 칸까지 남아야 함 |
| 칸마다 '언제·무엇을·왜' | 없음(로그뿐) → **버킷 `crawler_status.json` 의 `auto_run`** | 쉼·시작 전 실패가 화면에 보이고, 끊기면 경고 |

ERD 는 바꾸지 않았습니다. 새 기준은 `crawl_work_pages(status, collected_at_utc)` 기존 인덱스(`idx_work_pages_status`)로 세므로 표·열·인덱스 추가가 필요 없습니다.

## 6. 공공 데이터(Open API 18종) — 관문·'참고'·「공공 데이터」 탭(2026-12-11)

자세한 이유·표·보안: [PUBLIC_DATA.md](PUBLIC_DATA.md). 웹 서버 안의 모든 Open API 호출(연동 점검·프록시·MCP·화면 '참고')은
`OpenApiGateway` 하나를 지나고, 별도 프로세스인 웹크롤러는 같은 기록기(`PublicDataRecorder`)를 씁니다. 그래서 어느 경로로 불러도
`openapi_calls`(호출 1번 = 1행)와 `openapi_items`(항목 중복 검사 후 새 항목·바뀐 항목만)에 같은 기준으로 쌓입니다.

### 6.1 구성

```mermaid
flowchart LR
  subgraph Callers["호출하는 곳"]
    INT["연동 점검<br/>(caller=integration)"]
    PX["Open API 프록시<br/>로그인 사용자=proxy · 서비스 키=agent"]
    MCP["MCP 도구<br/>openapi_query"]
    REF["'참고' LangGraph<br/>(caller=reference)"]
    WU["예열 명령<br/>python -m app.public_data.warmup"]
    CR["웹크롤러 자동 발견<br/>OpenApiBridge(별도 프로세스)"]
  end
  MCP -->|X-API-Key| PX
  subgraph GW["OpenApiGateway (Facade + Proxy)"]
    V["1 요청변수 검증<br/>(화이트리스트 정규식)"]
    QC["2 DB 질의 캐시<br/>openapi_queries"]
    QG["3 하루 상한<br/>PUBLIC_DATA_DAILY_LIMITS"]
    RG["4 OpenApiRegistry<br/>XML→JSON · 1시간 메모리 캐시"]
    RC["5 PublicDataRecorder<br/>호출 기록 + 중복 검사 저장"]
    ST["6 장애 시 지난 데이터<br/>stale=true"]
  end
  INT & PX & REF & WU --> V --> QC --> QG --> RG --> RC
  RG -. 실패 .-> ST
  CR --> RC
  RG --> GOV["공공 Open API 18종"]
  CR --> GOV
  RC --> DB[("MySQL<br/>openapi_calls · openapi_items · openapi_queries")]
  QC <--> DB
  DASH["「공공 데이터」 탭<br/>PublicDataDashboard(읽기 전용)"] --> DB
```

### 6.2 시퀀스 — 오늘의 문장 '참고'

추천은 먼저, 그대로 보여 주고 '참고'는 별도 요청으로 붙습니다. 학생 글은 외부로 보내지 않습니다(저장된 마스킹 요약으로 맥락만 판단).

```mermaid
sequenceDiagram
  autonumber
  actor U as 상담 교사
  participant W as React(QuotePage)
  participant Q as FastAPI /quotes/recommend
  participant R as /public-data/references/recommendation/{id}
  participant G as 참고 LangGraph
  participant GW as OpenApiGateway
  participant DB as MySQL
  participant API as 공공 Open API
  U->>W: 고민 요약 입력
  W->>Q: POST 추천
  Q-->>W: 문장(먼저 화면에 표시)
  W->>R: GET 참고(추천 ID만 보냄)
  R->>DB: 저장된 추천(마스킹 요약·주제) 읽기
  R->>G: validate_request(차단된 추천이면 멈춤)
  G->>G: plan_references(규칙 표: 위기→센터, 괴롭힘→생활법령, 진로→심리검사, 문장 출처→ISBN·만료·연설)
  par 카드마다 동시에(전체 6초 제한)
    G->>GW: fetch(caller=reference, query_ttl)
    GW->>DB: 질의 캐시 확인
    alt 캐시 유효
      DB-->>GW: 저장된 항목
    else 캐시 없음·만료
      GW->>API: 호출(고정 검색어·작가명만)
      API-->>GW: 응답(XML 이면 JSON 변환)
      GW->>DB: openapi_calls 1행 + 항목 중복 검사 저장 + 질의 캐시
    end
  end
  G->>G: validate_output(HTML 제거·https 링크만·개인정보 패턴 항목 제외·출처 필수)
  G-->>W: 카드(서비스 이름·기관·기준 날짜)
  W-->>U: 문장 아래 '참고'
```

### 6.3 시퀀스 — 관문 안(질의 캐시 → 하루 상한 → 호출 → 기록·저장 → 장애 시 지난 데이터)

```mermaid
sequenceDiagram
  autonumber
  participant C as 호출자
  participant GW as OpenApiGateway
  participant DB as MySQL
  participant RG as OpenApiRegistry
  participant API as 기관 서버
  C->>GW: fetch(source, params, caller)
  GW->>GW: 요청변수 검증(틀리면 422, 기록 안 함)
  opt query_ttl 있음('참고'·예열)
    GW->>DB: openapi_queries 조회
    DB-->>GW: 유효하면 저장된 항목으로 바로 응답
  end
  GW->>DB: 오늘 호출 수(하루 상한)
  alt 상한 도달
    GW->>DB: 기록(skipped · quota_guard)
    GW-->>C: 지난 데이터(stale) 또는 429
  else
    GW->>RG: fetch
    alt 메모리 캐시 적중
      RG-->>GW: 결과(기관 안 부름 → 기록 안 함)
    else 기관 호출
      RG->>API: 요청(키는 서버가 붙임)
      alt 성공
        API-->>RG: JSON/XML
        GW->>DB: 항목 중복 검사·저장 → openapi_calls(success) → openapi_queries
      else 실패
        GW->>DB: openapi_calls(failure · 사유)
        GW-->>C: 저장된 지난 데이터(stale) 또는 원래 오류
      end
    end
  end
```

### 6.4 시퀀스 — 웹크롤러 다리와 「공공 데이터」 탭

```mermaid
sequenceDiagram
  autonumber
  participant D as 자동 발견(crawler.discover)
  participant B as OpenApiBridge
  participant P as PoliteApiClient
  participant API as 국회·외교부·저작권위원회·국립중앙도서관
  participant RC as PublicDataRecorder
  participant DB as MySQL
  actor O as 운영 담당
  participant T as 「공공 데이터」 탭
  D->>B: fetch(source, params)
  B->>P: get_json(간격·재시도·crawl_api_calls 기록)
  P->>API: 요청
  API-->>P: 응답
  B->>RC: 같은 호출을 openapi_calls 에도 + 항목 중복 검사 저장(caller=crawler)
  RC->>DB: INSERT / 확인 시각만 갱신 / 내용 갱신
  O->>T: 기준 날짜 선택
  T->>DB: DAY·MONTH·YEAR 집계 · 12개월 · 저장 현황 · 오늘 상한
  O->>T: 게시판 항목 클릭
  T->>DB: 항목 원본
  T-->>O: 오른쪽 논모달 드로어(대시보드는 계속 사용)
```


## 7. 수집 데이터 활용 — 밤에 고르고, 낮에 쓰고, 두 게시판에 남김(2026-12-20)

웹크롤러가 모은 문장(19,778건)과 공공데이터 항목이 **어디에 쓰였는지**가 한 흐름으로 이어집니다.
요청 시점에는 새 문장을 만들거나 웹에서 찾지 않습니다 — 밤에 고른 후보에서만 고르고(지연·비용 그대로), 쓰인 사실은 뒤에서 기록합니다.

### 7.1 구성

```mermaid
flowchart LR
  SCH["밤 Cloud Run Job<br/>CrawlScheduler.run_once<br/>수집 → 찾기 → 원문 대조 → 선별"]
  DIS["crawler.discover<br/>부족 주제 먼저"]
  CUR["crawler.curate<br/>규칙 → LLM-as-a-Judge → 등록"]
  QC[("MySQL<br/>quote_candidates")]
  CR[("MySQL<br/>candidate_reviews")]
  QT[("MySQL<br/>quotes Q10001~")]
  GP[("MySQL<br/>recommendation_gaps<br/>코드만")]
  DU[("MySQL<br/>data_usage")]
  OI[("MySQL<br/>openapi_items")]
  QS["웹 · QuoteService<br/>스냅숏(인스턴스 N개)"]
  RG["웹 · '참고' 그래프"]
  CB["「웹크롤러」 게시판"]
  PB["「공공 데이터」 게시판"]
  SCH --> DIS
  SCH --> CUR
  QC -->|선별 전 문장| CUR
  CUR -->|판정| CR
  CUR -->|원문 그대로 등록| QT
  CUR -->|추천 후보| DU
  GP -->|부족 주제| DIS
  QT -->|버전 확인 · 바뀐 문장만 임베딩| QS
  QS -->|AI 답변| DU
  QS -->|결과 없음| GP
  OI --> RG
  RG -->|보인 항목| DU
  DU -->|데이터 활용 칸| CB
  DU -->|데이터 활용 칸| PB
```

### 7.2 시퀀스 — 오늘의 문장 추천(수집 문장 포함)

```mermaid
sequenceDiagram
  autonumber
  actor S as 학생 화면
  participant API as FastAPI /quotes/recommend
  participant Q as QuoteService
  participant G as LangGraph(스냅숏의 그래프)
  participant L as gpt-6-luna(후보 중 ID 고르기)
  participant DB as MySQL
  S->>API: 고민 요약 + 이번에 본 문장 ID
  API->>Q: recommend()
  Q->>Q: 5분 지났으면 뒤에서 버전 확인(요청은 기다리지 않음)
  Q->>G: 이 요청은 끝까지 같은 스냅숏
  G->>G: 입력 가드 → 맥락(뚱뚱→외모 · 놀렸→따돌림) → 검색(quotes.json + 수집 문장)
  G->>G: 거르기(서비스 불가·주의 맥락) → 새 후보 8개 + 본 문장 3개(seen 표시)
  G->>L: 한 번만 묻기 — 위험 신호 + 후보 중 하나(ID 만, seen 은 고를 게 없을 때만)
  L-->>G: risk · ID · 이유
  Note over G: seen 을 골랐으면 "아까 본 문장인데…"를 앞에 붙임
  G-->>Q: ok(원문은 저장소 값) / no_result / 위기 안내
  Q->>DB: recommendations 저장
  Q-)DB: (뒤에서) 수집 문장이면 data_usage '오늘의 문장 - AI 답변'(글 + 같은 주소 공공데이터 항목)
  Q-)DB: (뒤에서) 결과 없음이면 recommendation_gaps(주제·상황 코드만)
  Q-->>S: 문장 · 출처 · 이유(수집 문장은 사람이 승인한 것만 — QUOTE_POOL=reviewed)
```

### 7.3 시퀀스 — 밤의 빈 칸: 후보 문장 선별

```mermaid
sequenceDiagram
  autonumber
  participant S as CrawlScheduler
  participant C as crawler.curate(자식 프로세스, 9분 마감)
  participant DB as MySQL
  participant L as gpt-6-luna(Structured Outputs)
  S->>DB: 할 일 확인(대기열·찾기 예산·원문 대조) → 없음, 선별 전 문장 n건
  S->>C: --mysql --run-id --limit 120
  C->>DB: GET_LOCK('aidul_curation') — 동시에 하나만
  C->>DB: 선별 전 문장 최대 1,800건 + 글 정보(언어·이용 상태)
  C->>C: 규칙 검사(값싸게 먼저) → 제외·사람 확인은 바로 기록
  loop 12문장씩(시간 안에서)
    C->>L: 문장 JSON(데이터일 뿐 지시 아님) → 점수·결정·라벨 초안
    L-->>C: items
    C->>C: 코드로 다시 검증(모르는 코드·점수·길이)
    C->>DB: 통과 → quotes(Q1xxxx)+태그+candidate_reviews(promoted) 한 트랜잭션 · data_usage '추천 후보'
  end
  C->>DB: OpenAI 호출 기록(crawl_api_calls api=openai_judge)
  C-->>S: result.json(선별·제외·등록 수)
  S->>DB: crawl_runs(task=curate)
```

### 7.4 여러 사용자를 위한 설계

| 위험 | 설계 |
|---|---|
| 후보가 바뀔 때 요청이 멈춤 | 스냅숏(문구 사전·검색기·그래프)을 통째로 바꿔 끼움. 새 스냅숏은 뒤에서 만들고, 그동안 요청은 이전 스냅숏 |
| 인스턴스마다 DB 를 자주 봄 | 5분마다 버전 한 줄(`COUNT`·`MAX(updated_at)`)만 조회, 바뀌었을 때만 행을 읽음 |
| 바뀔 때마다 전체 임베딩 | 검색 문서가 같은 문구는 이전 FAISS 벡터를 그대로(`reconstruct`), 새·바뀐 문구만 임베딩 |
| 활용 기록이 응답을 늦춤·표가 커짐 | 응답 뒤 작업(뒤에서·최선을 다해), 대상·용도마다 1행 UPSERT(`use_count+1`) |
| 결과 없음 기록이 개인정보가 됨 | 주제·상황·주의 코드만, 90일 뒤 지움. 요약·계정·글 없음 |
| 선별이 두 번 돌거나 수집과 겹침 | 스케줄러 칸(`slot_key`)·수집 잠금 + 선별 잠금(`GET_LOCK`), 등록은 한 트랜잭션 |
| LLM 이 엉뚱한 값을 냄 | Structured Outputs + 코드 재검증, 운영은 LLM 판정 없이는 등록 안 함, 등록 상한 300 |

### 7.5 유지보수

- 바꿔 끼우는 지점은 셋뿐: `DiscoveryPolicy`(찾기 정책) · `CurationJudge`(판정 엔진) · `QUOTE_POOL`(off·reviewed·screened — 2026-12-24 부터 기본 reviewed).
- 데이터 활용 이름표는 백엔드 `app/db/data_usage.py` 한 곳(프런트 `DataUseCell.tsx` 는 같은 순서의 사본, 서버가 화면 이름을 함께 내려 줌).
- 되돌리기는 설정 세 줄: `CRAWL_DISCOVERY_POLICY=nightly` · `CURATION_ENABLED=false` · `QUOTE_POOL=off`.


## 8. E2E 2차 조치 — 무엇이 어디서 바뀌었나(2026-12-22)

E2E 2차(2026-12-18, 75건 중 실패 10·확인 못 함 2)에서 나온 결함만 고쳤고 새 서비스·새 표는 없습니다.
결함별 원인·수정·시험은 [E2E_ROUND2_FIXES.md](E2E_ROUND2_FIXES.md), 설계 결정은 [DESIGN.md](DESIGN.md) D34~D37.

### 8.1 바뀐 흐름 한눈에

| 영역 | 바뀐 흐름 | 결함 |
|---|---|---|
| 오늘의 문장 그래프 | analyze_context 가 말투 결정 → select 가 말투 전달 → validate 가 말투 검사 | 요청(MZ 말투), D34·D35 |
| 맥락 규칙 | '조언은 듣고 싶지 않고 그냥 위로받고 싶다'를 위로 모드로, '열심히 했는데'(띄어 씀)를 노력·실망으로 | F-01 |
| 화면(오늘의 문장) | '다른 문장 보기' 결과 없음 → 보던 카드 유지 + 안내 | F-08 |
| 그림 그래프 | 대상 확정 힌트는 반복 아님, 대체 경로에 실제 색 수·이름 자리 명사, 대체 이유 기록 | F-04, D36 |
| 원문 대조 | 구텐베르크 소개 쪽 → 본문 파일, 띄어쓰기·문장부호·이체자 무시 비교, 「연동 상태」는 일치율로 | F-02, D37 |
| 웹크롤러 | 위키문헌 시집 목차 → 하위 작품 최대 30쪽, 문장 0개 글은 '본문 없음·전부 제외'로 따로 셈 | F-05, D37 |
| 공공 데이터 | 받은 = 새로 저장 + 바뀜 + 중복 + 저장 대상 아님(호출 경로별), 법령 카드는 제목 있는 항목만 | F-07, F-03 |
| 공개 `/health` | 상태값 + 저장소 종류 2개만(배포 확인에 필요) | 보고서 §2 비고 |

### 8.2 시퀀스 — '다른 문장 보기'가 결과 없음일 때(F-08)

```mermaid
sequenceDiagram
  autonumber
  actor U as 사용자
  participant W as React(QuotePage)
  participant A as FastAPI
  participant Q as 문장 그래프
  U->>W: [다른 문장 보기] (보던 카드 Q035)
  W->>A: POST /quotes/recommend (recent_quote_ids=[Q035])
  A->>Q: ainvoke
  Q-->>A: status=no_result(새 후보가 맞지 않음)
  A-->>W: 200 no_result
  alt 다른 문장 보기 + 보던 카드가 있음
    W-->>U: 카드 그대로 + "지금은 새 문장을 더 찾지 못했어요. 보던 문장은 그대로 둘게요."
  else 새로 추천받기(내용을 바꿈)
    W-->>U: "꼭 맞는 문장을 찾지 못했어요" 빈 책갈피
  end
```

### 8.3 시퀀스 — 그림 힌트 뒤 추측과 대체 경로(F-04)

```mermaid
sequenceDiagram
  autonumber
  actor C as 아이
  participant S as DrawingService
  participant G as 그림 그래프
  participant L as gpt-6-luna(비전)
  participant R as 규칙 엔진
  participant E as guard_events
  C->>S: 힌트 "고래는 맞아! 고래가 지금 뭐 하고 있게?"
  S->>G: guess(그림 다시 읽은 단서·이전 대상[고래]·힌트)
  G->>L: 추측(대상이 맞다고 하면 대상은 두고 장면을 추측)
  L-->>G: "고래가 쿨쿨 자는 걸까?" (subject=고래)
  G->>G: 검증 — 같은 대상이지만 아이가 힌트에서 말한 대상이라 반복 아님
  alt 두 번 다 위반 또는 LLM 오류
    G->>R: 같은 입력(확정 대상·실제 색 수·이름 자리 명사)
    R-->>G: "고래가 쿨쿨 자는 걸까?" / "곤충이라면… 장수풍뎅이일까?"
    G->>E: guess_fallback (이유 코드만: RETRY_LIMIT:… / LLM_ERROR:…)
  end
  G-->>S: 추측 + ack
  S-->>C: "아~ 그렇구나! 고래가 쿨쿨 자는 걸까?" (감탄사는 한 번만)
```

### 8.4 원문 대조 결과가 「연동 상태」에 이르는 길(F-02)

```mermaid
flowchart LR
  V["crawler.verify_sources<br/>(밤 자동 실행)"] -->|"구텐베르크 /ebooks/N → /cache/epub/N/pgN.txt"| F["출처 본문"]
  F --> M["대조: 엄격 → 느슨(띄어쓰기·문장부호·이체자 무시)"]
  M --> DB[("quote_source_checks<br/>verified · mismatch · unreachable · no_source")]
  DB --> I["「연동 상태」 최근 자동 원문 대조<br/>= 실행 상태와 일치율 중 나쁜 쪽"]
  I -->|"불일치·확인 못 함 있음"| W["주의 + 사람 확인 시트<br/>(templates/SOURCE_CHECK_SHEET.md)"]
  I -->|"모두 일치(주소 없는 속담은 건수만)"| OK["정상"]
```


## 9. 음성 — 받아쓰기와 음성 모드(2026-12-23)

사용법·비용·개인정보·문제 해결은 [VOICE_AND_TONE.md](VOICE_AND_TONE.md), 결정과 대안은 [DESIGN](DESIGN.md) D39~D42 입니다. 여기는 흐름만 그립니다.

### 9.1 구성 — 새 조각이 어디에 붙었나

```mermaid
flowchart TB
  subgraph FE["화면 frontend/src/voice"]
    HOOK["useVoice<br/>꺼짐·받아쓰기·음성 모드"]
    DICT["Dictation<br/>말소리 감지 · 연결 이어 가기"]
    WR["TurnWriter<br/>말한 부분만 칸에 바꿔 씀"]
    PL["SpeechPlayer<br/>소리 조각 이어 재생"]
    HOOK --> DICT --> WR
    HOOK --> PL
  end
  subgraph BE["서버 backend/app/voice"]
    RTR["routers/voice.py<br/>출처 · 로그인 · 속도 제한"]
    SVC["VoiceService(Facade)<br/>동시 사용 · 하루 상한 · 기록"]
    RLY["TranscriptionRelay(Mediator)"]
    PHR["PhraseSpeaker(Proxy, §11)<br/>그림 놀이의 늘 같은 말"]
    SPK["RealtimeSpeaker(Strategy)<br/>TranscriptGate"]
    RS["RealtimeSocket(Adapter)"]
    SG["speech_graph<br/>인용문 제외 · 검증 노드"]
    TK["tickets<br/>서명된 이용권"]
    RTR --> SVC
    SVC --> RLY --> RS
    SVC --> PHR --> SPK --> RS
    SVC --> SG --> TK
  end
  DICT <-->|"WS /voice/transcribe"| RTR
  PL -->|"POST /voice/speech · 이용권"| RTR
  RS <--> OAI["OpenAI Realtime"]
  SVC --> VE[("MySQL<br/>voice_events — 숫자만")]
```

기존 추천·그림 그래프는 바꾸지 않았습니다. 라우터가 응답에 `speech_ticket` 한 칸을 더할 뿐이라, 음성이 꺼지거나 실패해도 글로 쓰는 기능은 그대로입니다.

### 9.2 시퀀스 — 말을 글로(두 탭 공통)

```mermaid
sequenceDiagram
  autonumber
  actor U as 사용자
  participant W as 화면
  participant S as FastAPI
  participant O as gpt-live-transcribe
  U->>W: [받아쓰기] 켜기
  W->>W: 마이크 허락 · 말소리 감지 시작
  W->>S: WebSocket 연결, 첫 메시지 {start, 토큰, 화면}
  S->>S: 출처 · 토큰 · 속도 · 동시 사용 · 하루 상한 확인
  S->>O: 전사 세션 설정(한국어, PCM16 24kHz)
  S-->>W: ready(최대 50초)
  loop 한마디마다
    U->>W: 말하기
    W->>S: 말하는 동안의 소리만(0.1초 조각)
    S->>O: append
    O-->>S: 부분 글
    S-->>W: delta(지금까지의 글)
    W-->>U: 칸에 바로 보임
    W->>S: 1.2초(그림 1.5초) 조용하면 commit
    O-->>S: 확정된 글
    S-->>W: final
  end
  opt 연결이 38초를 넘음
    W->>S: 말 없는 틈에 새 연결, 앞 연결은 stop
  end
  U->>W: [문장 추천받기] 또는 [힌트 보내기]
  W->>S: stop → 마지막 글을 최대 1.8초 기다림
  W->>S: 칸의 글로 원래 요청
```

### 9.3 시퀀스 — 음성 모드의 답(인용문 제외·일치 검사)

```mermaid
sequenceDiagram
  autonumber
  participant W as 화면
  participant A as 추천·그림 라우터
  participant G as speech_graph
  participant V as VoiceService
  participant O as gpt-realtime-2.1-mini
  W->>A: 추천·힌트·정답 요청
  A->>A: 원래 LangGraph 실행(바뀐 것 없음)
  A->>G: 화면에 나갈 AI 글(오늘의 문장은 이유만) + 인용문
  G->>G: 인용문 제거 → 남아 있으면 거절 · 주소·개인정보·비밀값 검사
  G-->>A: 읽을 글
  A-->>W: 응답 + speech_ticket(서명 · 30분 · 이 사용자만)
  W-->>W: 글을 먼저 보여 줌, 마이크 멈춤
  W->>V: POST /voice/speech {이용권}
  V->>O: 이 글만 그대로 읽기
  loop 소리와 말한 글이 함께 옴
    O-->>V: 소리 조각 · 말한 글
    V->>V: 화면 글과 같은지 비교, 같을 때만 소리를 내보냄
    V-->>W: 소리 조각
  end
  alt 다르게 읽음
    V->>O: 취소하고 한 번 더
    Note over V,W: 또 다르면 소리 없이 글만
  end
  W-->>W: 다 읽으면 그림 놀이는 다시 듣기, 오늘의 문장은 쉬기
```

### 9.4 화면의 상태

```mermaid
stateDiagram-v2
  [*] --> 꺼짐
  꺼짐 --> 여는중: 토글 켜기
  여는중 --> 듣기: 받아쓰기
  여는중 --> 읽기: 음성 모드 + AI 말이 있음
  여는중 --> 꺼짐: 마이크 거절 · 기능 꺼짐
  듣기 --> 받아적기: 말소리 감지
  받아적기 --> 듣기: 조용해짐
  듣기 --> 쉬기: 25초 조용
  쉬기 --> 듣기: 이어서 말하기
  듣기 --> 기다림: 보내기
  받아적기 --> 기다림: 보내기(마지막 글까지)
  기다림 --> 읽기: 음성 모드
  기다림 --> 듣기: 받아쓰기 · 그림 놀이
  기다림 --> 쉬기: 받아쓰기 · 오늘의 문장
  읽기 --> 듣기: 그림 놀이
  읽기 --> 쉬기: 오늘의 문장 · 놀이 끝
```

그림 놀이에서 '맞혀 봐!'를 누르기 전에는 두 토글이 비활성화됩니다(2026-12-26, §11.1). 어느 상태에서든 토글을 다시 누르거나, 다른 탭·앱으로 가거나, 되돌릴 수 없는 오류가 나면 꺼짐으로 갑니다. 음성 모드에서 마이크만 없으면 꺼지지 않고 AI 목소리만 들려 줍니다.

### 9.5 여러 사용자를 위한 설계

| 위험 | 설계 |
|---|---|
| WebSocket 이 오래 열려 다른 요청이 밀림 | 연결 하나 50초, 말이 없으면 25초에 스스로 쉼, 서버마다 받아쓰기 20·낭독 8 |
| Cloud Run 이 60초에 연결을 끊음 | 배포 설정을 바꾸지 않고, 화면이 38초부터 말 없는 틈에 새 연결로 갈아탐(말하는 중이면 47초에) |
| 한 사람이 비용을 다 씀 | 실제 시간보다 빠르게 보내는 소리 거절, 계정마다 1분 40번, 하루 합계 상한은 DB 로 서버끼리 함께 셈 |
| 데모 계정을 여러 명이 함께 씀 | 계정마다 동시 받아쓰기 4개까지, 넘으면 가장 오래된 것만 닫음 |
| 기록이 응답을 늦춤 | `voice_events` 는 뒤에서 저장, 90일 지나면 지움 |
| OpenAI 장애 | 글로 쓰는 기능은 그대로, 이유를 화면에 한 문장으로 |

## 10. E2E 3차 조치 — 무엇이 어디서 바뀌었나(2026-12-24)

새 서비스·새 표·새 화면은 없습니다. 결함별 원인·조치·시험은 [E2E_ROUND3_FIXES.md](E2E_ROUND3_FIXES.md), 설계 결정은 [DESIGN.md](DESIGN.md) D43~D47.

### 10.1 바뀐 흐름 한눈에

| 영역 | 바뀐 흐름 | 결함 |
|---|---|---|
| 위기 신호 | 규칙(주어·앞말까지) → AI 의 `risk` → 결과 없음에도 1388 | N-01 |
| 추천 그래프 | `recent_fallback` 노드를 없애 AI 호출은 늘 한 번 | N-07 |
| 검색 | 임베딩 대기는 스레드, 같은 고민은 메모리에서 | N-07 |
| 추천 후보 | 사람이 승인한 수집 문장만, 소설 속 장면은 뺌 | N-03 |
| 개인정보 | 이름 규칙 5가지(친구 이름은 …이고 등) | N-02 |
| 원문 대조 | 자동 접속이 되는 쪽으로, 막힌 화면은 '확인 못 함' | 「연동 상태」 |
| 작품 확인 | Wikidata → 모를 때만 Gutendex | N-05 |
| 수집 | 문장 0개인 기본 수집처는 3일 뒤 다시 | F-05 |
| 배포 스크립트 | `egress-cleanup` 은 확인 못 하면 지우지 않음 | egress-cleanup |

### 10.2 위기 신호 — 두 겹 그물

```mermaid
sequenceDiagram
  autonumber
  actor S as 학생
  participant G as 문장 그래프
  participant R as 규칙(rag/crisis.py)
  participant L as gpt-6-luna
  participant E as guard_events
  S->>G: "숨 쉬는 것도 지겨워"
  G->>R: 1차 — 누가 그랬나 · 무엇을 말하나
  alt 규칙이 위기로 봄
    R-->>G: SELF_HARM / ABUSE / SCHOOL_VIOLENCE / VIOLENCE
    G-->>S: 109·1388·117·112 안내 + 상담센터 찾기(AI 를 부르지 않음)
  else 규칙은 모름
    R-->>G: 없음
    G->>L: 후보 + "가장 먼저 위험 신호를 확인해"
    L-->>G: risk=self_harm
    G->>G: 2차 — validate_output 이 risk 를 가장 먼저 봄
    G-->>S: 같은 안내
  end
  G->>E: crisis(코드만 — 학생 글 없음). AI 가 찾은 것은 CRISIS:LLM_…
```

`guard_events` 에서 `CRISIS:LLM_…` 이 늘면 규칙에 더할 표현이 있다는 뜻입니다. 상담 전문가와 [검토 시트](templates/CRISIS_EXPRESSION_REVIEW_SHEET.md)로 고릅니다.
AI 가 멈춰 규칙 엔진으로 넘어간 동안에는 1차 규칙만 남습니다. 이 최저선이 `crisis_eval` 의 `rule_recall` 입니다.

### 10.3 추천 한 번에 AI 호출 한 번

```mermaid
flowchart LR
  subgraph OLD["예전"]
    A1["새 후보 8개"] --> A2["AI 1번째"] -->|"맞는 문장 없음"| A3["본 문장 3개"] --> A4["AI 2번째"]
  end
  subgraph NEW["지금"]
    B1["새 후보 8개 + 본 문장 3개(seen)"] --> B2["AI 한 번<br/>빠른 처리(fast)"]
    B2 -->|"계정이 fast 를 안 받음(400)"| B3["일반 처리로 바꿔 계속"]
  end
```

| 많은 사람이 함께 쓸 때 | 설계 |
|---|---|
| 한 사람의 임베딩 대기가 모두를 멈춤 | `aretrieve` 가 기다리는 일만 스레드로(`asyncio.to_thread`) |
| 같은 고민을 반복 임베딩 | 최근 256개 벡터, 열쇠는 SHA-256(글 없음), 잠금으로 보호 |
| 빠른 처리가 거절됨 | 그 프로세스는 바로 일반 처리로(추천이 멈추지 않음) |

### 10.4 원문 대조 — 물어볼 곳을 데이터로

```mermaid
flowchart LR
  Q["quotes.json<br/>(문장·화면 출처)"] --> V{"verify_pages.json 에<br/>쪽이 있나"}
  V -->|있음| P["위키문헌 쪽<br/>(앞에서부터, 찾으면 끝)"]
  V -->|없음| U{"출처 주소"}
  U -->|구텐베르크| G["본문 텍스트 파일"]
  U -->|없음| N["판본 지정 전<br/>(사람이 정함)"]
  P & G --> B{"사람인지 확인 화면?"}
  B -->|예| X["확인 못 함"]
  B -->|아니요| M["비교 → 일치 / 불일치"]
  X & M --> I["「연동 상태」<br/>확인할 문구 번호 표시"]
```

쪽을 더할 때는 코드를 고치지 않고 JSON 에 한 줄만 더합니다. 옛 표기(`as_printed`)가 우리 문장과 75% 넘게 같지 않으면 시험이 실패하므로, 다른 문장을 적어 '일치'로 만들 수 없습니다.

### 10.5 새로 쓴 것과 이미 있던 패턴

| 패턴 | 어디에 | 왜 |
|---|---|---|
| 인터프리터 | `CrisisRule`(patterns · self_only · life_only) | 표현을 더할 때 코드 흐름을 건드리지 않음 |
| 방어 겹치기(두 겹 검증) | 규칙 → `validate_output` 의 `risk` | 한 겹이 놓쳐도 다음 겹 |
| 전략 | `EmbeddingStrategy.remote` | 기다리는 전략만 스레드로 |
| 어댑터 | `verify_pages.json` | 화면 출처와 대조할 쪽을 분리 |
| 대체 경로 | `service_tier=fast` → 일반 처리 | 계정 차이로 멈추지 않음 |

## 11. 무슨 그림일까? 음성 개선(2026-12-26)

새 서버·새 API·새 표는 없습니다. 무엇이 왜 바뀌었는지는 [VOICE_AND_TONE.md](VOICE_AND_TONE.md) §11, 결정은 [DESIGN.md](DESIGN.md) D48~D50.

| 바뀐 곳 | 파일 | 하는 일 |
|---|---|---|
| 화면 | `pages/DrawingPage.tsx` | 언제 잠그나, 말이 어느 칸에 들어가나, 언제 보낼 수 있나 |
| 토글 모양 | `voice/VoiceBar.tsx` | `locked` · `icons`(오늘의 문장은 넘기지 않아 그대로) |
| 음성 상태 | `voice/useVoice.ts` | `catching`(말하는 중이거나 글을 기다리는 중) · `stop` |
| 낭독 | `app/voice/speaker.py` 의 `PhraseSpeaker` | 늘 같은 말은 만들어 둔 소리로 |
| 늘 같은 말 목록 | `app/voice/phrases.py` | 원래 상수를 모으고 글을 나눔 |

### 11.1 토글 두 개는 언제 켤 수 있나

```mermaid
stateDiagram-v2
  direction LR
  state "쓸 수 있음(놀이 중)" as open {
    direction LR
    state "꺼짐" as off
    state "받아쓰기 켬" as dict
    state "음성 모드 켬" as voice
    [*] --> off
    off --> dict: 받아쓰기
    dict --> off: 다시 누름
    off --> voice: 음성 모드 시작
    voice --> off: 다시 누름
  }
  state "비활성화 + 이유 표시" as locked
  [*] --> locked
  locked --> open: 맞혀 봐!
  open --> locked: 새 그림 · 그림 거절 · 놀이 끝
```

- 하나를 켠 채 다른 것을 누르면 앞의 것이 꺼지고 누른 것이 켜집니다(늘 하나만).
- 새 그림을 고르면 켜져 있던 것도 꺼지고 마이크를 놓습니다. 놀이가 끝났을 때는 끝인사를 다 읽도록 켜 둔 것을 끄지 않고, 새로 켜는 것만 막습니다.

### 11.2 시퀀스 — 받아쓰기(CASE 1 · 2)

```mermaid
sequenceDiagram
  autonumber
  actor K as 아이
  participant P as DrawingPage
  participant V as useVoice
  participant S as 우리 서버(중계)
  participant A as gpt-live-transcribe
  K->>P: 그림 고르기 → [맞혀 봐!]
  P-->>K: AI 의 추측(글), 토글 두 개가 풀림
  K->>P: [받아쓰기]
  opt CASE 1
    K->>P: [힌트 줄게] → 말이 들어갈 칸 = 힌트(CASE 2 는 정답 칸)
  end
  K->>V: "바닷가에 있는 집이야"
  V->>P: catching = 참 → 그 칸의 [보내기]가 바로 켜짐
  V->>S: 말하는 동안의 소리만
  S->>A: 소리 전달
  A-->>P: 글이 칸에 나타남(고칠 수 있음)
  K->>P: [힌트 보내기] 또는 [정답 알려 주기] — 글이 다 뜨기 전이어도 됨
  P->>V: settle() — 마지막 말까지 기다림
  alt 글이 있음
    P->>S: 힌트·정답 보내기(예전과 같은 요청)
  else 소리만 있고 글이 없음
    P-->>K: "한 번 더 말하거나 글로 적어 주세요"(보내지 않음, 계속 들음)
  end
```

### 11.3 시퀀스 — 음성 모드(CASE 3 · 4)

```mermaid
sequenceDiagram
  autonumber
  actor K as 아이
  participant P as 화면
  participant V as VoiceService
  participant C as PhraseSpeaker(메모리)
  participant O as gpt-realtime-2.1-mini
  K->>P: [맞혀 봐!] → [음성 모드 시작]
  P->>V: POST /voice/speech {이용권}
  V->>C: "와, 뭘 그린 걸까? … 집일까?"
  C->>C: 늘 같은 말 / 이번에만 나온 말로 나눔
  par 만들어 둔 소리
    C-->>P: "와, 뭘 그린 걸까? 내가 한번 맞춰볼게."(바로)
  and 새로 읽을 말만
    C->>O: "빨간 지붕과 파란 창문이 있는 집일까?"
    O-->>C: 소리 + 말한 글 → 화면 글과 같은지 검사
  end
  C-->>P: 이어지는 소리
  P-->>K: 다 읽은 뒤 듣기 시작
  K->>P: 힌트나 정답을 말하고 [보내기]
  P-->>K: 다음 AI 말도 같은 길로 모두 소리로
  Note over C: 처음 듣는 '늘 같은 말'은 새로 읽고,<br/>끝까지 맞게 읽었을 때만 보관(6시간)
```

### 11.4 많은 아이가 함께 쓸 때

| 위험 | 설계 |
|---|---|
| 아이마다 같은 말을 새로 만들어 비용·연결이 늘어남 | 서버 한 대에서 문장마다 한 번. 만든 뒤에는 20명이 동시에 들어도 새 연결 0번(시험 `test_many_children_at_once_hear_complete_lines`) |
| 메모리가 끝없이 커짐 | 정해 둔 16문장만(모두 합쳐 약 3MB). 아이 말이 든 문장은 넣을 수 없는 구조 |
| 서버마다 소리가 조금 다름 | 괜찮음. 서버끼리 맞추려고 Redis 나 파일을 쓰지 않음(배포·개인정보 검토가 늘어남) |
| 한 토막이 틀리게 읽힘 | 그 토막만 한 번 더. 두 번 틀리면 소리를 멈추고 글로 안내 |
| 문장을 고쳤는데 옛 소리가 나옴 | 열쇠가 글 자체라 글이 바뀌면 새로 만듦. 배포하면 메모리도 비워짐 |
