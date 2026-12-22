# 공공 데이터(Open API 18종) — '참고' 화면 · 호출 기록 · 중복 검사 저장 · 「공공 데이터」 탭

작성: 2026-12-11 · 코드: `backend/app/public_data/`, `backend/app/graphs/reference_graph.py`, `backend/app/routers/public_data.py`,
`frontend/src/pages/PublicDataPage.tsx`, `frontend/src/components/PublicReferences.tsx`

## 0. 한 줄 요약

모든 Open API 호출이 **관문(OpenApiGateway) 하나**를 지나도록 바꿨습니다. 관문은 호출 1번을 `openapi_calls` 에 남기고,
응답 항목은 **항목마다 중복인지 먼저 검사**해 새 항목·내용이 바뀐 항목만 `openapi_items` 에 저장합니다.
오늘의 문장·무슨 그림일까? 화면에는 결과 아래에 **'참고'** 칸이 붙고, 카드마다 **Open API 서비스 이름·기관·기준 날짜**가 보입니다.
운영 계정에는 「공공 데이터」 탭(공공 데이터 수집 조회)이 생깁니다.

---

## 1. 18종을 어디에 쓰나 — 그리고 일부를 학생 화면에 쓰지 않는 이유

요청은 "모든 종류의 응답 데이터를 기능 안에서 활용"이었습니다. 그대로 하면 문제가 생기는 곳이 있어, 쓰는 곳을 세 층으로 나눴습니다.
**18종 모두 호출·기록·저장·대시보드에는 들어가고**, 학생·아이 화면에 직접 보이는 것은 그 화면 맥락에 맞는 것만입니다.

| 번호 | Open API 서비스 이름 | 학생·아이 화면('참고') | 운영 화면·도구 | 학생 화면에 쓰지 않는 이유 |
|---|---|---|---|---|
| 1 | KOSIS 공유서비스 | – | 탭·프록시·AI 에이전트 | 통계는 진단·낙인처럼 읽힐 수 있음 |
| 2 | 육아정책연구소_한국 아동 패널 설문 응답 데이터 제공 | – | 탭·프록시 | 제안서: 그림을 심리·발달로 해석하지 않음 |
| 3 | 육아정책연구소_한국영유아교육·보육패널조사 주요 통계 | – | 탭·프록시 | 같은 이유(발달 평가처럼 보임) |
| 4 | 성평등가족부_청소년 상담 청소년상태별 정신건강 문제 현황 정보 서비스 | – | 탭·프록시 | 상담 중인 학생에게 "정신건강 문제 n%"는 해로울 수 있음 |
| 5 | 성평등가족부_청소년 상담 청소년상태별 학업 및 진로 문제 현황 정보 서비스 | – | 탭·프록시 | 같은 이유 |
| 6 | 성평등가족부_청소년상담복지센터 | **오늘의 문장**: 위기·도움 요청·외로움 → 지역을 고르면 센터 목록 | 탭 | – |
| 7 | 한국청소년상담복지개발원_청소년1388 게시판 및 댓글상담 이용자 문제상태 현황 | – | 탭·프록시 | 통계 |
| 8 | 한국저작권위원회_공유(만료)저작물 서비스_GW | **오늘의 문장**: 문장 작가가 만료 목록에 있는지 | 웹크롤러 권리 근거 · 탭 | – |
| 9 | 한국직업능력연구원_커리어넷 직업정보 | **오늘의 문장**: 진로 고민 → 진로심리검사 · **무슨 그림일까?**: 직업 그림 → 주니어 직업정보 | 탭·프록시 | '진로 상담 사례(counsel)'는 개인 상담글이라 **저장하지 않음** |
| 10 | 법제처 국가법령정보 공유서비스 | – | 프록시·AI 에이전트·탭 | 법령 원문은 학생 상담 화면에 과함 |
| 11 | 법제처_생활법령검색조회 서비스 | **오늘의 문장**: 괴롭힘·학교폭력 맥락 → 생활법령 안내(고정 검색어) | 탭 | – |
| 12 | 생활법령검색조회(백문백답 법령명 검색) | – | 프록시·AI 에이전트·탭 | 옛 GW 서비스 종료 → 생활법령 기능 주소로 대체 |
| 13 | 생활법령검색조회(분류검색 목록) | – | 프록시·AI 에이전트·탭 | 같은 이유 |
| 14 | 국립중앙도서관 ISBN 서지정보 API | **오늘의 문장**: 문장이 나온 책(같은 작가 책만) | 웹크롤러 원출처 확인 · 탭 | – |
| 15 | 국회 국회사무처_외빈연설 포함 회의록 | **오늘의 문장**: 문장 출처가 그 연설이면 원문 기록 | 웹크롤러 후보 · 탭 | – |
| 16 | 외교부_연설문 | 같음 | 같음 | – |
| 17 | 국회 국회사무처_대통령취임연설 포함 회의록 | 같음 | 같음 | – |
| 18 | 국회 국회사무처_대통령시정연설 포함 회의록 | 같음 | 같음 | – |

**개선한 순서(요청 예시 대비)**

1. 추천·추측 결과는 **먼저, 그대로** 보여 줍니다. '참고'는 별도 요청으로 뒤에 붙고, 실패하면 칸만 숨깁니다(본 기능을 막지 않음).
2. 학생·아이가 쓴 글은 **외부 기관으로 보내지 않습니다.** 밖으로 나가는 값은 고정 검색어('학교폭력'), 고른 지역 이름,
   DB 에 있는 문장의 작가·작품명뿐입니다. 그림 놀이 단어는 서버에 저장된 주니어 직업 목록과 **서버 안에서만** 비교합니다.
3. 맥락 판단은 추천 때 저장한 **마스킹된 요약**을 다시 읽어 합니다(원문은 DB 에 없음).
4. 카드마다 '참고' 제목과 **출처: Open API 서비스 이름 · 기관 · Open API n번 · 기준 날짜 · 이용 조건**을 반드시 적습니다.
   서비스 이름·기관이 없는 카드는 검증 노드가 버립니다.

---

## 2. 아키텍처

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

- 웹 서버 안의 모든 경로(연동 점검·프록시·MCP·'참고')는 **관문 하나**를 지납니다. 웹크롤러는 다른 프로세스라 관문 대신 **같은 기록기**
  (`PublicDataRecorder`)를 씁니다. 그래서 어느 경로로 불러도 같은 표·같은 중복 기준으로 쌓입니다.
  (2026-12-18 오후) 운영 수집 이미지(`Dockerfile.crawler`)에는 이 기록기 파일(`app/public_data`)이 빠져 있어, 운영에서는 작품 찾기의 Open API 호출이 `crawl_api_calls` 에만 남고 이 표에는 남지 않았습니다(오류 없이 건너뛰게 짜여 있어 조용했음). 필요한 4개 파일을 이미지에 넣고 빌드 때 자기 점검(`python -m crawler.image_check`)으로 빠지지 않게 했습니다 — 새 이미지로 `deploy.sh crawler` 뒤 「공공 데이터」 탭의 호출 주체에 `crawler` 가 보입니다([사고 보고](incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md)).
- MySQL 이 아니면(개발 메모리 모드) 관문은 기록·저장 없이 예전처럼 호출만 합니다. 관문 준비가 실패해도 서버는 뜨고 프록시는 예전 경로로 동작합니다.

### 2.1 시퀀스 — 오늘의 문장 '참고'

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

### 2.2 시퀀스 — 관문 안(호출 1번)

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

### 2.3 시퀀스 — 웹크롤러 다리와 「공공 데이터」 탭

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

---

## 3. ERD(추가 표 3개)

```mermaid
erDiagram
  openapi_calls }o..o{ openapi_items : "source·dataset(논리 참조)"
  openapi_queries }o..o{ openapi_items : "item_ids JSON(논리 참조)"
  openapi_calls {
    bigint call_id PK
    datetime called_at_utc "인덱스(시간), (source, 시간)"
    varchar source "kosis_list … assembly_policy"
    varchar dataset "source(:kind)"
    varchar caller "integration·proxy·agent·reference·crawler·warmup"
    varchar status "success·failure·skipped"
    varchar reason "auth_failed·timeout·quota_guard…"
    smallint http_status
    int duration_ms
    varchar response_format "json·xml"
    varchar params_hash "키 뺀 요청변수 해시 앞 16자"
    int items "받은 항목"
    int new_items
    int changed_items
    int dup_items
    tinyint stale
  }
  openapi_items {
    bigint item_id PK
    varchar source
    varchar dataset "UNIQUE(dataset, item_key)"
    varchar item_key "기관 키 또는 h:내용해시"
    char content_hash "SHA1"
    varchar title
    varchar subtitle
    varchar url "https 만"
    char url_hash "인덱스(문장 출처로 원문 기록 찾기)"
    json payload "원본 항목(칸 2만 자·항목 60KB 제한, 키 가림)"
    varchar first_caller
    datetime first_seen_at_utc
    datetime last_seen_at_utc
    datetime changed_at_utc
    int seen_count
    int change_count
  }
  openapi_queries {
    varchar dataset PK
    char params_hash PK
    varchar source
    json item_ids "응답 순서"
    int total
    datetime fetched_at_utc
    datetime expires_at_utc
  }
```

| 결정 | 이유 |
|---|---|
| 호출 기록(`openapi_calls`)과 항목(`openapi_items`)을 나눔 | 대시보드는 호출 수·실패 사유(많고 작음)를, 게시판은 항목(적고 큼)을 봄. 한 표에 섞으면 집계가 큰 JSON 을 훑음 |
| 중복 기준 `UNIQUE(dataset, item_key)` | 같은 소스라도 종류(kind)가 다르면 모양이 달라 다른 데이터셋. DB 가 최종 중복 방지(서버 여러 대 동시 저장도 `INSERT IGNORE`) |
| 기관 키 우선, 없으면 내용 해시 | ISBN·회의 ID·검사 번호처럼 안정된 키가 있으면 그걸로(내용이 바뀌면 '바뀜'). 키가 없으면 정렬한 JSON 의 해시 |
| 중복은 저장 안 하고 `last_seen`·`seen_count` 만 | 요청 "중복은 저장 안 함"을 지키면서, 기관이 그 항목을 아직 주는지(살아 있는지)는 알 수 있음 |
| 검색어 원문·키는 어디에도 저장 안 함 | `params_hash` 만. 작가명·지역명도 해시로만 남음 |
| `openapi_queries` | '참고'가 같은 요청을 되풀이할 때 기관을 다시 부르지 않음. 서버가 여러 대여도 공유(메모리 캐시는 서버마다 따로) |
| 호출 기록 400일 보관 | YEAR 그래프(12개월)에 충분. 한 시간에 한 번 5,000행씩 정리 |
| 시각은 `DATETIME(3)` UTC | 웹크롤러 표와 같은 규칙(세션 시간대에 따라 바뀌지 않게) |

### 3.1 중복 검사 규칙

| 상황 | 저장 | 기록 |
|---|---|---|
| 처음 보는 (dataset, key) | INSERT | `new_items` +1 |
| 같은 key, 같은 내용 해시 | **저장 안 함** | `dup_items` +1, `last_seen`·`seen_count` 만 갱신 |
| 같은 key, 내용이 다름 | 내용 갱신 | `changed_items` +1, `change_count` +1 |
| 같은 응답 안에서 겹친 항목 | 한 번만 | `dup_items` +1 |
| 연동 점검(시험 요청) · 커리어넷 상담 사례 | 저장 안 함(정책) | 호출만 기록. 화면에는 '저장 대상 아님' = `items − new_items − changed_items − dup_items` 로 호출 경로별 수를 보여 줌(2026-12-22, E2E 2차 F-07 — 받은 = 새로 저장 + 바뀜 + 중복 + 저장 대상 아님) |

---

## 4. 디자인 패턴

| 패턴 | 위치 | 쓰는 이유 |
|---|---|---|
| Facade | `OpenApiGateway.fetch`, `PublicDataService` | 호출자는 검증·캐시·상한·기록·대체 순서를 모름 |
| Proxy | 관문의 DB 질의 캐시·하루 상한(기존 메모리 `TTLCache` 앞) | 기관 호출 접근 제어·비용 절감 |
| Strategy | `catalog.store_policy`(저장 여부), `catalog.item_key`(중복 키), `references` 의 카드별 `select` | 소스마다 다른 규칙을 표(데이터)로 교체 |
| Repository | `PublicDataRepository`, `PublicDataDashboard`(읽기 전용) | SQL(`%s` 바인딩)을 한곳에 |
| Interpreter식 규칙 표 | `plans_for_recommendation` / `plans_for_drawing` | 맥락 → 카드를 선언적으로(기존 `rag/context.py` 규칙과 같은 방식) |
| Builder + Chain of Responsibility | `ReferenceGraphBuilder`(LangGraph 4노드), 그림 단어는 `GuardFactory.drawing_hint_chain()` | 검증을 그래프 노드로, 가드는 앞에서 막으면 뒤는 실행 안 함 |
| Factory Method | `build_gateway`, `build_public_data`, `public_data_sink` | 환경(MySQL 유무)에 맞는 구성 |
| Template Method | 기존 `OpenApiClient.fetch`(검증→요청→XML→JSON→정규화) 그대로 | 18종 호출 절차는 바꾸지 않음 |
| Observer 대신 '기록기 공유' | 관문·웹크롤러 다리가 같은 `PublicDataRecorder` | 프로세스가 달라도 같은 표·같은 기준 |

---

## 5. 많은 사용자·유지보수를 위한 결정

- **기관 호출을 사용자 수와 떼어 놓기**: '참고'는 DB 질의 캐시(소스별 1~30일)를 먼저 봅니다. 사용자가 1,000명이어도 같은 질의는 기관을 TTL 동안 한 번만 부릅니다.
- **하루 상한**: 소스별 기본 1,000회(국회 3종은 요청제한 200,000에 맞춰 10,000회). `PUBLIC_DATA_DAILY_LIMITS='{"careernet":500}'` 로 바꿈. 닿으면 지난 데이터로 대신합니다.
- **장애에 강하게**: 기관이 실패하면 저장된 지난 결과를 `stale` 표시와 함께 보여 줍니다(화면: "기관 서버가 지금 응답하지 않아 전에 저장해 둔 정보"). 연동 점검은 실제 상태를 봐야 하므로 대신하지 않습니다.
- **이벤트 루프를 막지 않음**: DB 작업은 모두 `asyncio.to_thread`, '참고' 카드는 동시에 부르고 전체 6초 제한(`PUBLIC_DATA_REFERENCE_TIMEOUT_S`).
- **SQL 부담**: 집계는 `(source, called_at_utc)`·`called_at_utc` 인덱스 범위 검색, 항목 조회·저장은 200개씩 나눠서, 한 트랜잭션.
- **실패해도 본 흐름은 그대로**: 기록·저장 실패는 로그만 남기고 응답은 돌려줍니다. '참고' 실패는 칸만 숨깁니다.
- **새 Open API 추가 = 표 한 줄**: `catalog.SOURCES` 에 한 줄 + `docs/templates/PUBLIC_DATA_SOURCE_REVIEW_TEMPLATE.md` 작성. 대시보드·게시판·중복 검사는 자동으로 따라옵니다.

---

## 6. 보안

| 위협 | 대응 |
|---|---|
| 학생·아이 글 외부 유출 | 외부로는 고정 검색어·지역·작가/작품명만. 그림 단어는 서버 안 비교(테스트로 확인) |
| 프롬프트 인젝션·개인정보가 섞인 그림 단어 | LangGraph `validate_request` 노드에서 가드 체인(입력 검증 → 인젝션 → PII → 유해·위기) 통과한 명사만 |
| 기관 응답의 스크립트·위험 링크(Stored XSS) | `validate_output` 노드: nh3 로 태그 전부 제거, `https://` 링크만, 길이 제한. React 는 문자열로만 출력 |
| 응답 속 개인정보 | 주민번호·이메일·휴대전화 패턴이 보이는 항목은 화면에서 제외(기관 대표번호는 허용) |
| 인증키 노출 | 키는 서버가 붙이고, 저장 전 응답 값 안의 키를 `***` 로 가림. 호출 기록에는 키·검색어 원문 없음 |
| SSRF·인젝션 | 소스 이름 패턴 + 소스별 허용 파라미터 정규식(기존). SQL 은 `%s` 바인딩만 |
| 과도한 호출 | SlowAPI `RATE_LIMIT_PUBLIC_DATA`(탭, 분당 60) · `RATE_LIMIT_REFERENCES`(참고, 분당 30) + 하루 상한 |
| 운영 정보 노출 | 「공공 데이터」 탭 API 는 `can_check_integrations`(운영 계정) + MySQL 필수, 아니면 403/503 |

---

## 7. ADR-4 — Open API 응답을 언제 받아 어디에 둘까

- **상황**: 요청은 "모든 응답 데이터를 저장, 중복은 저장 안 함, 화면에 활용". 18종 중 일부는 하루 요청 한도가 있고(공공데이터포털 개발계정), 인터넷이 끊기거나 기관이 점검 중일 때가 있음.
- **고려한 안**
  1. 밤마다 18종 전체를 내려받는 스케줄러 작업 — 대부분 검색형 API 라 '전체'가 없고, 쓰지 않는 데이터까지 한도를 씀. 기존 웹크롤러 스케줄러(DB·Celery)를 바꿔야 함(변경 범위 제한).
  2. 요청이 올 때마다 기관 호출 — 사용자 수만큼 호출, 한도 초과·느림.
  3. **지연 동기화(선택)**: 필요할 때 한 번 받아 DB 에 저장하고 TTL 동안 DB 로 응답, 장애 때는 지난 데이터. 미리 채우고 싶으면 예열 명령.
- **결정**: 3. 저장 단위는 '응답'이 아니라 '항목'(중복 검사가 의미 있으려면 항목 단위여야 함).
- **결과**: 기관 호출 수가 사용자 수와 무관. 새 스케줄러 없음. 대가: 첫 사용자는 기관 응답을 기다림(최대 6초, 넘으면 그 카드만 빠짐) → 배포 직후 `python -m app.public_data.warmup` 권장.

---

## 8. API 요약

| 메서드·경로 | 권한 | 설명 |
|---|---|---|
| `GET /api/v1/public-data/dashboard?date=` | 운영 · MySQL | DAY·MONTH·YEAR 원그래프, 12개월 선그래프, 저장 현황, 오늘 상한, 18종 목록 |
| `GET /api/v1/public-data/items?page=&size=&q=&group=&source=&usage_type=` | 운영 · MySQL | 저장 항목 게시판(처음 받은 순). 2026-12-20 공통 칸 `title`·`collected_at`·`usage_type`·`usage_labels`·`source_type` |
| `GET /api/v1/public-data/items/{id}` | 운영 · MySQL | 항목 원본(드로어) |
| `GET /api/v1/public-data/references/recommendation/{rec_id}` | 로그인 | 오늘의 문장 '참고' |
| `POST /api/v1/public-data/references/drawing` `{"words": [...]}` | 로그인 | 무슨 그림일까? '참고'(단어 1~6개, 각 100자) |
| `GET /api/v1/public-data/youth-centers?region=서울` | 로그인 | 지역 센터(17개 시·도) |
| `GET /api/v1/openapi/{source}` | 로그인 · 서비스 키 | 기존 프록시. 응답에 `service`·`stale`·`stored{new,changed,duplicate}` 가 더해짐 |

경로를 `/api/v1/openapi/dashboard` 로 두지 않은 이유: 기존 `/api/v1/openapi/{source}`(소스 이름 패턴)와 겹칩니다.

---

## 8.1 '데이터 활용' 칸(2026-12-20)

게시판 머리글: **글 | 서비스 이름 | 데이터 활용 | 받은 횟수 | 수집** — 「웹크롤러」 게시판과 같은 이름(글·데이터 활용·수집)입니다.

| 예전(처음 받은 곳) | 이제(실제로 쓰인 곳) |
|---|---|
| 웹크롤러 | 같은 원문 주소의 수집 글이 답으로 쓰이면 **오늘의 문장 - AI 답변**, 추천 후보로 등록되면 **오늘의 문장 - 추천 후보** (아직이면 '웹크롤러 - 출처 찾기') |
| 화면 '참고' | 데이터셋으로 화면을 가림: **오늘의 문장 - '참고'** · **무슨 그림일까? - '참고'**(커리어넷 주니어 직업) — 이후 '참고'에 보일 때마다 실제 기록 |
| 예열 명령·Open API 프록시·AI 에이전트·연동 점검 | '참고' 예열 · Open API 조회 · MCP·AI 에이전트 · 연동 상태 - 점검 (서비스 화면 기록이 생기면 그것만 보임) |

- 원본은 `data_usage`(대상·용도마다 1행, 횟수·처음/마지막 사용). 드로어에 용도별 횟수와 마지막 사용 시각이 보입니다.
- '참고' 기록은 카드를 보여 준 뒤 뒤에서 남깁니다(응답을 기다리게 하지 않음, 실패해도 '참고'는 그대로).
- 서비스 이름 칸의 필드는 `source`·`service` 그대로입니다(웹크롤러 `source_type` 은 '문학·연설' 같은 내용 유형이라 이름을 섞지 않음 — DESIGN D33).

## 9. 운영

```powershell
cd backend
# 서버를 켜면 schema.sql 이 openapi_calls·openapi_items·openapi_queries 를 만듭니다(기존 표는 바꾸지 않음)
python -m app.public_data.warmup --pages 5     # (선택) '참고' 목록 미리 받기 — 배포 직후 1번
```

| 설정 | 기본 | 뜻 |
|---|---|---|
| `PUBLIC_DATA_STORE` | true | false 면 호출 기록만(항목 저장 안 함) |
| `PUBLIC_DATA_REFERENCES` | true | false 면 '참고' 칸을 끔 |
| `PUBLIC_DATA_REFERENCE_TIMEOUT_S` | 6 | '참고' 전체 제한 시간 |
| `PUBLIC_DATA_CALL_RETENTION_DAYS` | 400 | 호출 기록 보관 일수 |
| `PUBLIC_DATA_DAILY_LIMITS` | (빈 값) | 소스별 하루 상한 JSON 덮어쓰기 |
| `RATE_LIMIT_PUBLIC_DATA` / `RATE_LIMIT_REFERENCES` | 60/minute / 30/minute | 요청 제한 |

매일 확인은 `docs/templates/PUBLIC_DATA_DAILY_CHECK_TEMPLATE.md`, 새 소스·용도 변경은 `PUBLIC_DATA_SOURCE_REVIEW_TEMPLATE.md`.

### 9.1 한계와 남은 일(사람이 확인)

- 샌드박스에는 인터넷이 없어 기관 응답은 가짜 전송기로 확인했습니다. 실제 키로 연동 점검을 돌려 각 소스의 **응답 칸 이름**을 확인하세요.
  제목·링크 칸을 모르면 공통 후보·첫 짧은 칸을 쓰므로 깨지지는 않지만, 게시판 제목이 어색할 수 있습니다(`catalog.SOURCES` 의 `title_fields`·`key_fields` 보완).
- 커리어넷 주니어 직업정보의 실제 항목 칸 이름(`job`·`seq` 등)을 확인하고 `key_fields`·`title_fields` 를 맞추세요.
- 이용 조건(공공누리 유형, 제3자 권리)은 기관 공지가 바뀔 수 있습니다. 분기마다 검토 양식으로 다시 확인하세요.
