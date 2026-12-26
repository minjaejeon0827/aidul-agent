"""애플리케이션 설정 모듈.

모든 설정값을 환경변수(.env)에서 한 곳으로 읽어 오는 모듈입니다.
Part 4 "9.2 설정값을 한 곳에 모으기" 원칙을 pydantic-settings로 확장했습니다.

디자인 패턴:
    - 싱글톤(Singleton): ``get_settings()`` 가 ``functools.lru_cache`` 로 감싸져 있어
      프로세스 안에서 Settings 객체가 딱 하나만 만들어집니다.

보안 원칙:
    - API 키·DB 비밀번호·JWT 시크릿은 코드에 하드코딩하지 않습니다(시큐어코딩 가이드 "하드코드된 중요정보").
    - 운영(production)에서 필수 비밀값이 비어 있으면 서버 기동을 막습니다(fail-closed).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# backend/ 디렉터리 (app 의 상위)
BACKEND_DIR = Path(__file__).resolve().parents[2]
# 운영에서 JWT 서명 키 최소 길이(HS256 = 256비트 = 32바이트)
JWT_SECRET_MIN_LENGTH = 32


class Settings(BaseSettings):
    """환경변수 기반 설정 객체.

    Attributes:
        env: 실행 환경. ``production`` 이면 Swagger 문서를 끄고 비밀값 검사를 강화합니다.
        llm_provider: ``openai`` 또는 ``offline``. ``auto`` 면 OPENAI_API_KEY 유무로 결정합니다.
        openai_model: 추천 선택·그림 추측에 쓰는 LLM (기본 gpt-6-luna).
        embedding_model: 임베딩 모델 (기본 text-embedding-3-large).
    """

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ── 실행 환경 ────────────────────────────────────────────────
    env: Literal["development", "test", "production"] = "development"
    app_name: str = "아이들 에이전트 (Aidul Agent)"
    app_version: str = "1.0.0"
    log_level: str = "INFO"
    log_json: bool = True

    # ── 웹 보안 ──────────────────────────────────────────────────
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000"
    allowed_hosts: str = "localhost,127.0.0.1,testserver"
    api_keys: SecretStr = SecretStr("")  # 콤마 구분. 서비스 간 호출(챗봇·MCP)용
    jwt_secret: SecretStr = SecretStr("")
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60
    demo_username: str = "demo"
    demo_password: SecretStr = SecretStr("")
    # ── 데모(시연) 계정 — 팀원 여러 명이 각자 로그인(2026-12-15) ──────────
    # "아이디:비밀번호" 를 콤마·줄바꿈으로 구분(예: demo1:0000,demo2:0000). DEMO_USERNAME/DEMO_PASSWORD 와 합쳐지고,
    # 같은 아이디면 이쪽이 우선. 운영(GCP)은 Secret Manager(aidul-demo-accounts)에서 주입 — 코드·이미지에 비밀번호 없음.
    demo_accounts: SecretStr = SecretStr("")
    # 데모 계정 사용 기한. "YYYY-MM-DD"(한국 시각 그날 23:59:59까지) 또는 ISO 시각. 비우거나 none 이면 기한 없음.
    # 형식이 틀리면 데모 로그인을 막습니다(fail-closed) — 서버는 그대로 뜹니다.
    demo_accounts_expire_at: str = ""
    # 계정 설정 세대(운영: Secret Manager 버전 번호). 여러 인스턴스·리비전이 동시에 떠도 '더 새 설정'만 DB 에 반영.
    demo_accounts_version: int = 0
    # 시연용 약한 비밀번호(예: 0000) 허용. 비우면 개발·테스트는 허용, 운영은 거부(시큐어코딩 '취약한 패스워드 허용').
    # 운영에서 쓰려면 명시적으로 true + 사용 기한을 함께 두세요.
    demo_allow_weak_password: bool | None = None
    # 클라이언트 IP 를 X-Forwarded-For 오른쪽에서 몇 번째로 볼지(신뢰하는 프록시 수). 0 = 접속 주소 그대로(로컬·Compose),
    # Cloud Run = 1(Google 프런트엔드가 맨 끝에 붙인 실제 접속 IP). 왼쪽 값은 사용자가 위조할 수 있어 로그인 속도 제한에 쓰지 않음.
    trusted_proxy_hops: int = 0
    max_request_bytes: int = 6 * 1024 * 1024
    rate_limit_default: str = "120/minute"
    rate_limit_recommend: str = "30/minute"
    rate_limit_drawing: str = "40/minute"
    rate_limit_login: str = "5/minute"
    rate_limit_integrations: str = "6/minute"  # 「연동 상태」 점검은 Open API 를 실제로 부르므로 낮게
    rate_limit_crawler: str = "60/minute"  # 「웹크롤러」 탭 조회(DB 읽기만)
    rate_limit_public_data: str = "60/minute"  # 「공공 데이터」 탭 조회(DB 읽기만)
    rate_limit_references: str = "30/minute"  # 오늘의 문장·그림 놀이의 '참고'(저장된 공공 데이터 우선, 없으면 Open API 1회)
    # 운영(production)에서 「연동 상태」 탭을 볼 수 있는 계정(콤마 구분). 개발·테스트에서는 로그인한 모든 계정이 볼 수 있음
    ops_usernames: str = ""
    # 「연동 상태」의 MCP stdio 실행 점검(FastAPI 가 MCP 서버를 잠깐 띄워 도구 목록·FastAPI 왕복 확인).
    # 비우면 개발에서만 켜고, 테스트·운영에서는 끕니다.
    mcp_check: bool | None = None
    mcp_check_timeout_s: float = 25.0
    login_max_failures: int = 5
    login_lock_minutes: int = 10

    # ── LLM / 임베딩 ─────────────────────────────────────────────
    llm_provider: Literal["auto", "openai", "offline"] = "auto"
    openai_api_key: SecretStr = SecretStr("")
    openai_base_url: str | None = None
    openai_model: str = "gpt-6-luna"
    openai_reasoning_effort: str = "low"
    openai_timeout_s: float = 30.0
    # '오늘의 문장' 고르기 호출의 처리 방식(2026-12-24, E2E 3차 N-07): fast = 같은 모델을 더 빠르게(이 호출 요금 2배) | auto = 일반
    openai_select_service_tier: Literal["auto", "fast"] = "fast"
    embedding_model: str = "text-embedding-3-large"
    embedding_dimensions: int = 3072

    # ── 음성(2026-12-23): 받아쓰기(STT)·AI 낭독(TTS) — docs/VOICE_AND_TONE.md ──────────
    # OPENAI_API_KEY 가 있으면 켜집니다(없으면 버튼을 누를 때 안내만). 음성은 저장하지 않고 지나가기만 합니다.
    voice_enabled: bool = True  # false = 음성 기능 모두 끔(다시 빌드하지 않고 끄는 운영 스위치)
    voice_features: str = "quote,drawing"  # 음성을 켤 화면. 예: 어린이 음성 동의 절차 전에는 quote 만
    voice_stt_model: str = "gpt-live-transcribe"
    voice_stt_delay: Literal["", "minimal", "low", "medium", "high", "xhigh"] = "low"  # 빠름 ↔ 정확(비우면 모델 기본값)
    voice_stt_max_s: int = 50  # 받아쓰기 연결 하나의 최대 시간(Cloud Run 요청 제한 60초보다 짧게 — 화면이 이어서 다시 연결)
    voice_stt_idle_s: float = 40.0  # 아무 소리도 오지 않으면 닫기까지
    voice_stt_concurrency: int = 20  # 프로세스당 동시 받아쓰기
    voice_tts_model: str = "gpt-realtime-2.1-mini"
    voice_tts_voice_quote: str = "marin"  # 오늘의 문장 목소리(marin·cedar 가 권장 음질)
    voice_tts_voice_drawing: str = "marin"  # 무슨 그림일까? 목소리
    voice_tts_reasoning: Literal["minimal", "low", "medium", "high"] = "minimal"  # 글을 읽기만 하므로 가장 낮게(지연·비용)
    voice_tts_concurrency: int = 8  # 프로세스당 동시 낭독
    # voice_phrase_keep_s: int = 21_600  # 그림 놀이에서 늘 같은 말의 소리를 다시 쓰는 시간(초, 6시간 · 0 = 매번 새로 읽음)
    voice_phrase_keep_s: int = 21600  # 그림 놀이에서 늘 같은 말의 소리를 다시 쓰는 시간(초, 6시간 · 0 = 매번 새로 읽음)
    voice_connect_timeout_s: float = 8.0
    voice_first_audio_timeout_s: float = 10.0
    voice_ticket_ttl_s: int = 1800  # 낭독 이용권 유효 시간(그림 세션 TTL 과 같게)
    voice_daily_stt_minutes: int = 300  # 하루 받아쓰기 상한(분, 0 = 없음) — 300분 ≈ $5.1(분당 $0.017)
    voice_daily_tts_minutes: int = 120  # 하루 낭독 상한(분, 0 = 없음) — 120분 ≈ $2.9(1분 = 소리 토큰 1,200개)
    rate_limit_voice_dictation: str = "40/minute"  # 사람당 받아쓰기 연결(50초마다 다시 연결 + AI 말이 끝날 때마다)
    rate_limit_voice_speech: str = "40/minute"

    # ── AI 보안 가드 (선택 연동) ──────────────────────────────────
    kanana_safeguard_url: str | None = None  # vLLM 등 OpenAI 호환 서버 (kanana-safeguard-8b)
    kanana_prompt_guard_url: str | None = None  # kanana-safeguard-prompt-2.1b
    kanana_api_key: SecretStr = SecretStr("")
    guard_fail_closed: bool = True

    # ── 데이터 저장소 ────────────────────────────────────────────
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "aidul"
    mysql_password: SecretStr = SecretStr("")
    mysql_database: str = "aidul"
    mysql_unix_socket: str | None = None  # GCP Cloud SQL: /cloudsql/PROJECT:REGION:INSTANCE
    mysql_pool_size: int = 10
    use_mysql: bool = True

    redis_url: str | None = "redis://127.0.0.1:6379/0"
    celery_broker_url: str | None = None
    celery_result_backend: str | None = None
    job_runner: Literal["auto", "celery", "background"] = "auto"

    # ── 데이터 경로 ──────────────────────────────────────────────
    quotes_path: Path = BACKEND_DIR / "data" / "quotes" / "quotes.json"
    index_dir: Path = BACKEND_DIR / "data" / "index"
    reports_dir: Path = BACKEND_DIR / "reports"
    static_dir: Path = BACKEND_DIR / "static"
    font_path: str = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
    topic_classifier_path: Path | None = None  # quantization/ 에서 만든 int8 모델(선택)

    # ── 추천·그림 놀이 파라미터 ──────────────────────────────────
    retrieval_top_k: int = 20
    candidate_k: int = 8
    max_summary_chars: int = 1000
    drawing_max_bytes: int = 12 * 1024 * 1024  # 휴대폰 원본 사진(6~10MB)도 받음
    drawing_max_side: int = 8192  # 예: 4284x5712 원본 — 예전 4096 이면 업로드부터 거절됐음
    drawing_llm_side: int = 1024
    drawing_max_guesses: int = 3
    drawing_session_ttl_s: int = 1800
    drawing_vision_detail: str = "auto"  # OpenAI 이미지 해상도 auto|low|high(평가로 정함)
    drawing_llm_concurrency: int = 8  # 프로세스당 비전 LLM 동시 호출 수(넘치면 규칙 엔진이 대신 말함)
    drawing_llm_wait_s: float = 3.0  # 동시 호출 자리를 기다리는 최대 시간
    drawing_reflection_questions: str = "favorite,feeling"  # 마무리 질문 종류(번갈아 — 비교용)
    drawing_turn_retention_days: int = 180  # 대화 기록(drawing_turns) 보관 일수

    # ── 웹크롤러 자동 수집(Selenium·BS4) ─────────────────────────
    # 웹 서버가 켜져 있으면 개발자가 명령을 치지 않아도 수집기가 정해진 시간대에 스스로 돕니다.
    # 수집기는 FastAPI 와 다른 '별도 프로세스'(우선순위 낮춤)로 실행되어 요청 처리 속도에 영향을 주지 않습니다.
    # 비우면 개발·운영에서 켜고 테스트에서는 끕니다(MySQL 저장소일 때만 동작).
    crawl_schedule: bool | None = None
    crawl_timezone: str = "Asia/Seoul"
    crawl_window_start: str = "00:00"  # 이용이 적은 시간대 시작(이 시각부터 실행)
    crawl_window_end: str = "06:00"  # 이 시각 이후에는 새로 시작하지 않고, 돌던 수집도 멈춥니다
    crawl_interval_minutes: int = 10  # 시간대 안에서 몇 분마다 '할 일'을 확인할지
    crawl_sources_per_run: int = 2  # 한 번에 수집할 소스 수(한 번의 실행을 짧게 유지)
    crawl_source_refresh_hours: float = 20.0  # (CRAWL_RECRAWL_COMPLETED=true 일 때) 성공한 소스를 다시 수집하기까지 · robots 금지 재확인 간격
    crawl_recrawl_completed: bool = False  # false: 이미 모은 페이지(completed_sources.yaml)는 다시 수집하지 않음
    crawl_retry_minutes: int = 30  # 실패한 소스 재시도 간격(실패할수록 2배, 최대 refresh 시간)
    crawl_verify_every_hours: float = 20.0  # 원문 대조(verify_sources) 주기(0 = 자동 실행 안 함)
    crawl_run_timeout_minutes: int = 9  # 한 번 실행의 최대 시간(확인 간격보다 짧아야 함)
    crawl_on_startup: Literal["if_empty", "always", "never"] = "if_empty"  # 서버를 켰을 때 바로 한 번 수집할지
    crawl_startup_delay_s: int = 30  # 서버가 뜬 뒤 첫 수집까지 기다리는 시간(기동 직후 부하 분산)
    crawl_keep_runs: int = 30  # reports/crawler_runs 에 남길 실행 폴더(로그·결과) 수
    crawl_fixtures_dir: Path | None = None  # 오프라인 재현용 고정 HTML 폴더(설정하면 인터넷 대신 이 폴더를 수집)

    # ── 웹크롤러 자동 발견(새 수집처 찾기: LLM 추천 → 검색 API 확인 → 중복 제외 → 대기열) ─────────
    # 하룻밤에 한 번 '아직 수집하지 않은 저작권 만료 작품'을 찾아 data/crawler/sources.yaml(대기열)에 넣고,
    # 수집이 끝나면 completed_sources.yaml(완료 목록)로 옮깁니다. 원본은 MySQL(crawl_works·crawl_work_pages)입니다.
    crawl_discovery: bool = True  # false 면 새 작품 찾기를 하지 않음(기본 수집처 수집·원문 대조는 그대로)
    crawl_discovery_every_hours: float = 20.0  # 새 작품 찾기 주기(20 = 하룻밤 한 번)
    crawl_discovery_works_per_region: int = 10  # 한 번에 찾을 작품 수(대한민국 10 + 영어권 10)
    crawl_discovery_pages_per_work: int = 2  # 작품 하나에서 수집할 페이지 수(장·시 단위 하위 문서)
    # crawl_discovery_review_backlog: int = 500  # (수동 실행 python -m crawler.discover 전용) 검토 대기 '문장' 이 수 이상이면 쉼
    crawl_discovery_review_backlog: int = 20000  # (수동 실행 python -m crawler.discover 전용) 검토 대기 '문장' 이 수 이상이면 쉼
    # 자동 수집 스케줄러의 '사람 검토 속도' 기준(2026-12-18): 문장 수가 아니라 최근 며칠 동안 새로 모은 '글(페이지)' 수.
    # 책 한 권이 문장 수천 개라 문장 기준(500)은 첫 수집 뒤 영원히 넘어 작품 찾기가 멈췄음. 며칠이 지나면 저절로 풀림(기아 방지)
    # crawl_discovery_review_pages: int = 40  # 최근 CRAWL_DISCOVERY_REVIEW_DAYS 일 동안 새로 모은 글이 이 수 이상이면 작품 찾기 쉼
    crawl_discovery_review_pages: int = 500  # 최근 CRAWL_DISCOVERY_REVIEW_DAYS 일 동안 새로 모은 글이 이 수 이상이면 작품 찾기 쉼
    crawl_discovery_review_days: float = 7.0  # 위 기준을 세는 기간(주 1회 검토 주기)
    crawl_discovery_max_attempts: int = 3  # 대기열 페이지가 이 횟수 실패하면 대기열에서 빼고 failed 로 둠
    crawl_discovery_text_max_chars: int = 50_000  # 게시판 '원문'으로 보관할 본문 최대 글자 수
    crawl_discovery_reject_recheck_days: int = 30  # 저작권 확인 실패 등으로 제외한 작품을 다시 확인하기까지
    crawl_discovery_api_interval_s: float = 1.0  # 검색 API(MediaWiki·Wikidata·Gutendex) 연속 호출 간격
    crawl_discovery_llm: Literal["auto", "openai", "seed"] = "auto"  # auto: OpenAI 키가 있으면 LLM, 없으면 기본 목록
    crawl_discovery_dir: Path = BACKEND_DIR / "data" / "crawler"  # sources.yaml·completed_sources.yaml 위치
    crawl_api_call_retention_days: int = 400  # 대시보드 통계용 API 호출 기록 보관 기간
    # 2026-12-09 실행 로그(Wikidata maxlag 8건·Gutendex 시간 초과 4건) 개선
    crawl_discovery_api_retries: int = 3  # maxlag·429·503 을 받으면 Retry-After 를 지키며 다시 시도하는 횟수
    crawl_discovery_api_max_wait_s: float = 30.0  # 다시 시도 전 한 번에 쉬는 최대 시간
    crawl_discovery_wikidata_maxlag: int = 0  # 0 = 읽기 요청에 maxlag 를 붙이지 않음(위키미디어 안내). 5 로 두면 예전 동작
    crawl_discovery_gutendex_timeout_s: float = 20.0  # Gutendex 응답 대기 시간(연속 2번 실패하면 그 실행 동안 건너뜀)
    crawl_discovery_transient_recheck_minutes: int = 30  # 확인 API 일시 장애로 못 본 작품·출처를 다시 확인하기까지
    # 출처형 자동 발견(출판사·작가 공식 소개, 공식 인터뷰·연설·기관 기록)
    crawl_discovery_lanes: str = "literature,official,web"  # 실행할 찾기 방식: 문학 작품 · 공식 연설 Open API · OpenAI 웹 검색
    crawl_discovery_sources_per_run: int = 6  # 웹 검색으로 받을 출처 후보 수(한 번 실행)
    crawl_discovery_official_per_run: int = 4  # 공식 연설 Open API(외교부·국회)에서 가져올 연설 수(한 번 실행)
    crawl_discovery_search_model: str = ""  # 웹 검색 모델(비우면 OPENAI_MODEL). Responses API web_search 를 지원해야 함
    crawl_discovery_web_scope: Literal["open", "approved"] = "open"  # open: 차단 목록만 빼고 검색(새 도메인은 승인 대기)
    crawl_discovery_eraco: str = "제22대,제21대"  # 국회 회의록 API 의 대수(ERACO) — 앞에서부터 조회
    crawl_discovery_minimal_context: int = 1  # 최소 수집 때 후보 문장 앞뒤로 남길 문장 수
    # 2026-12-20: 01:20~01:30 이후 '쉼'만 하던 문제 — 하룻밤 1번(성공하면 20시간 쉼) 대신 예산 안에서 다시 찾기
    crawl_discovery_policy: Literal["budget", "nightly"] = "budget"  # budget: 하룻밤 예산 · nightly: 예전(하룻밤 1번)
    crawl_discovery_per_night: int = 6  # budget: 한 수집 시간대(00:00~06:00)에 작품 찾기 최대 횟수(1~12)
    crawl_discovery_empty_backoff_minutes: int = 30  # budget: 지난 찾기가 0쪽·실패면 다시 찾기까지 쉬는 분(10~360)

    # ── 수집 문장 활용(2026-12-20): 후보 문장 AI 1차 선별 → '오늘의 문장' 추천 후보 ─────────
    # 수집 시간대의 빈 칸(작품 찾기·원문 대조 뒤)에 python -m crawler.curate 가 규칙 검사 → LLM-as-a-Judge → 라벨 초안 →
    # quotes 표(ID Q10001~, review_status=ai_screened)로 옮깁니다. 사람이 승인하면 human_reviewed(docs/CRAWLER_AUTOMATION.md §18).
    curation_enabled: bool = True  # false 면 빈 칸에 선별하지 않음(수동 python -m crawler.curate 는 그대로)
    curation_per_run: int = 120  # 한 칸(9분)에 AI 판정할 문장 수 상한
    curation_batch: int = 12  # LLM 한 번에 판정할 문장 수
    curation_judge: Literal["auto", "openai", "heuristic"] = "auto"  # auto: OpenAI 키가 있으면 LLM, 없으면 규칙 판정
    curation_require_llm: bool | None = None  # 비우면 운영(ENV=production)에서 true — 규칙 판정만으로는 서비스 후보에 올리지 않음
    curation_min_score: float = 0.75  # LLM 판정 종합 점수 기준(0~1) — 이상이면 통과
    curation_max_pool: int = 300  # AI 1차 선별로 서비스 후보에 올릴 최대 문장 수(사람 검토 속도에 맞춤)
    curation_min_chars: int = 10  # 후보 문장 최소 글자 수
    curation_max_chars: int = 90  # 후보 문장 최대 글자 수(화면 카드 1~2줄)
    # '오늘의 문장' 추천이 쓰는 문장 묶음: off(quotes.json 만) · reviewed(+사람 승인한 수집 문장) · screened(+AI 1차 선별 문장)
    # 2026-12-24(E2E 3차 N-03): 기본을 reviewed 로 — 추천의 38%가 사람이 읽지 않은 문장이었고, 소설 속 장면까지 나왔음.
    # 과제 기준은 '최종 목록은 사람이 검토'이므로 사람이 승인한 문장만 나갑니다(docs/templates/CURATION_REVIEW_SHEET.md).
    quote_pool: Literal["off", "reviewed", "screened"] = "reviewed"
    quote_pool_refresh_s: int = 300  # 수집 문장 묶음이 바뀌었는지 확인하는 간격(바뀌면 검색 색인을 뒤에서 다시 만듦)
    quote_recent_fallback: bool = True  # '이번에 본 문장'만 맞을 때 결과 없음 대신 가장 오래전에 본 문장을 다시 보여 줌
    quote_gap_logging: bool = True  # 결과 없음이면 주제·상황 코드만(학생 글 없이) 남겨 다음 작품 찾기 주제로 씀
    # '이 문장을 고른 이유' 말투(2026-12-22): auto = 가벼운 고민은 발랄(MZ)·무거운 맥락은 차분 / calm = 늘 차분(운영 스위치)
    # 원문 문장은 어느 쪽이든 바꾸지 않습니다(제안서 §1 — docs/DESIGN.md D34).
    quote_reason_tone: Literal["auto", "calm"] = "auto"

    # ── 외부 Open API 키 ─────────────────────────────────────────
    data_go_kr_service_key: SecretStr = SecretStr("")
    kosis_api_key: SecretStr = SecretStr("")
    careernet_api_key: SecretStr = SecretStr("")
    easylaw_api_key: SecretStr = SecretStr("")
    nl_cert_key: SecretStr = SecretStr("")  # 국립중앙도서관 Open API 인증키(ISBN 서지정보 cert_key)
    assembly_api_key: SecretStr = SecretStr("")  # 열린국회정보(open.assembly.go.kr) 인증키(KEY)
    openapi_timeout_s: float = 10.0
    openapi_cache_ttl_s: int = 3600
    # ── 공공 데이터 저장·참고(app/public_data) ──────────────────────
    public_data_store: bool = True  # Open API 응답 항목을 중복 검사 후 MySQL(openapi_items)에 저장(MySQL 일 때만)
    public_data_references: bool = True  # 오늘의 문장·그림 놀이 화면에 '참고'(공공 데이터) 보여 주기
    public_data_reference_timeout_s: float = 6.0  # '참고' 한 번을 만드는 최대 시간(넘으면 저장된 것만)
    public_data_call_retention_days: int = 400  # openapi_calls 보관(12개월 그래프 + 여유)
    public_data_daily_limits: str = ""  # 소스별 하루 호출 상한 JSON(예: {"assembly_guest": 5000}). 비우면 기본표(catalog)

    # ── 검증기 ───────────────────────────────────────────────────
    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        """로그 레벨 문자열을 대문자로 정규화합니다."""
        return value.upper()

    @model_validator(mode="after")
    def _check_production_secrets(self) -> "Settings":
        """운영 환경에서 필수 비밀값이 비어 있으면 기동을 막습니다(fail-closed)."""
        if self.env == "production":
            missing = [
                name
                for name, value in (
                    ("JWT_SECRET", self.jwt_secret),
                    ("API_KEYS", self.api_keys),
                    ("MYSQL_PASSWORD", self.mysql_password),
                )
                if not value.get_secret_value()
            ]
            if missing:
                raise ValueError(f"운영 환경 필수 비밀값 누락: {', '.join(missing)}")
            # 로그인 토큰 서명 키(2026-12-15): 저장소에 공개된 예시 값('change-me…')이나 짧은 키로는
            # 누구나 JWT 를 위조할 수 있음(시큐어코딩 '하드코드된 중요정보'·'충분하지 않은 키 길이', HS256 은 32바이트 이상).
            # Docker Compose 로 .env.example 을 복사해 운영 모드로 켤 때 실제로 생기는 일이라 기동 전에 막습니다.
            jwt_secret = self.jwt_secret.get_secret_value()
            if len(jwt_secret) < JWT_SECRET_MIN_LENGTH or jwt_secret.lower().startswith("change-me"):
                raise ValueError(
                    "운영 환경 JWT_SECRET 이 예시 값(change-me…)이거나 32자보다 짧아요. 무작위 값으로 바꾸세요: "
                    'python3 -c "import secrets; print(secrets.token_urlsafe(48))" (Compose 는 ./deploy/local/compose.sh fix)'
                )
            if "*" in self.cors_origins:
                raise ValueError("운영 환경에서는 CORS_ORIGINS='*' 를 허용하지 않습니다.")
        return self

    # ── 편의 속성 ────────────────────────────────────────────────
    @property
    def cors_origins_list(self) -> list[str]:
        """CORS 허용 출처 목록."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def allowed_hosts_list(self) -> list[str]:
        """TrustedHostMiddleware 허용 호스트 목록."""
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

    @property
    def api_keys_set(self) -> set[str]:
        """서비스 간 호출용 API 키 집합."""
        raw = self.api_keys.get_secret_value()
        return {k.strip() for k in raw.split(",") if k.strip()}

    @field_validator("mcp_check", mode="before")
    @classmethod
    def _empty_means_auto(cls, value: object) -> object:
        """``MCP_CHECK=`` 처럼 값이 비어 있으면 '자동(개발에서만)'으로 봅니다."""
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def mcp_check_enabled(self) -> bool:
        """MCP stdio 실행 점검을 할지."""
        return self.mcp_check if self.mcp_check is not None else self.env == "development"

    @field_validator("demo_allow_weak_password", mode="before")
    @classmethod
    def _empty_weak_flag_means_auto(cls, value: object) -> object:
        """빈 문자열이면 None(환경에 따라 자동)."""
        return None if value == "" else value

    @field_validator("trusted_proxy_hops", "demo_accounts_version")
    @classmethod
    def _non_negative(cls, value: int) -> int:
        """음수는 허용하지 않습니다(0 이상)."""
        if value < 0:
            raise ValueError("0 이상이어야 합니다.")
        return value

    @property
    def weak_demo_password_allowed(self) -> bool:
        """시연용 약한 비밀번호 허용 여부(비우면 운영만 거부)."""
        if self.demo_allow_weak_password is None:
            return not self.is_production
        return bool(self.demo_allow_weak_password)

    @property
    def demo_accounts_expire_at_utc(self) -> datetime | None:
        """데모 계정 사용 기한(UTC). 비우면 None.

        Raises:
            ValueError: 형식이 틀린 경우(호출하는 쪽에서 fail-closed 로 처리).
        """
        raw = self.demo_accounts_expire_at.strip()
        if raw.lower() in ("", "none", "-"):  # deploy.sh 는 '기한 없음'을 none 으로 남김(빈 값과 '설정 안 함' 구분)
            return None
        kst = timezone(timedelta(hours=9))  # tzdata 없는 Windows 에서도 같은 결과
        if len(raw) == 10:
            day = date.fromisoformat(raw)  # YYYY-MM-DD → 그날 한국 시각 23:59:59
            return datetime.combine(day, time(23, 59, 59), tzinfo=kst).astimezone(timezone.utc)
        value = datetime.fromisoformat(raw)
        if value.tzinfo is None:
            value = value.replace(tzinfo=kst)
        return value.astimezone(timezone.utc)

    @field_validator("crawl_schedule", "crawl_fixtures_dir", "curation_require_llm", mode="before")
    @classmethod
    def _empty_crawl_value_means_auto(cls, value: object) -> object:
        """``CRAWL_SCHEDULE=``·``CRAWL_FIXTURES_DIR=`` 처럼 값이 비어 있으면 '설정 안 함'으로 봅니다."""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("crawl_interval_minutes")
    @classmethod
    def _check_crawl_interval(cls, value: int) -> int:
        """확인 간격은 1분~6시간."""
        if not 1 <= value <= 360:
            raise ValueError("CRAWL_INTERVAL_MINUTES 는 1~360 사이여야 해요.")
        return value

    @property
    def crawl_schedule_enabled(self) -> bool:
        """웹크롤러 자동 수집을 켤지(비우면 개발·운영 켬, 테스트 끔)."""
        return self.crawl_schedule if self.crawl_schedule is not None else self.env != "test"

    @property
    def voice_features_set(self) -> set[str]:
        """음성을 켤 화면 이름 집합."""
        return {f.strip() for f in self.voice_features.split(",") if f.strip()}

    @field_validator("voice_stt_max_s")
    @classmethod
    def _check_voice_max(cls, value: int) -> int:
        """받아쓰기 연결 시간 10~3300초(Cloud Run 최대 60분보다 짧게)."""
        if not 10 <= value <= 3300:
            raise ValueError("VOICE_STT_MAX_S 는 10~3300 사이여야 해요.")
        return value

    @property
    def curation_llm_required(self) -> bool:
        """후보 선별에서 LLM 판정을 반드시 요구할지(비우면 운영만 true — 규칙 판정만으로 서비스 후보에 올리지 않음)."""
        return self.curation_require_llm if self.curation_require_llm is not None else self.env == "production"

    @property
    def ops_usernames_set(self) -> set[str]:
        """운영 환경에서 「연동 상태」를 볼 수 있는 계정 집합."""
        return {u.strip() for u in self.ops_usernames.split(",") if u.strip()}

    @property
    def effective_llm_provider(self) -> Literal["openai", "offline"]:
        """``auto`` 를 실제 공급자로 해석합니다. 키가 없으면 오프라인(규칙 기반) 엔진을 씁니다."""
        if self.llm_provider == "auto":
            return "openai" if self.openai_api_key.get_secret_value() else "offline"
        return self.llm_provider

    @property
    def is_production(self) -> bool:
        """운영 환경 여부."""
        return self.env == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Settings 싱글톤을 반환합니다.

    Returns:
        Settings: 프로세스 전역에서 공유하는 설정 객체.

    Raises:
        ValueError: 운영 환경에서 필수 비밀값이 누락된 경우.
    """
    try:
        settings = Settings()
        logger.debug("설정 로드 완료 env=%s llm=%s", settings.env, settings.effective_llm_provider)
        return settings
    except Exception:
        logger.exception("설정 로드 실패 — 환경변수를 확인하세요.")
        raise
