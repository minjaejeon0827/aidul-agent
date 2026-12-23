-- =====================================================================
-- 아이들 에이전트 (Aidul Agent) MySQL 8 스키마
-- 문자셋: utf8mb4 (한글·이모지 안전), 엔진: InnoDB(트랜잭션·FK)
-- 정규화: 태그를 별도 테이블로 분리(제1·2정규형), 라벨 정의는 코드 테이블로 분리(제3정규형)
-- 개인정보 최소화: 그림 이미지는 저장하지 않으며, 고민 요약은 PII 마스킹 후 저장합니다.
-- =====================================================================

CREATE TABLE IF NOT EXISTS topics (
  code        VARCHAR(16)  NOT NULL PRIMARY KEY,
  label       VARCHAR(40)  NOT NULL,
  description VARCHAR(200) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS message_tags (
  code        VARCHAR(16)  NOT NULL PRIMARY KEY,
  label       VARCHAR(40)  NOT NULL,
  definition  VARCHAR(300) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS caution_tags (
  code        VARCHAR(24)  NOT NULL PRIMARY KEY,
  label       VARCHAR(60)  NOT NULL,
  definition  VARCHAR(300) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS quotes (
  quote_id            VARCHAR(16)   NOT NULL PRIMARY KEY,
  text                VARCHAR(500)  NOT NULL COMMENT '화면에 표시할 원문(번역문 포함). 임의 수정 금지',
  original_text       VARCHAR(800)  NULL     COMMENT '번역 대상 원어 원문',
  original_language   VARCHAR(8)    NOT NULL DEFAULT 'ko',
  author              VARCHAR(100)  NOT NULL,
  author_death_year   SMALLINT      NULL,
  work_title          VARCHAR(200)  NOT NULL,
  source_type         VARCHAR(20)   NOT NULL COMMENT '시/소설/동화/그림책/에세이/일기/편지/연설/인터뷰/경전/속담/우화',
  source_detail       VARCHAR(300)  NULL,
  source_url          VARCHAR(500)  NULL,
  translator          VARCHAR(100)  NULL,
  translation_type    VARCHAR(16)   NOT NULL DEFAULT 'none' COMMENT 'none | self | published',
  meaning             VARCHAR(400)  NOT NULL,
  suitable_situations JSON          NOT NULL,
  caution_note        VARCHAR(400)  NULL,
  difficulty          VARCHAR(8)    NOT NULL DEFAULT 'easy',
  rights_basis        VARCHAR(300)  NULL,
  usage_status        VARCHAR(32)   NOT NULL COMMENT 'pd_expired_candidate | permission_needed | permitted | excluded',
  review_status       VARCHAR(40)   NOT NULL COMMENT 'ai_draft | human_reviewed | rejected',
  servable            TINYINT(1)    NOT NULL DEFAULT 0,
  collected_at        DATE          NOT NULL,
  updated_at          TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  INDEX idx_quotes_servable (servable),
  FULLTEXT INDEX ftx_quotes_text (text, meaning) WITH PARSER ngram
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS quote_topic_tags (
  quote_id   VARCHAR(16) NOT NULL,
  topic_code VARCHAR(16) NOT NULL,
  PRIMARY KEY (quote_id, topic_code),
  CONSTRAINT fk_qtt_quote FOREIGN KEY (quote_id) REFERENCES quotes(quote_id) ON DELETE CASCADE,
  CONSTRAINT fk_qtt_topic FOREIGN KEY (topic_code) REFERENCES topics(code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS quote_message_tags (
  quote_id     VARCHAR(16) NOT NULL,
  message_code VARCHAR(16) NOT NULL,
  PRIMARY KEY (quote_id, message_code),
  CONSTRAINT fk_qmt_quote FOREIGN KEY (quote_id) REFERENCES quotes(quote_id) ON DELETE CASCADE,
  CONSTRAINT fk_qmt_msg FOREIGN KEY (message_code) REFERENCES message_tags(code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS quote_caution_tags (
  quote_id     VARCHAR(16) NOT NULL,
  caution_code VARCHAR(24) NOT NULL,
  PRIMARY KEY (quote_id, caution_code),
  CONSTRAINT fk_qct_quote FOREIGN KEY (quote_id) REFERENCES quotes(quote_id) ON DELETE CASCADE,
  CONSTRAINT fk_qct_caution FOREIGN KEY (caution_code) REFERENCES caution_tags(code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 크롤링 원천 후보(수집 건수와 중복 제거 후 건수를 구분 집계하기 위한 테이블)
CREATE TABLE IF NOT EXISTS quote_candidates (
  candidate_id    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  raw_text        VARCHAR(1000) NOT NULL,
  normalized_hash CHAR(64)      NOT NULL,
  author          VARCHAR(100)  NULL,
  work_title      VARCHAR(200)  NULL,
  source_name     VARCHAR(100)  NOT NULL,
  source_url      VARCHAR(500)  NOT NULL,
  status          VARCHAR(16)   NOT NULL DEFAULT 'collected' COMMENT 'collected | duplicate | excluded | selected',
  exclude_reason  VARCHAR(100)  NULL,
  collected_at    TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_candidates_hash (normalized_hash, source_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 웹크롤러 자동 수집 실행 기록(스케줄러가 시간 칸마다 한 번만 실행하도록 slot_key 로 중복을 막음)
-- 시각 컬럼은 세션 시간대의 영향을 받지 않도록 DATETIME 에 UTC 로 저장합니다(*_utc).
CREATE TABLE IF NOT EXISTS crawl_runs (
  run_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  slot_key        VARCHAR(64)  NOT NULL COMMENT 'schedule:2026-12-09T00:10+09:00 — 서버가 여러 대여도 한 칸에 한 번',
  trigger_type    VARCHAR(16)  NOT NULL COMMENT 'schedule | startup',
  task            VARCHAR(16)  NOT NULL COMMENT 'crawl(run_crawl) | verify(verify_sources)',
  status          VARCHAR(16)  NOT NULL COMMENT 'running | done | partial | failed | timeout | stopped | skipped',
  sources         JSON         NULL     COMMENT '이번에 수집한 소스 ID 목록',
  host            VARCHAR(80)  NOT NULL COMMENT '실행한 서버(호스트:프로세스)',
  started_at_utc  DATETIME(3)  NOT NULL,
  finished_at_utc DATETIME(3)  NULL,
  duration_ms     INT          NULL,
  candidates      INT          NOT NULL DEFAULT 0 COMMENT '수집(파싱)한 후보 수 — 중복·제외 포함',
  saved           INT          NOT NULL DEFAULT 0 COMMENT 'DB 에 새로 저장된 행 수(이미 있던 문장은 0)',
  stats           JSON         NULL     COMMENT '상태별 건수·수집기별 쪽수·소스별 결과·원문 대조 요약',
  message         VARCHAR(300) NULL,
  UNIQUE KEY uq_crawl_runs_slot (slot_key),
  INDEX idx_crawl_runs_task (task, started_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 소스(sources.yaml)별 마지막 수집 상태 — '다음에 수집할 소스'를 고르는 기준(성공은 하루 뒤, 실패는 30분·1시간·2시간… 뒤)
CREATE TABLE IF NOT EXISTS crawl_source_state (
  source_id            VARCHAR(64)  NOT NULL PRIMARY KEY,
  last_status          VARCHAR(16)  NULL COMMENT 'ok | blocked | failed | stopped | timeout',
  last_candidates      INT          NOT NULL DEFAULT 0,
  consecutive_failures INT          NOT NULL DEFAULT 0,
  last_attempt_at_utc  DATETIME(3)  NULL,
  last_success_at_utc  DATETIME(3)  NULL,
  next_due_at_utc      DATETIME(3)  NULL COMMENT '이 시각 이후에 다시 수집',
  last_run_id          BIGINT UNSIGNED NULL,
  last_error           VARCHAR(200) NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 등록 문구 원문 대조 결과(verify_sources --mysql) — 문구별 최신 1행. quotes.servable 은 사람이 바꿉니다.
CREATE TABLE IF NOT EXISTS quote_source_checks (
  quote_id       VARCHAR(16)  NOT NULL PRIMARY KEY,
  status         VARCHAR(16)  NOT NULL COMMENT 'verified | mismatch | no_source | unreachable',
  score          DECIMAL(5,1) NULL COMMENT '원문 일치 점수 0~100(90 이상 verified)',
  url            VARCHAR(500) NULL,
  checked_at_utc DATETIME(3)  NOT NULL,
  CONSTRAINT fk_qsc_quote FOREIGN KEY (quote_id) REFERENCES quotes(quote_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 웹크롤러 자동 발견(1~3단계)이 찾은 작품 — 작품 단위 1행(작가+작품 정규화 해시). 같은 작품을 다시 찾지 않는 기준
CREATE TABLE IF NOT EXISTS crawl_works (
  work_key          CHAR(40)     NOT NULL PRIMARY KEY COMMENT 'SHA1(정규화 작가|작품)',
  title             VARCHAR(200) NOT NULL,
  author            VARCHAR(100) NOT NULL,
  region            VARCHAR(8)   NOT NULL COMMENT 'kr | en',
  language          VARCHAR(8)   NOT NULL,
  author_death_year SMALLINT     NULL COMMENT 'Gutendex·Wikidata 로 확인한 사망 연도(LLM 값은 쓰지 않음)',
  origin            VARCHAR(16)  NOT NULL COMMENT 'openai | seed | curated | openai_search | official_api | seed_source',
  verified_by       VARCHAR(40)  NULL COMMENT 'gutendex+mediawiki | wikidata+mediawiki | manual',
  status            VARCHAR(16)  NOT NULL COMMENT 'queued | collected | partial | failed | rejected | held(승인 대기 도메인)',
  reason            VARCHAR(40)  NULL COMMENT '제외·실패 사유 코드',
  rights            VARCHAR(255) NULL,
  evidence          JSON         NULL COMMENT '확인 근거(Gutendex ID·Wikidata QID·찾은 문서 제목 등)',
  recheck_at_utc    DATETIME(3)  NULL COMMENT 'rejected 는 이 시각까지 다시 확인하지 않음',
  discover_run_id   BIGINT UNSIGNED NULL,
  first_seen_at_utc DATETIME(3)  NOT NULL,
  updated_at_utc    DATETIME(3)  NOT NULL,
  INDEX idx_crawl_works_status (status, updated_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 수집 대상 페이지(= sources.yaml 항목 · 대시보드 게시글). 자동 발견 대기열과 수집 완료 목록의 원본이고,
-- data/crawler/sources.yaml(대기열)·completed_sources.yaml(완료)은 이 표에서 매번 다시 만드는 사본입니다.
CREATE TABLE IF NOT EXISTS crawl_work_pages (
  page_id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  source_id         VARCHAR(64)  NOT NULL COMMENT 'sources.yaml id(auto_ko_… · auto_en_… · 기본 수집처 id)',
  work_key          CHAR(40)     NOT NULL,
  origin            VARCHAR(16)  NOT NULL COMMENT 'discovered | curated',
  api               VARCHAR(24)  NOT NULL COMMENT '찾은 곳: mediawiki | gutendex | manual',
  name              VARCHAR(255) NOT NULL,
  url               VARCHAR(500) NOT NULL,
  url_hash          CHAR(40)     NOT NULL,
  language          VARCHAR(8)   NOT NULL,
  author            VARCHAR(100) NOT NULL,
  work              VARCHAR(200) NOT NULL,
  rights            VARCHAR(255) NOT NULL,
  mode              VARCHAR(16)  NOT NULL DEFAULT 'static',
  selector          VARCHAR(255) NOT NULL,
  status            VARCHAR(16)  NOT NULL COMMENT 'queued | collected | failed',
  attempts          INT          NOT NULL DEFAULT 0,
  last_error        VARCHAR(200) NULL,
  candidates        INT          NULL,
  saved             INT          NULL COMMENT 'quote_candidates 에 새로 저장된 문장 수',
  body_chars        INT          NULL,
  body_truncated    TINYINT(1)   NOT NULL DEFAULT 0,
  body_text         MEDIUMTEXT   NULL COMMENT '수집한 본문(최대 CRAWL_DISCOVERY_TEXT_MAX_CHARS 자)',
  collect_run_id    BIGINT UNSIGNED NULL,
  queued_at_utc     DATETIME(3)  NOT NULL,
  collected_at_utc  DATETIME(3)  NULL,
  updated_at_utc    DATETIME(3)  NOT NULL,
  UNIQUE KEY uq_work_pages_source (source_id),
  UNIQUE KEY uq_work_pages_url (url_hash),
  INDEX idx_work_pages_status (status, collected_at_utc),
  INDEX idx_work_pages_work (work_key),
  CONSTRAINT fk_work_pages_work FOREIGN KEY (work_key) REFERENCES crawl_works(work_key) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 출처형 자동 발견: 페이지별 추가 정보(출처 유형·이용 확인 상태·수집 방식·원출처 점수·번역 구분·중복 기준).
-- crawl_work_pages 를 바꾸지 않고 옆 표로 두어 기존 DB 에 그대로 적용됩니다(행이 없으면 문학 작품·퍼블릭 도메인으로 봄).
CREATE TABLE IF NOT EXISTS crawl_page_meta (
  page_id        BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  source_type    VARCHAR(24)  NOT NULL DEFAULT 'literature' COMMENT 'literature | speech | interview | publisher_intro | institution_record',
  usage_status   VARCHAR(16)  NOT NULL DEFAULT 'public_domain' COMMENT 'public_domain | licensed | political_speech | needs_review(서비스 금지)',
  collect_mode   VARCHAR(8)   NOT NULL DEFAULT 'full' COMMENT 'full | minimal(후보 문장·짧은 맥락·링크만)',
  organization   VARCHAR(120) NULL COMMENT '기관·출판사',
  published_on   VARCHAR(10)  NULL COMMENT '자료 날짜(YYYY-MM-DD 또는 YYYY)',
  translation    VARCHAR(24)  NOT NULL DEFAULT 'original' COMMENT 'original | own_translation | published_translation | institution_translation',
  primary_score  TINYINT UNSIGNED NULL COMMENT '원출처 우선 점수 0~100',
  domain         VARCHAR(120) NULL,
  dedupe_key     CHAR(40)     NULL COMMENT 'SHA1(말한 사람|날짜|자료명) — URL 과 함께 쓰는 중복 기준',
  UNIQUE KEY uq_page_meta_dedupe (dedupe_key),
  INDEX idx_page_meta_type (source_type, usage_status),
  CONSTRAINT fk_page_meta_page FOREIGN KEY (page_id) REFERENCES crawl_work_pages(page_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 자동 수집 도메인(수집 허용 확인): 승인(approved) · 승인 대기(pending, LLM 이 처음 낸 도메인) · 차단(blocked).
-- 사람이 정한 목록은 crawler/discovery/domains.yaml, 결정 기록은 이 표(python -m crawler.domains approve|block).
CREATE TABLE IF NOT EXISTS crawl_domains (
  domain            VARCHAR(120) NOT NULL PRIMARY KEY,
  status            VARCHAR(12)  NOT NULL COMMENT 'approved | pending | blocked',
  source_types      VARCHAR(120) NULL COMMENT '받을 출처 유형(쉼표)',
  basis             VARCHAR(255) NULL COMMENT '권리 근거·승인 메모(확인한 약관 조항·라이선스 표시·날짜)',
  added_by          VARCHAR(16)  NOT NULL COMMENT 'seed | openai_search | official_api | human',
  sample_url        VARCHAR(500) NULL,
  seen_count        INT          NOT NULL DEFAULT 1,
  first_seen_at_utc DATETIME(3)  NOT NULL,
  updated_at_utc    DATETIME(3)  NOT NULL,
  reviewed_by       VARCHAR(60)  NULL,
  reviewed_at_utc   DATETIME(3)  NULL,
  INDEX idx_crawl_domains_status (status, updated_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 웹크롤러가 부른 외부 API·페이지 수집 기록(대시보드 일·월·연 통계). 키·본문은 저장하지 않고 대상 이름만 남깁니다.
CREATE TABLE IF NOT EXISTS crawl_api_calls (
  call_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  called_at_utc  DATETIME(3)  NOT NULL,
  api            VARCHAR(24)  NOT NULL COMMENT 'openai·openai_search·mediawiki·wikidata·wikiquote·gutendex·nl_isbn·copyright_expired·assembly_*·mofa_speech·page_check·crawl_*',
  purpose        VARCHAR(24)  NOT NULL COMMENT 'suggest | search | verify | pages | collect',
  status         VARCHAR(8)   NOT NULL COMMENT 'success | failure | skipped',
  reason         VARCHAR(32)  NULL COMMENT '실패·제외 사유 코드',
  http_status    SMALLINT     NULL,
  duration_ms    INT          NULL,
  target         VARCHAR(255) NULL,
  response_format VARCHAR(8)  NULL COMMENT 'json | xml(받은 XML 을 JSON 으로 변환함)',
  run_id         BIGINT UNSIGNED NULL,
  INDEX idx_api_calls_time (called_at_utc),
  INDEX idx_api_calls_api_time (api, called_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ── 공공 데이터(Open API 18종) — 호출 기록·응답 항목(중복 검사 후 새 항목만)·질의 캐시 ─────────────
-- 호출 1번 = 1행. 인증키·검색어 원문은 저장하지 않음(params_hash 는 키를 뺀 요청변수의 해시 앞 16자)
CREATE TABLE IF NOT EXISTS openapi_calls (
  call_id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  called_at_utc   DATETIME(3)  NOT NULL,
  source          VARCHAR(30)  NOT NULL COMMENT 'Open API 소스(kosis_list … assembly_policy)',
  dataset         VARCHAR(48)  NOT NULL COMMENT '소스(:종류) — 예: careernet:junior_jobs',
  caller          VARCHAR(16)  NOT NULL COMMENT 'integration | proxy | agent | reference | crawler | warmup',
  status          VARCHAR(8)   NOT NULL COMMENT 'success | failure | skipped',
  reason          VARCHAR(32)  NULL COMMENT '실패·건너뜀 사유 코드(auth_failed·timeout·quota_guard 등)',
  http_status     SMALLINT     NULL,
  duration_ms     INT          NULL,
  response_format VARCHAR(8)   NULL COMMENT 'json | xml(받은 XML 을 JSON 으로 변환함)',
  params_hash     VARCHAR(16)  NULL,
  items           INT          NOT NULL DEFAULT 0 COMMENT '받은 항목 수',
  new_items       INT          NOT NULL DEFAULT 0 COMMENT '새로 저장한 항목 수',
  changed_items   INT          NOT NULL DEFAULT 0 COMMENT '내용이 바뀌어 갱신한 항목 수',
  dup_items       INT          NOT NULL DEFAULT 0 COMMENT '이미 있어 저장하지 않은 항목 수',
  stale           TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '기관 장애로 저장된 지난 데이터로 대신 응답함',
  INDEX idx_openapi_calls_time (called_at_utc),
  INDEX idx_openapi_calls_source_time (source, called_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 응답 항목 1개 = 1행. UNIQUE(dataset, item_key) 로 같은 항목은 한 번만(중복은 저장하지 않고 last_seen·seen_count 만 갱신)
CREATE TABLE IF NOT EXISTS openapi_items (
  item_id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  source            VARCHAR(30)  NOT NULL,
  dataset           VARCHAR(48)  NOT NULL,
  item_key          VARCHAR(191) NOT NULL COMMENT '기관 고유키(ISBN·CONF_ID·qno 등) 또는 h:내용해시',
  content_hash      CHAR(40)     NOT NULL COMMENT '정렬한 JSON 의 SHA1 — 같은 키인데 다르면 바뀐 항목',
  title             VARCHAR(300) NOT NULL,
  subtitle          VARCHAR(300) NULL,
  url               VARCHAR(500) NULL COMMENT 'https 원문 주소만',
  url_hash          CHAR(40)     NULL,
  payload           JSON         NOT NULL COMMENT '응답 항목 원본(JSON 정규화, 필드 길이 제한·키 마스킹)',
  payload_truncated TINYINT(1)   NOT NULL DEFAULT 0,
  license_note      VARCHAR(200) NULL,
  first_caller      VARCHAR(16)  NOT NULL,
  first_seen_at_utc DATETIME(3)  NOT NULL,
  last_seen_at_utc  DATETIME(3)  NOT NULL,
  changed_at_utc    DATETIME(3)  NULL,
  seen_count        INT          NOT NULL DEFAULT 1,
  change_count      INT          NOT NULL DEFAULT 0,
  UNIQUE KEY uq_openapi_items_key (dataset, item_key),
  INDEX idx_openapi_items_source_seen (source, last_seen_at_utc),
  INDEX idx_openapi_items_first (first_seen_at_utc),
  INDEX idx_openapi_items_url (url_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- '참고'·예열 질의 캐시: 같은 요청(키를 뺀 요청변수 해시)은 만료 전까지 저장된 항목으로 응답(서버 여러 대 공유)
CREATE TABLE IF NOT EXISTS openapi_queries (
  dataset         VARCHAR(48)  NOT NULL,
  params_hash     CHAR(40)     NOT NULL,
  source          VARCHAR(30)  NOT NULL,
  item_ids        JSON         NOT NULL COMMENT '응답 순서의 openapi_items.item_id 목록(최대 500)',
  total           INT          NULL,
  raw_format      VARCHAR(8)   NULL,
  fetched_at_utc  DATETIME(3)  NOT NULL,
  expires_at_utc  DATETIME(3)  NOT NULL,
  PRIMARY KEY (dataset, params_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ── 수집 데이터 활용(2026-12-20) — 표를 새로 더하기만 함(기존 표·컬럼은 바꾸지 않음) ─────────────
-- 후보 문장 AI 1차 선별: 후보 1건 = 1행(규칙으로 제외한 문장도 남겨 다시 보지 않음). 학생 글은 없음(수집한 공개 문장만)
CREATE TABLE IF NOT EXISTS candidate_reviews (
  candidate_id    BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  page_id         BIGINT UNSIGNED NULL COMMENT '찾은 게시판 글(crawl_work_pages.page_id) — 기본 수집처 문장은 없을 수 있음',
  stage           VARCHAR(16)  NOT NULL COMMENT 'rule_rejected | rejected | needs_human | passed | promoted | approved | human_rejected',
  reason          VARCHAR(120) NULL COMMENT '제외·보류 사유 코드(쉼표로 구분)',
  score           DECIMAL(4,3) NULL COMMENT 'LLM-as-a-Judge 종합 점수 0~1',
  judge           JSON         NULL COMMENT '판정 항목별 점수와 짧은 이유',
  labels          JSON         NULL COMMENT '라벨 초안(topics, messages, meaning, situations, cautions)',
  engine          VARCHAR(48)  NOT NULL COMMENT 'openai:모델 | heuristic | rule',
  quote_id        VARCHAR(16)  NULL COMMENT '추천 후보로 옮긴 quotes.quote_id(Q10001부터)',
  run_id          BIGINT UNSIGNED NULL COMMENT '자동 실행이면 crawl_runs.run_id',
  reviewed_by     VARCHAR(64)  NULL COMMENT '사람 검토자 계정명(AI 단계는 비움)',
  created_at_utc  DATETIME(3)  NOT NULL,
  updated_at_utc  DATETIME(3)  NOT NULL,
  UNIQUE KEY uq_cand_reviews_quote (quote_id),
  INDEX idx_cand_reviews_stage (stage, updated_at_utc),
  INDEX idx_cand_reviews_page (page_id),
  CONSTRAINT fk_cand_reviews_cand FOREIGN KEY (candidate_id) REFERENCES quote_candidates(candidate_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 데이터 활용 기록: 수집한 글·공공데이터 항목이 '어디에 쓰였는지'(게시판 '데이터 활용' 칸). 대상·용도마다 1행(횟수만 늘림)
CREATE TABLE IF NOT EXISTS data_usage (
  usage_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  target_kind       VARCHAR(16)  NOT NULL COMMENT 'crawl_page | openapi_item',
  target_id         BIGINT UNSIGNED NOT NULL COMMENT 'crawl_work_pages.page_id 또는 openapi_items.item_id',
  usage_type        VARCHAR(24)  NOT NULL COMMENT 'quote_answer | quote_pool | quote_reference | drawing_reference 등(app/db/data_usage.py)',
  use_count         INT          NOT NULL DEFAULT 1,
  first_used_at_utc DATETIME(3)  NOT NULL,
  last_used_at_utc  DATETIME(3)  NOT NULL,
  UNIQUE KEY uq_data_usage (target_kind, target_id, usage_type),
  INDEX idx_data_usage_type (usage_type, last_used_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 추천 결과 없음 기록: 주제·상황 코드만(학생 글·요약·계정 없음) — 다음 작품 찾기가 부족한 주제를 먼저 찾게 함
CREATE TABLE IF NOT EXISTS recommendation_gaps (
  gap_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  created_at_utc  DATETIME(3)  NOT NULL,
  kind            VARCHAR(16)  NOT NULL COMMENT 'no_candidate | llm_none | exhausted',
  topics          JSON         NOT NULL COMMENT '주제 코드 목록',
  modes           JSON         NOT NULL COMMENT '상황 코드 목록',
  cautions        JSON         NOT NULL COMMENT '주의 코드 목록',
  candidates      SMALLINT     NOT NULL DEFAULT 0 COMMENT '거른 뒤 남은 후보 수',
  INDEX idx_rec_gaps_time (created_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS users (
  user_id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  username            VARCHAR(40)  NOT NULL UNIQUE,
  password_hash       VARCHAR(255) NOT NULL COMMENT 'Argon2id',
  role                VARCHAR(16)  NOT NULL DEFAULT 'demo',
  is_active           TINYINT(1)   NOT NULL DEFAULT 1,
  failed_login_count  INT          NOT NULL DEFAULT 0,
  locked_until        DATETIME     NULL,
  created_at          TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 데모 계정 동기화 상태(2026-12-15). 계정 목록의 원본은 설정(운영: Secret Manager)이고, 서버가 켜질 때 users 에 반영합니다.
-- 여러 인스턴스·리비전이 동시에 떠도 '더 새 세대(generation)'의 설정만 반영하도록 마지막 반영 세대를 기록합니다.
-- 비밀번호·해시는 저장하지 않습니다(아이디 목록 지문만).
CREATE TABLE IF NOT EXISTS account_sync_state (
  source          VARCHAR(40)       NOT NULL PRIMARY KEY COMMENT '설정 출처(demo_accounts)',
  generation      INT UNSIGNED      NOT NULL DEFAULT 0 COMMENT 'Secret Manager 버전 번호(로컬은 0)',
  fingerprint     CHAR(16)          NOT NULL COMMENT '아이디 목록 SHA-256 앞 16자(비밀번호 제외)',
  account_count   SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  expires_at_utc  DATETIME          NULL COMMENT '데모 계정 사용 기한(없으면 NULL)',
  synced_by       VARCHAR(80)       NOT NULL DEFAULT '' COMMENT 'Cloud Run 리비전(K_REVISION) 또는 호스트 이름',
  synced_at_utc   DATETIME          NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS conversations (
  conversation_id VARCHAR(40) NOT NULL PRIMARY KEY,
  channel         VARCHAR(20) NOT NULL DEFAULT 'web',
  created_at      TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS recommendations (
  recommendation_id VARCHAR(40)  NOT NULL PRIMARY KEY,
  conversation_id   VARCHAR(40)  NULL,
  summary_hash      CHAR(64)     NOT NULL COMMENT '마스킹 요약의 SHA-256 (같은 입력 재추천 방지)',
  masked_summary    VARCHAR(1000) NOT NULL COMMENT 'PII 마스킹 후 저장',
  quote_id          VARCHAR(16)  NULL,
  status            VARCHAR(16)  NOT NULL COMMENT 'ok | no_result | blocked',
  reason            VARCHAR(300) NULL,
  matched_topics    JSON         NOT NULL,
  matched_messages  JSON         NOT NULL,
  engine            VARCHAR(40)  NOT NULL,
  latency_ms        INT          NOT NULL,
  created_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_rec_conv (conversation_id, created_at),
  INDEX idx_rec_hash (summary_hash),
  CONSTRAINT fk_rec_conv FOREIGN KEY (conversation_id) REFERENCES conversations(conversation_id) ON DELETE SET NULL,
  CONSTRAINT fk_rec_quote FOREIGN KEY (quote_id) REFERENCES quotes(quote_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS reports (
  report_id         VARCHAR(40)  NOT NULL PRIMARY KEY,
  conversation_id   VARCHAR(40)  NULL,
  recommendation_id VARCHAR(40)  NOT NULL,
  title             VARCHAR(100) NOT NULL,
  created_at        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT fk_rep_rec FOREIGN KEY (recommendation_id) REFERENCES recommendations(recommendation_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 그림 놀이: 이미지·힌트 원문은 저장하지 않고 진행 메타데이터만 남깁니다.
CREATE TABLE IF NOT EXISTS drawing_sessions (
  session_id   VARCHAR(40) NOT NULL PRIMARY KEY,
  status       VARCHAR(20) NOT NULL,
  guesses_used TINYINT     NOT NULL DEFAULT 0,
  used_hint    TINYINT(1)  NOT NULL DEFAULT 0,
  outcome      VARCHAR(20) NULL COMMENT 'correct | revealed | ended',
  created_at   TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended_at     TIMESTAMP   NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 그림 놀이 대화 요약(세션당 1행) — 언어 상호작용 개선용 통계. 그림·파일명은 저장하지 않음
CREATE TABLE IF NOT EXISTS drawing_dialogues (
  session_id          VARCHAR(40)  NOT NULL PRIMARY KEY,
  consent             TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '보호자 동의(1이면 대화 글자도 저장 — 개인정보 가림)',
  question_type       VARCHAR(16)  NOT NULL COMMENT 'favorite(마음에 드는 부분) | feeling(그릴 때 기분)',
  outcome             VARCHAR(16)  NULL COMMENT 'correct | revealed | ended | safety',
  guesses_used        TINYINT      NOT NULL DEFAULT 0,
  hints_given         TINYINT      NOT NULL DEFAULT 0,
  child_turns         SMALLINT     NOT NULL DEFAULT 0 COMMENT '아이가 말한(입력한) 횟수',
  child_chars         INT          NOT NULL DEFAULT 0 COMMENT '아이가 말한 글자 수 합',
  reflection_answered TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '마무리 질문에 대답했는지',
  engine              VARCHAR(60)  NULL,
  started_at_utc      DATETIME(3)  NOT NULL,
  closed_at_utc       DATETIME(3)  NULL,
  INDEX idx_drawing_dialogues_started (started_at_utc),
  CONSTRAINT fk_drawing_dialogues_session FOREIGN KEY (session_id) REFERENCES drawing_sessions(session_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 그림 놀이 대화 차례(AI·아이 한 마디 = 1행). text 는 보호자 동의 세션만(개인정보 가림), 없으면 길이·낱말 수만
CREATE TABLE IF NOT EXISTS drawing_turns (
  turn_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  session_id     VARCHAR(40)  NOT NULL,
  turn_no        SMALLINT     NOT NULL,
  speaker        VARCHAR(8)   NOT NULL COMMENT 'ai | child',
  kind           VARCHAR(24)  NOT NULL COMMENT 'guess·ask_hint·hint·retry·reveal·connect·question·reflect·closing·blocked·safety …',
  text           VARCHAR(300) NULL,
  char_len       SMALLINT     NOT NULL DEFAULT 0,
  morph_count    SMALLINT     NOT NULL DEFAULT 0 COMMENT '형태소 수(Kiwi) — 아이 차례만',
  noun_count     SMALLINT     NOT NULL DEFAULT 0 COMMENT '명사 수(Kiwi) — 아이 차례만',
  verdict        VARCHAR(12)  NOT NULL DEFAULT 'pass' COMMENT '가드 판정 pass | blocked | safety',
  engine         VARCHAR(60)  NULL,
  latency_ms     INT          NULL,
  created_at_utc DATETIME(3)  NOT NULL,
  UNIQUE KEY uq_drawing_turns (session_id, turn_no),
  INDEX idx_drawing_turns_time (created_at_utc),
  INDEX idx_drawing_turns_kind (kind, created_at_utc),
  CONSTRAINT fk_drawing_turns_session FOREIGN KEY (session_id) REFERENCES drawing_sessions(session_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 보안 가드 감사 로그 (원문 대신 마스킹 요약만 저장)
CREATE TABLE IF NOT EXISTS guard_events (
  event_id    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  request_id  VARCHAR(40)  NOT NULL,
  graph       VARCHAR(20)  NOT NULL,
  guard       VARCHAR(40)  NOT NULL,
  verdict     VARCHAR(16)  NOT NULL COMMENT 'pass | masked | blocked | safety | fallback(규칙 엔진 대체, 2026-12-22)',
  category    VARCHAR(40)  NULL,
  detail      VARCHAR(300) NULL,
  created_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_guard_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 음성 사용 기록(2026-12-23): 받아쓰기 연결 1개·낭독 1번 = 1행. 숫자만 남깁니다(글·소리·아이디·세션 없음).
-- 쓰는 곳: 하루 상한(서버 여러 대가 함께 셈) · 성공률·첫 반응 시간·비용 점검(scripts/voice_report.py). 90일 뒤 삭제
CREATE TABLE IF NOT EXISTS voice_events (
  event_id        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  created_at_utc  DATETIME(3)  NOT NULL,
  kind            VARCHAR(8)   NOT NULL COMMENT 'stt(받아쓰기) | tts(낭독)',
  feature         VARCHAR(16)  NOT NULL COMMENT 'quote | drawing',
  status          VARCHAR(12)  NOT NULL COMMENT 'ok | empty(말소리 없음) | mismatch(화면 글과 다르게 읽음) | limited | error',
  reason          VARCHAR(40)  NULL COMMENT 'done·limit·idle·browser_gone·stopped·UPSTREAM_*·score_0.42',
  audio_ms        INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '소리 길이(비용 계산)',
  chars           INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '글자 수',
  turns           SMALLINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '받아쓴 한마디 수',
  first_ms        INT UNSIGNED NULL COMMENT '첫 글자(첫 소리)까지 걸린 시간',
  model           VARCHAR(40)  NOT NULL,
  INDEX idx_voice_events_kind (kind, created_at_utc),
  INDEX idx_voice_events_time (created_at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS jobs (
  job_id      VARCHAR(40)  NOT NULL PRIMARY KEY,
  job_type    VARCHAR(30)  NOT NULL,
  status      VARCHAR(16)  NOT NULL COMMENT 'queued | processing | done | failed',
  progress    TINYINT      NOT NULL DEFAULT 0,
  params      JSON         NOT NULL,
  result_path VARCHAR(300) NULL,
  error       VARCHAR(300) NULL,
  created_by  VARCHAR(60)  NOT NULL,
  created_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
