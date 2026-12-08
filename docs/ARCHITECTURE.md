# 아키텍처와 시퀀스 다이어그램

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
    OA["Open API 프록시<br/>XML→JSON · TTL 캐시"]
  end
  MCPS["MCP 서버<br/>stdio / streamable-http"]
  SQL[("Cloud SQL<br/>MySQL 8")]
  R[("Memorystore<br/>Redis")]
  GCS[("Cloud Storage<br/>카드 결과")]
  LLM["OpenAI gpt-6-luna<br/>text-embedding-3-large"]
  KS["Kanana Safeguard<br/>(vLLM, 선택)"]
  GOV["공공 Open API 13종"]

  B -->|HTTPS · JWT| API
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
```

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
  IG -->|continue| AC[analyze_context<br/>주제·원하는 반응·주의 맥락·위기]
  AC -->|safety| SR
  AC -->|continue| RT[retrieve<br/>FAISS + BM25 + RRF]
  RT --> FC[filter_candidates<br/>검증 노드: 서비스 불가·최근 표시·주의 맥락 제외]
  FC -->|후보 없음/범위 밖| NR[no_result]
  FC -->|select| SQ[select_quote<br/>LLM 또는 규칙 엔진]
  SQ --> VO[validate_output<br/>검증 노드: ID 범위·가짜 인용·진단어·PII·URL]
  VO -->|retry 1회| SQ
  VO -->|done| E((END))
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
      Q->>R: 질의 임베딩 + BM25 → RRF → 태그 가중
      R-->>Q: 상위 20개
      Q->>Q: 필터(최근 표시·주의 맥락) → 후보 8개
      Q->>L: 후보 ID·태그만 전달, JSON 스키마로 1개 선택+이유
      L-->>Q: {quote_id, reason}
      Q->>Q: 출력 검증(ID ∈ 후보, 가짜 인용·진단어 없음)
      Q-->>A: status=ok, quote_id, reason
    end
    A->>D: 추천 저장(요약은 해시+마스킹본만)
    A-->>W: 200 RecommendResponse
  end
  W-->>U: 책갈피 카드(원문·저자·작품·출처·이유)
```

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

### 3.3 무슨 그림일까?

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

### 3.4 MCP 도구 호출

```mermaid
sequenceDiagram
  autonumber
  participant H as MCP 호스트(LLM 에이전트)
  participant M as 아이들 MCP 서버
  participant A as FastAPI 백엔드

  H->>M: initialize / tools/list
  M-->>H: 도구 11종 + instructions(생성 금지·위기 우선)
  H->>M: tools/call recommend_quote {summary, recent_quote_ids}
  M->>M: 입력 형식 검증(ID 정규식·길이)
  M->>A: POST /api/v1/quotes/recommend (X-API-Key, X-Request-ID)
  A-->>M: RecommendResponse(가드·그래프 동일 적용)
  M-->>H: structured result
  Note over M,A: 5xx·네트워크 오류는 지수 백오프 재시도, 4xx 는 친절한 ToolError 로 변환
```

## 4. 배포 구성(GCP)

| 구성 요소 | GCP 서비스 | 설정 |
|---|---|---|
| API + 정적 화면 | Cloud Run (gen2) | min 1 / max 10, 2 vCPU · 2 GiB, 동시성 40, CPU 항상 할당 |
| 이미지 저장소 | Artifact Registry (asia-northeast3) | 커밋 SHA 태그 |
| DB | Cloud SQL for MySQL 8.0 | 공개 IP 없이 Cloud SQL 커넥터(유닉스 소켓) |
| 세션·속도 제한 | Memorystore for Redis 7 | 서버리스 VPC 커넥터, private-ranges-only |
| 카드 결과 | Cloud Storage 볼륨 마운트 | 인스턴스 간 공유, 7일 수명 주기 삭제 |
| 비밀값 | Secret Manager | `--set-secrets` 로 주입, 이미지·저장소에 비밀값 없음 |
| CI/CD | Cloud Build | 테스트 → Bandit·pip-audit → 빌드 → 배포 |

스크립트: `deploy/gcp/deploy.sh`, 파이프라인: `deploy/gcp/cloudbuild.yaml`.
