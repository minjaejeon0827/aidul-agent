-- =====================================================================
-- 아이들 에이전트 (Aideul Agent) MySQL 8 스키마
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

-- 보안 가드 감사 로그 (원문 대신 마스킹 요약만 저장)
CREATE TABLE IF NOT EXISTS guard_events (
  event_id    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  request_id  VARCHAR(40)  NOT NULL,
  graph       VARCHAR(20)  NOT NULL,
  guard       VARCHAR(40)  NOT NULL,
  verdict     VARCHAR(16)  NOT NULL COMMENT 'pass | masked | blocked | safety',
  category    VARCHAR(40)  NULL,
  detail      VARCHAR(300) NULL,
  created_at  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_guard_created (created_at)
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
