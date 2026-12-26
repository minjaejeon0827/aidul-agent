# ERD — MySQL 8 (utf8mb4)

## 표 묶음 지도 — 어느 표를 봐야 하나(2026-12-23)

표가 많아 보이지만 묶음은 일곱 개이고, 한 화면이 보통 한두 묶음만 씁니다.

| 묶음 | 표 | 누가 쓰나 | 지우는 때 |
|---|---|---|---|
| 문장 원본 | `quotes` · `quote_*_tags` · `topics`·`message_tags`·`caution_tags` | 추천(읽기만) | 지우지 않음(`servable=0`) |
| 추천 결과 | `recommendations` · `reports` · `conversations` · `jobs` | 오늘의 문장·카드·리포트 | 운영 정책 |
| 그림 놀이 | `drawing_sessions` · `drawing_dialogues` · `drawing_turns` | 무슨 그림일까? | 대화 글 180일 |
| **음성** | `voice_events` | 받아쓰기·음성 모드 | 90일 |
| 계정·보안 | `users` · `account_sync_state` · `guard_events` | 로그인·가드 | 계정은 끄기만 |
| 수집·선별 | `crawl_*` · `quote_candidates` · `quote_source_checks` · `candidate_reviews` · `recommendation_gaps` | 웹크롤러(밤) | 표마다 다름(설계 메모) |
| 공공 데이터 | `openapi_calls` · `openapi_items` · `openapi_queries` · `data_usage` | '참고'·공공 데이터 탭 | 표마다 다름 |

스키마 원본: `backend/app/db/schema.sql` · 접근: PyMySQL + DBUtils 풀, 모든 쿼리 `%s` 파라미터 바인딩(ORM 미사용).

```mermaid
erDiagram
  topics ||--o{ quote_topic_tags : "분류"
  message_tags ||--o{ quote_message_tags : "분류"
  caution_tags ||--o{ quote_caution_tags : "분류"
  quotes ||--o{ quote_topic_tags : has
  quotes ||--o{ quote_message_tags : has
  quotes ||--o{ quote_caution_tags : has
  quotes ||--o{ recommendations : "추천됨"
  conversations ||--o{ recommendations : "대화별"
  recommendations ||--o{ reports : "재사용"
  quotes ||--o| quote_source_checks : "원문 대조 최신 판정"
  crawl_runs ||--o{ crawl_source_state : "last_run_id(논리 참조)"
  crawl_works ||--|{ crawl_work_pages : "작품의 페이지(대기열·완료 목록·게시판 글)"
  crawl_runs ||--o{ crawl_api_calls : "run_id(논리 참조)"
  crawl_work_pages ||--o{ quote_candidates : "source_url·source_name(논리 참조)"
  crawl_work_pages ||--o| crawl_page_meta : "출처 유형·이용 확인 상태(1:0..1, CASCADE)"
  crawl_domains ||--o{ crawl_page_meta : "domain(논리 참조) — 승인 도메인만 수집"

  topics {
    varchar code PK "STUDY…EMOTION"
    varchar label
    varchar description
  }
  message_tags {
    varchar code PK "COMFORT…HOPE"
    varchar label
    varchar definition
  }
  caution_tags {
    varchar code PK "GRIEF…CLEAR_CAUSE"
    varchar label
    varchar definition
  }
  quotes {
    varchar quote_id PK "Q001"
    varchar text "서비스 표시 원문(번역 포함)"
    varchar original_text "외국어 원문"
    varchar author
    smallint author_death_year "보호기간 판단 근거"
    varchar work_title
    varchar source_type "시·소설·경전·속담…"
    varchar source_url
    varchar translation_type "none|self|published"
    varchar meaning
    json suitable_situations
    varchar caution_note
    varchar rights_basis
    varchar usage_status
    varchar review_status "ai_draft|human_reviewed…"
    tinyint servable "1 만 추천 대상"
  }
  quote_topic_tags {
    varchar quote_id PK,FK
    varchar topic_code PK,FK
  }
  quote_message_tags {
    varchar quote_id PK,FK
    varchar message_code PK,FK
  }
  quote_caution_tags {
    varchar quote_id PK,FK
    varchar caution_code PK,FK
  }
  quote_candidates {
    bigint candidate_id PK
    varchar raw_text
    char normalized_hash "중복 제거"
    varchar source_name
    varchar source_url
    varchar status "collected|duplicate|excluded|selected"
  }
  quote_source_checks {
    varchar quote_id PK,FK "문구당 최신 1행"
    varchar status "verified|mismatch|no_source|unreachable"
    decimal score "원문 일치 0~100"
    varchar url
    datetime checked_at_utc
  }
  crawl_runs {
    bigint run_id PK
    varchar slot_key UK "schedule:2026-12-09T00:10+09:00"
    varchar trigger_type "schedule|startup|manual"
    varchar task "crawl|verify|discover"
    varchar status "running|done|partial|failed|timeout|stopped|skipped"
    json sources
    varchar host "실행한 서버:프로세스"
    datetime started_at_utc
    datetime finished_at_utc
    int candidates
    int saved "새로 저장된 행"
    json stats
  }
  crawl_works {
    char work_key PK "SHA1(정규화 작가|작품)"
    varchar title
    varchar author
    varchar region "kr|en"
    smallint author_death_year "Wikidata·Gutendex 로 확인한 값"
    varchar origin "openai|seed|curated"
    varchar verified_by "wikidata+mediawiki 등"
    varchar status "queued|collected|partial|failed|rejected"
    varchar reason "제외·실패 사유 코드"
    varchar rights "권리 근거"
    json evidence "Q번호·Gutendex id·위키문헌 제목"
    datetime recheck_at_utc "제외 작품 재확인"
  }
  crawl_work_pages {
    bigint page_id PK
    varchar source_id UK "auto_kr_… | 기본 수집처 id"
    char work_key FK
    varchar origin "discovered|curated"
    varchar url
    char url_hash UK
    varchar selector
    varchar status "queued|collected|failed"
    int attempts
    int candidates
    int saved
    mediumtext body_text "원문(최대 5만 자)"
    datetime collected_at_utc
  }
  crawl_page_meta {
    bigint page_id PK "FK crawl_work_pages"
    varchar source_type "literature|speech|interview|publisher_intro|institution_record"
    varchar usage_status "public_domain|licensed|political_speech|needs_review"
    varchar collect_mode "full|minimal"
    varchar organization
    varchar published_on
    varchar translation "original|own_translation|published_translation|institution_translation"
    tinyint primary_score "원출처 점수 0~100"
    varchar domain
    char dedupe_key UK "SHA1(발언자|날짜|자료명)"
  }
  crawl_domains {
    varchar domain PK
    varchar status "approved|pending|blocked"
    varchar source_types
    varchar basis "승인 근거"
    varchar added_by "seed|openai_search|official_api|human"
    varchar sample_url
    int seen_count
    varchar reviewed_by
    datetime reviewed_at_utc
  }
  crawl_api_calls {
    bigint call_id PK
    datetime called_at_utc
    varchar api "openai|openai_search|mediawiki|wikidata|wikiquote|gutendex|nl_isbn|copyright_expired|assembly_*|mofa_speech|page_check|crawl_*"
    varchar purpose "suggest|search|verify|pages|collect"
    varchar status "success|failure|skipped"
    varchar reason "실패 사유 코드"
    varchar response_format "json|xml"
    bigint run_id
  }
  crawl_source_state {
    varchar source_id PK "sources.yaml id"
    varchar last_status "ok|blocked|failed|stopped|timeout"
    int consecutive_failures
    datetime last_success_at_utc
    datetime next_due_at_utc "재시도 시각"
    bigint last_run_id
    varchar last_error
  }
  conversations {
    varchar conversation_id PK
    varchar channel
    timestamp created_at
  }
  recommendations {
    varchar recommendation_id PK "rec_…"
    varchar conversation_id FK
    char summary_hash "원문 대신 해시"
    varchar masked_summary "PII 마스킹본"
    varchar quote_id FK "no_result 면 NULL"
    varchar status "ok|no_result|blocked"
    varchar reason
    json matched_topics
    json matched_messages
    varchar engine
    int latency_ms
  }
  reports {
    varchar report_id PK
    varchar conversation_id
    varchar recommendation_id FK
    varchar title
  }
  users {
    bigint user_id PK
    varchar username UK
    varchar password_hash "Argon2id"
    int failed_login_count
    datetime locked_until "로그인 잠금"
  }
  drawing_sessions {
    varchar session_id PK
    varchar status
    tinyint guesses_used
    tinyint used_hint
    varchar outcome
  }
  guard_events {
    bigint event_id PK
    varchar request_id
    varchar graph
    varchar guard
    varchar verdict
    varchar category
  }
  jobs {
    varchar job_id PK
    varchar job_type
    varchar status
    tinyint progress
    json params
    varchar result_path
    varchar created_by
  }
```

## 공공 데이터 표(2026-12-11)

Open API 18종 호출 기록·응답 항목·질의 캐시. 다른 표와는 외래 키 없이 독립(호출 경로가 웹 서버·웹크롤러 두 프로세스라 느슨하게). 이유: [PUBLIC_DATA.md §3](PUBLIC_DATA.md#3-erd추가-표-3개).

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

## 그림 대화 기록 표(2026-12-14)

무슨 그림일까? 말 주고받기 놀이의 요약(세션당 1행)과 차례(한 마디 1행). `drawing_sessions` 는 그대로 두고 외래 키(ON DELETE CASCADE)로 붙여, 세션을 지우면 대화 기록도 함께 지워집니다. 설계 근거: [DRAWING_DIALOGUE.md §7](DRAWING_DIALOGUE.md#7-데이터-수집과-동의).

```mermaid
erDiagram
  drawing_sessions ||--o| drawing_dialogues : "요약(1:0..1, CASCADE)"
  drawing_sessions ||--o{ drawing_turns : "차례(CASCADE)"
  drawing_sessions {
    varchar session_id PK
    varchar status
    tinyint guesses_used
    tinyint used_hint
    varchar outcome
  }
  drawing_dialogues {
    varchar session_id PK,FK
    tinyint consent "보호자 동의(1이면 차례 글자도 저장)"
    varchar question_type "favorite | feeling"
    varchar outcome "correct | revealed | ended | safety"
    tinyint guesses_used
    tinyint hints_given
    smallint child_turns "아이가 말한 횟수"
    int child_chars "아이가 말한 글자 수(힌트·정답·대답)"
    tinyint reflection_answered
    varchar engine
    datetime started_at_utc "처음 값 유지"
    datetime closed_at_utc
  }
  drawing_turns {
    bigint turn_id PK
    varchar session_id FK "UNIQUE(session_id, turn_no)"
    smallint turn_no
    varchar speaker "ai | child"
    varchar kind "guess·ask_hint·hint·retry·reveal·connect·question·reflect·closing·blocked·safety"
    varchar text "동의한 세션만(개인정보 가림, 300자), 아니면 NULL"
    smallint char_len
    smallint morph_count "Kiwi 형태소 수(아이 차례)"
    smallint noun_count "Kiwi 명사 수(아이 차례)"
    varchar verdict "pass | blocked | safety"
    varchar engine
    int latency_ms
    datetime created_at_utc "인덱스 — 180일 지난 행 삭제"
  }
```

## 로그인·데모 계정 표(2026-12-15)

`users` 표는 그대로 두고(열 추가 없음 — 운영 DB 에 ALTER 가 필요 없음) 이미 있던 `role`·`is_active` 로 데모 계정을 관리합니다. 계정 목록의 원본은 설정(로컬 `.env`, 운영 Secret Manager)이고, `account_sync_state` 는 '어떤 세대의 설정이 언제 어느 리비전에서 반영됐나'만 기록합니다(비밀번호·해시 없음). 설계 근거: [DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md).

```mermaid
erDiagram
  account_sync_state ||..o{ users : "설정 반영(논리 관계, role=demo 계정만)"
  users {
    bigint user_id PK
    varchar username UK "demo·demo1~3 …"
    varchar password_hash "Argon2id(솔트 포함)"
    varchar role "demo = 설정이 관리하는 계정"
    tinyint is_active "설정에서 빠지면 0(지우지 않음)"
    int failed_login_count "5번 → 잠금"
    datetime locked_until "로그인 잠금(10분)"
    timestamp created_at
  }
  account_sync_state {
    varchar source PK "demo_accounts"
    int generation "Secret Manager 버전 번호(로컬 0)"
    char fingerprint "아이디 목록 SHA-256 앞 16자"
    smallint account_count
    datetime expires_at_utc "데모 사용 기한"
    varchar synced_by "Cloud Run 리비전(K_REVISION)"
    datetime synced_at_utc
  }
```

## 수집 데이터 활용 표(2026-12-20)

기존 표·열은 바꾸지 않고 표 3개만 더했습니다(`CREATE TABLE IF NOT EXISTS`, 운영 DB 에 ALTER 없음).

```mermaid
erDiagram
  quote_candidates ||--o| candidate_reviews : "선별 결과(후보 1건 = 1행)"
  crawl_work_pages ||--o{ candidate_reviews : "page_id(찾은 글)"
  candidate_reviews |o--o| quotes : "quote_id(Q10001~ 등록 문장)"
  quotes ||--o{ recommendations : "추천 기록(FK)"
  crawl_work_pages ||--o{ data_usage : "target_kind=crawl_page"
  openapi_items ||--o{ data_usage : "target_kind=openapi_item"

  candidate_reviews {
    BIGINT candidate_id PK "FK quote_candidates ON DELETE CASCADE"
    BIGINT page_id
    VARCHAR stage "rule_rejected · rejected · needs_human · passed · promoted · approved · human_rejected"
    VARCHAR reason "사유 코드(쉼표)"
    DECIMAL score "LLM-as-a-Judge 0~1"
    JSON judge "항목별 점수·이유"
    JSON labels "topics·messages·cautions·meaning·situations"
    VARCHAR engine "openai:모델 · heuristic · rule"
    VARCHAR quote_id UK
    BIGINT run_id
    VARCHAR reviewed_by
  }
  data_usage {
    BIGINT usage_id PK
    VARCHAR target_kind "crawl_page · openapi_item"
    BIGINT target_id
    VARCHAR usage_type "quote_answer · quote_pool · quote_reference · drawing_reference …"
    INT use_count
    DATETIME first_used_at_utc
    DATETIME last_used_at_utc
  }
  recommendation_gaps {
    BIGINT gap_id PK
    DATETIME created_at_utc
    VARCHAR kind "no_candidate · llm_none · exhausted"
    JSON topics "코드만"
    JSON modes
    JSON cautions
    SMALLINT candidates
  }
```

## 음성 사용 기록 표(2026-12-23)

```mermaid
erDiagram
  voice_events {
    BIGINT event_id PK
    DATETIME created_at_utc "색인(종류와 함께) — 하루 합계"
    VARCHAR kind "stt 받아쓰기 · tts 낭독"
    VARCHAR feature "quote · drawing"
    VARCHAR status "ok · empty · mismatch · limited · error"
    VARCHAR reason "done · limit · idle · UPSTREAM_AUTH 등"
    INT audio_ms "소리 길이 — 비용"
    INT chars "글자 수"
    SMALLINT turns "한마디 수"
    INT first_ms "첫 글자·첫 소리까지"
    VARCHAR model
  }
```

다른 표와 잇지 않은 것은 일부러입니다. 누가 무슨 말을 했는지 알 수 없게 **글·소리·계정·추천 번호 칸을 두지 않았습니다.** 하루 상한을 서버 여러 대가 함께 세고, 성공률·지연·비용을 보는 데는 숫자면 충분합니다.
새 표라서 기존 표의 `ALTER` 는 없고, 서버가 켜질 때 `CREATE TABLE IF NOT EXISTS` 로 만들어집니다.

## 설계 메모

| 결정 | 이유 |
|---|---|
| 태그를 조인 테이블로 분리 | 주제·메시지·주의 태그가 문구마다 여러 개. 태그 코드 FK 로 오타 태그 저장을 막음 |
| `servable` 플래그 | 사람 검토 전 문구(R001~R006 등)는 DB 에 있어도 추천 대상에서 제외 |
| `summary_hash` + `masked_summary` | 같은 대화 재사용 판단은 해시로, 원문 대화는 저장하지 않음(개인정보 최소화) |
| `drawing_sessions` 에 이미지 없음 | 그림 원본·정제본 모두 DB 에 저장하지 않음. 결과 통계(추측 수·결과)만 남김 |
| `guard_events` | AI 보안 감사 로그(차단·마스킹·위기 판정). 입력 원문은 남기지 않음. 2026-12-22부터 verdict `fallback`(LLM 대신 규칙 엔진이 말함 — guard `llm_fallback`·`guess_fallback`, category 는 오류 종류·위반 코드만)과 guard `output_tone`(고른 이유 말투 위반)도 남김 — 열·형식은 그대로 |
| `drawing_dialogues`·`drawing_turns` 를 `drawing_sessions` 와 분리 | 기존 세션 결과 표를 바꾸지 않고 대화 기록만 더함. 요약은 대시보드·통계용(작은 행), 차례는 대화 분석용. `UNIQUE(session_id, turn_no)` + `INSERT IGNORE` 로 재시도·중복 저장 방지 |
| `drawing_turns.text` 는 동의 세션만 | 보호자 동의가 없으면 글자 대신 길이·형태소·명사 수만 저장(Kiwi). 아이별 평가가 아니라 서비스 단위 통계용. 180일 뒤 한 시간마다 5,000행씩 삭제 |
| `quote_candidates.normalized_hash` UNIQUE(해시, 소스) | 수집 재실행 시 중복 적재 방지(`INSERT IGNORE`) |
| `users.locked_until` | 반복 로그인 실패 잠금(시큐어코딩 가이드 '반복된 인증 시도 제한') |
| 데모 계정은 `users.role='demo'` + `is_active` 로만 관리(2026-12-15) | 열을 늘리지 않아 운영 DB 변경(ALTER) 없이 배포. 설정에서 빠진 계정은 지우지 않고 끔 → 다시 넣으면 켜지고 잠금도 풂. `role` 이 다른 계정(운영자 등)은 동기화가 건드리지 않음 |
| (2026-12-15 오후) Compose·Cloud Run 배포 개선은 **표 변경 없음** | 원인이 DB 구조가 아니라 접속 설정(줄 끝 주석이 소켓 경로·비밀번호 두 곳)이었음. 접속값을 docker-compose.yml 한곳에서 맞추고 사전 점검으로 막음 — 운영 DB 에 ALTER·마이그레이션이 필요 없음 |
| `account_sync_state.generation` | Cloud Run 은 인스턴스가 여러 개이고 배포 중에는 옛·새 리비전이 함께 뜸. 세대(시크릿 버전 번호)가 DB 보다 낮은 인스턴스는 계정을 바꾸지 않아 옛 설정이 새 계정을 끄지 못함. 반영은 MySQL `GET_LOCK('aidul_account_sync')` 안에서 한 번에 하나 |
| `crawl_runs.slot_key` UNIQUE | 웹크롤러 자동 수집을 서버(워커)가 여러 대여도 시간 칸마다 한 번만 실행(`INSERT IGNORE` 로 칸 차지). 동시 실행은 MySQL `GET_LOCK` 으로 한 번 더 막음 |
| `crawl_source_state` | '무엇을 수집할지'의 기준. 성공 소스는 20시간 뒤, 실패는 30분·1시간·2시간… 뒤(사이트 부담·차단 방지) |
| `crawl_works`·`crawl_work_pages` 가 원본, YAML 은 사본 | 자동 발견 대기열(`data/crawler/sources.yaml`)·완료 목록(`completed_sources.yaml`)은 DB 에서 다시 만드는 사본. 워커 여러 개·Cloud Run Job(파일이 실행마다 사라짐)에서도 중복·경합이 없음. 중복 기준은 `work_key`·`url_hash` UNIQUE |
| (2026-12-18) 표·열 변경 없음 — 작품 찾기 '검토 속도' 기준 | 자동 수집이 '최근 7일 새 글 수'(`crawl_work_pages` `status='collected' AND collected_at_utc >= ?`)로 작품 찾기를 정함. 기존 인덱스 `idx_work_pages_status (status, collected_at_utc)` 로 범위 조회라 새 인덱스가 필요 없음. 예전 기준(`quote_candidates.status='collected'` 문장 수)은 줄이는 기능이 없어 영원히 넘었음. YAML 사본은 이제 대기열 수집 직전에 DB 에서 다시 만들고, 운영 Job 은 버킷(`/app/reports/crawler`)에 둠 |
| (2026-12-18 오후) 표·열 변경 없음 — `/health`·egress 확인·수집 이미지 점검 | 원인이 DB 구조가 아니라 확인 주소(Cloud Run 예약 경로)와 이미지 의존성이었음. 작품 찾기 실패 이유는 기존 `crawl_runs.message`(300자)에 '예외 — 고치는 방법'으로 넣고(키·경로·개인정보 가림), 수집 이미지에 `app/public_data` 가 들어가 작품 찾기의 Open API 호출이 기존 `openapi_calls`·`openapi_items` 에 `caller=crawler` 로 남음(예전에는 `crawl_api_calls` 에만) |
| `crawl_work_pages.body_text` 최대 5만 자 | 게시판 '원문' 확인용. 책 전문을 보관하지 않음(제안서 '전문 미수집') |
| `crawl_page_meta` 를 따로 둠 | `sources.yaml` 9개 필드와 기존 `crawl_work_pages` 를 바꾸지 않고 출처형 정보(유형·이용 확인 상태·최소 수집·번역·원출처 점수)를 더함. 기본 수집처·예전 페이지는 행이 없고 조회 때 `COALESCE` 로 '문학 작품·퍼블릭 도메인·전체'로 봄. `dedupe_key` UNIQUE 로 같은 연설이 다른 주소로 다시 들어오지 않음 |
| `crawl_domains` | 수집 허용의 사람 결정 기록. `domains.yaml` 승인 목록은 처음 실행 때 넣되 사람 결정은 덮어쓰지 않음. `pending` 은 웹 검색이 처음 낸 도메인(본 횟수로 우선순위) |
| `crawl_api_calls` | 「웹크롤러」 탭 통계(하루·달·해, 12개월)의 원본. 호출 1번 = 1행, 키·응답 본문은 저장하지 않음, 400일 뒤 자동 삭제. `(api, called_at_utc)` 인덱스로 기간 범위 검색 |
| `quote_source_checks` 를 `quotes` 와 분리 | 원문 대조는 자동이지만 서비스 노출(`servable`)은 사람이 판단. 판정만 따로 쌓고 `quotes` 는 자동으로 바꾸지 않음 |
| 자동 수집 표의 시각은 `DATETIME` + UTC(`*_utc`) | `TIMESTAMP` 는 세션 시간대로 바뀌어 돌아와 '9시간 늦게 보임' 같은 오류가 생김. 화면에서 이 PC 시각으로 변환 |
| `openapi_calls` 와 `openapi_items` 분리 | 대시보드(호출 수·실패 사유)는 작은 행을 많이, 게시판은 큰 JSON 을 적게 읽음. 호출 기록에는 키·검색어 원문 없이 `params_hash` 만 |
| `openapi_items` UNIQUE(`dataset`, `item_key`) | **중복 응답 항목은 저장하지 않음**: 기관 키(ISBN·CONF_ID·qno 등) 또는 내용 해시로 먼저 조회 → 없으면 INSERT, 같으면 `last_seen`·`seen_count` 만, 내용이 다르면 갱신(`change_count`). 동시 저장은 `INSERT IGNORE` 로 DB 가 막음 |
| `openapi_queries`(dataset, params_hash) | '참고'가 같은 요청을 되풀이할 때 기관을 다시 부르지 않음(서버 여러 대 공유). 기관 장애·하루 상한 때는 지난 결과를 `stale` 로 |
| (2026-12-20) `candidate_reviews` 를 `quote_candidates` 와 분리 | 수집기가 쓰는 후보 표(열 9개)를 바꾸지 않고 선별 결과만 더함. 규칙으로 뺀 문장도 1행 남겨 다음 실행이 다시 보지 않음(LEFT JOIN … IS NULL 이 '선별 전'). 후보를 지우면 함께 지워짐(CASCADE) |
| (2026-12-20) 수집 문장도 `quotes` 표에(Q10001~) | `recommendations.quote_id` FK 가 `quotes` 를 가리킴 → 같은 표여야 추천 기록·리포트·카드가 그대로 동작. quotes.json(Q001~Q999)과 ID 가 겹치지 않고, 수집 문장인지는 `candidate_reviews.quote_id` 로 앎. 사람이 빼면 지우지 않고 `servable=0`(지난 기록 보존) |
| (2026-12-20) `data_usage` UNIQUE(대상, 용도) | 두 게시판의 '데이터 활용' 칸 원본. 사용 1번 = 1행이 아니라 대상·용도마다 1행에 횟수만 올려(UPSERT) 사용자가 많아도 표가 커지지 않음. 같은 원문 주소의 공공데이터 항목에도 함께 기록 |
| (2026-12-20) `recommendation_gaps` 는 코드만 | 결과 없음의 주제·상황·주의 코드와 후보 수만. 학생 글·요약·계정·대화 ID 없음 → 개인정보 아님. 90일 뒤 지움. 다음 작품 찾기 질문의 '부족 주제' 원본 |
| (2026-12-23) `voice_events` 는 숫자만, 다른 표와 잇지 않음 | 어린이·청소년의 말은 남기지 않는 것이 가장 안전함. `(kind, created_at_utc)` 색인으로 하루 합계(상한)를 한 번에 읽음. 90일 지나면 5,000행씩 지움. 말투 연출(`angle`)은 요청 때 다시 계산되는 값이라 저장하지 않음 |

## E2E 2차 조치에 따른 변경(2026-12-22) — 표·열 변경 없음

말투(발랄·차분)와 E2E 2차 결함 수정은 **스키마를 바꾸지 않았습니다**(ALTER 없음, `db/schema.sql` 은 주석만).

| 바뀐 것 | 어디에 남나 | 표 변경이 없는 이유 |
|---|---|---|
| '고른 이유' 말투(`reason_tone`) | API 응답에만(같은 요청 안). `recommendations.reason` 에는 말투가 적용된 이유 글 그대로 | 말투는 요약에서 언제든 다시 계산되는 값이고, 리포트·카드는 같은 `reason` 을 그대로 씀. 말투별 통계가 필요해지면 그때 `recommendations.reason_tone VARCHAR(16) NULL` 하나를 더함(기존 행 영향 없음) |
| 규칙 엔진 대체·말투 위반 기록 | `guard_events`(verdict `fallback`, guard `llm_fallback`·`guess_fallback`·`output_tone`) | verdict·guard 는 VARCHAR — 새 값만 씀 |
| 문장 0개인 수집 글 | `crawl_work_pages.candidates = 0`(이미 있는 열)을 '본문 없음'(body_chars 없음)·'전부 제외'로 나눠 셈 | 상태 값을 늘리면 스케줄러가 실패·재시도로 볼 수 있어 상태는 `collected` 그대로 |
| 받은 항목의 행방 | `openapi_calls.items − new_items − changed_items − dup_items` = 저장 대상 아님(이미 있는 열로 계산) | 연동 점검·상담글 종류는 원래 저장하지 않는 설계(store_policy) — 집계만 고침 |
| 원문 대조 일치율 | `quote_source_checks.status` 상태별 건수(이미 있는 표) | 판정 방식(대조 주소·비교 규칙)만 바뀜 |
| Q022 라벨 | `quotes.caution_tags`·`caution_note`(데이터) | 데이터 파일(quotes.json·csv)에서 서버 시작 때 동기화 |

## E2E 3차 조치에 따른 변경(2026-12-24) — 표·열 변경 없음

`db/schema.sql` 을 바꾸지 않았습니다(ALTER 없음). 값의 뜻만 아래처럼 늘었습니다.

```mermaid
erDiagram
  quotes ||--o| quote_source_checks : "문구마다 최신 1행"
  quotes ||--o| candidate_reviews : "수집 문장(Q10001~)"
  quotes ||--o{ recommendations : "추천 기록"
  quotes {
    varchar quote_id PK
    varchar review_status "human_reviewed 만 서비스(QUOTE_POOL=reviewed)"
    tinyint servable
  }
  quote_source_checks {
    varchar quote_id PK
    varchar status "verified·mismatch·unreachable·no_source"
    varchar url "실제로 대조한 쪽"
  }
  candidate_reviews {
    bigint candidate_id PK
    varchar quote_id
    varchar stage "promoted = 사람 검토 대기, approved = 승인"
    varchar reason "story_scene(소설 속 장면) 추가"
  }
  recommendations {
    varchar recommendation_id PK
    varchar status
    varchar reason "위기 안내는 정해진 문장 → 다시 열 때 안내 화면"
  }
```

| 바뀐 것 | 어디에 남나 | 표 변경이 없는 이유 |
|---|---|---|
| AI 가 찾은 위기 신호 | `guard_events.category = CRISIS:LLM_SELF_HARM` 등 | VARCHAR 새 값. 학생 글은 남기지 않음 |
| 다시 연 위기 결과 | `recommendations.reason` 의 정해진 안내 문장으로 알아봄 | 위기 표시 열을 더하면 '누가 위기였나'가 표에 남음 — 개인정보를 늘리지 않음 |
| 대조할 쪽 | `data/quotes/verify_pages.json`(파일) → 결과의 `quote_source_checks.url` | 문장 데이터와 분리해 색인을 다시 만들지 않음 |
| 문장 0개인 기본 수집처 | `crawl_source_state.last_candidates = 0`(이미 있는 열) | 상태 값은 그대로, 다시 받는 기준만 더함 |
| 옛 공공데이터 제목 | 저장된 값은 그대로, 보여 줄 때 `payload` 로 다시 만듦 | 473건을 고쳐 쓰지 않아 되돌릴 일이 없음 |

## 그림 놀이 음성 개선에 따른 변경(2026-12-26) — 표·열 변경 없음

`voice_events` 에 값의 뜻만 늘었습니다(ALTER 없음, 배포 순서와 상관없음).

```mermaid
erDiagram
  voice_events {
    BIGINT event_id PK
    VARCHAR kind "stt · tts"
    VARCHAR feature "quote · drawing"
    VARCHAR status "ok · empty · mismatch · limited · error"
    VARCHAR reason "새 값: kept(모두 다시 씀) · part_kept(일부 다시 씀)"
    INT audio_ms "새로 만든 소리만 — 비용·하루 상한"
    INT first_ms "첫 소리까지(다시 쓴 말은 거의 0)"
  }
```

| 바뀐 것 | 어디에 남나 | 표 변경이 없는 이유 |
|---|---|---|
| 늘 같은 말의 소리 | **DB 에 없음** — 서버 메모리(6시간) | 정해 둔 문장이라 다시 만들 수 있음. 저장하면 지우는 규칙이 하나 더 생김 |
| 얼마나 다시 썼나 | `reason = kept · part_kept` | 이미 있는 VARCHAR(40) |
| 비용 | `audio_ms` 는 새로 만든 길이만 | 하루 상한·`voice_report.py` 계산식을 바꾸지 않음 |
| 토글의 잠김 | 화면 상태일 뿐 | 서버는 예전처럼 놀이가 있어야만 낭독 이용권을 줌 |
