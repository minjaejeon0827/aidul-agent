# ERD — MySQL 8 (utf8mb4)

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
  crawl_api_calls {
    bigint call_id PK
    datetime called_at_utc
    varchar api "openai|mediawiki|wikidata|gutendex|crawl_static|crawl_selenium"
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

## 설계 메모

| 결정 | 이유 |
|---|---|
| 태그를 조인 테이블로 분리 | 주제·메시지·주의 태그가 문구마다 여러 개. 태그 코드 FK 로 오타 태그 저장을 막음 |
| `servable` 플래그 | 사람 검토 전 문구(R001~R006 등)는 DB 에 있어도 추천 대상에서 제외 |
| `summary_hash` + `masked_summary` | 같은 대화 재사용 판단은 해시로, 원문 대화는 저장하지 않음(개인정보 최소화) |
| `drawing_sessions` 에 이미지 없음 | 그림 원본·정제본 모두 DB 에 저장하지 않음. 결과 통계(추측 수·결과)만 남김 |
| `guard_events` | AI 보안 감사 로그(차단·마스킹·위기 판정). 입력 원문은 남기지 않음 |
| `quote_candidates.normalized_hash` UNIQUE(해시, 소스) | 수집 재실행 시 중복 적재 방지(`INSERT IGNORE`) |
| `users.locked_until` | 반복 로그인 실패 잠금(시큐어코딩 가이드 '반복된 인증 시도 제한') |
| `crawl_runs.slot_key` UNIQUE | 웹크롤러 자동 수집을 서버(워커)가 여러 대여도 시간 칸마다 한 번만 실행(`INSERT IGNORE` 로 칸 차지). 동시 실행은 MySQL `GET_LOCK` 으로 한 번 더 막음 |
| `crawl_source_state` | '무엇을 수집할지'의 기준. 성공 소스는 20시간 뒤, 실패는 30분·1시간·2시간… 뒤(사이트 부담·차단 방지) |
| `crawl_works`·`crawl_work_pages` 가 원본, YAML 은 사본 | 자동 발견 대기열(`data/crawler/sources.yaml`)·완료 목록(`completed_sources.yaml`)은 DB 에서 다시 만드는 사본. 워커 여러 개·Cloud Run Job(파일이 실행마다 사라짐)에서도 중복·경합이 없음. 중복 기준은 `work_key`·`url_hash` UNIQUE |
| `crawl_work_pages.body_text` 최대 5만 자 | 게시판 '원문' 확인용. 책 전문을 보관하지 않음(제안서 '전문 미수집') |
| `crawl_api_calls` | 「웹크롤러」 탭 통계(하루·달·해, 12개월)의 원본. 호출 1번 = 1행, 키·응답 본문은 저장하지 않음, 400일 뒤 자동 삭제. `(api, called_at_utc)` 인덱스로 기간 범위 검색 |
| `quote_source_checks` 를 `quotes` 와 분리 | 원문 대조는 자동이지만 서비스 노출(`servable`)은 사람이 판단. 판정만 따로 쌓고 `quotes` 는 자동으로 바꾸지 않음 |
| 자동 수집 표의 시각은 `DATETIME` + UTC(`*_utc`) | `TIMESTAMP` 는 세션 시간대로 바뀌어 돌아와 '9시간 늦게 보임' 같은 오류가 생김. 화면에서 이 PC 시각으로 변환 |
