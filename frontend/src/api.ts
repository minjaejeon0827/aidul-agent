// 아이들 에이전트 API 클라이언트
// - fetch 를 주입받아 테스트에서 가짜 응답을 넣을 수 있게 합니다(참고 코드의 ApiClient 구조와 동일).
// - 토큰은 메모리에만 둡니다(localStorage 미사용 → XSS 로 토큰이 새는 범위를 줄임).
// - 오류 응답 본문은 detail 만 꺼내 ApiError 로 던집니다. 화면에는 사람이 읽을 문장만 보여 줍니다.

export class ApiError extends Error {
  constructor(
    public readonly statusCode: number,
    public readonly detail: unknown,
    public readonly code?: string,
  ) {
    super(`API request failed with status ${statusCode}`);
    this.name = "ApiError";
  }
}

export type TopicCode = "STUDY" | "CAREER" | "FRIEND" | "FAMILY" | "SELF" | "EMOTION";

export type TokenResponse = { access_token: string; token_type: "bearer"; expires_in: number };

export type QuoteOut = {
  quote_id: string;
  text: string;
  author: string;
  work_title: string;
  source_type: string;
  source: string;
  source_url: string | null;
  translator: string | null;
  translation_type: string;
  original_text: string | null;
};

export type SafetyNotice = { message: string; resources: { name: string; contact: string; note: string }[] };

export type RecommendResponse = {
  request_id: string;
  recommendation_id: string | null;
  status: "ok" | "no_result" | "blocked";
  quote: QuoteOut | null;
  reason: string | null;
  matched_topics: string[];
  matched_messages: string[];
  safety_notice: SafetyNotice | null;
  block_code: string | null;
  engine: Record<string, string>;
  reused: boolean;
  latency_ms: number;
  /** '이 문장을 고른 이유' 말투(발랄·차분). 원문 문장은 말투와 상관없이 저장 원문 그대로예요. */
  reason_tone?: "playful" | "calm" | null;
  /** 음성 모드에서 '이 문장을 고른 이유'를 읽어 줄 이용권(인용문은 들어 있지 않음). 읽을 수 없으면 null. */
  speech_ticket?: string | null;
};

export type RecommendPayload = {
  summary: string;
  recent_quote_ids: string[];
  topic_tags?: TopicCode[];
  conversation_id?: string;
  force_new?: boolean;
};

export type ReportPreview = { report_id: string; title: string; created_at: string; recommendation: RecommendResponse };

export type JobCreateResponse = { job_id: string; status: "queued" | "processing"; message: string; status_url: string };
export type JobStatusResponse = {
  job_id: string;
  job_type: string;
  status: "queued" | "processing" | "done" | "failed";
  progress: number;
  download_url: string | null;
  error: string | null;
};

// 그림 놀이 대화 단계: 추측 → (아니야) 힌트 기다림 → 다시 추측 … → (정답) 마무리 질문 → 끝
export type GameStatus = "guessing" | "awaiting_hint" | "awaiting_reveal" | "reflecting" | "closed";
export type Outcome = "correct" | "revealed" | "ended" | "safety";
export type DrawingAction = "correct" | "wrong" | "hint" | "retry" | "reveal" | "reflect" | "skip" | "end";
export type GuessTurn = { round: number; guess: string; subject?: string; clues: string[]; hint_used: boolean };
export type DialogueTurn = { speaker: "ai" | "child"; kind: string; text: string };
export type DrawingSession = {
  session_id: string;
  status: GameStatus;
  outcome: Outcome | null;
  round: number;
  max_rounds: number;
  message: string;
  question: string | null;
  guesses: GuessTurn[];
  turns: DialogueTurn[];
  answer: string | null;
  elements: string[];
  /** 지금 누를 수 있는 행동 — 서버의 상태 기계가 정해 주고 화면은 그대로 따릅니다. */
  allowed_actions: DrawingAction[];
  can_hint: boolean;
  engine: Record<string, string>;
  image_stored: boolean;
  image_deleted: boolean;
  latency_ms: number;
  /** 음성 모드에서 이번 AI 말을 읽어 줄 이용권. */
  speech_ticket?: string | null;
};

export type VoiceFeature = "quote" | "drawing";
export type VoiceInfo = {
  features: Record<VoiceFeature, boolean>;
  stt_model: string;
  tts_model: string;
  sample_rate: number;
  max_seconds: number;
  message: string | null;
};

export type Feedback = "correct" | "wrong" | "hint" | "retry";

export type Me = { subject: string; kind: "user" | "service"; scopes: string[]; can_check_integrations: boolean };

// 「연동 상태」 점검 결과. ok=정상, warn=확인 필요, error=문제 있음, off=사용 안 함(설정 전)
export type CheckStatus = "ok" | "warn" | "error" | "off";
export type SubCheck = { label: string; status: CheckStatus; summary: string };
export type ComponentCheck = {
  id: "fastapi" | "database" | "redis" | "celery" | "mcp" | "crawler";
  name: string;
  status: CheckStatus;
  summary: string;
  hint: string | null;
  latency_ms: number | null;
  facts: Record<string, unknown>;
  checks?: SubCheck[];
};
export type SourceCheck = {
  source: string;
  title: string;
  status: CheckStatus;
  summary: string;
  code: string | null;
  items: number | null;
  latency_ms: number | null;
};
export type KeyCheck = {
  env: string;
  name: string;
  configured: boolean;
  status: CheckStatus;
  summary: string;
  hint: string | null;
  sources: SourceCheck[];
};
export type IntegrationReport = {
  overall: "ok" | "warn" | "error";
  checked_at: string;
  duration_ms: number;
  openapi_probed: boolean;
  counts: Record<CheckStatus, number>;
  components: ComponentCheck[];
  openapi: KeyCheck[];
};

// 「웹크롤러」 탭(데이터 수집 조회). 검색 API 13종(OpenAI·위키미디어·도서·저작권 목록·공공 연설 Open API 14~18·출처 확인)은
// 4개 묶음(groups)으로 파이를 그리고, 묶음 안 API 별 건수는 범례·표에 모두 나옵니다. 수집 = 페이지 내려받기(httpx·BS4 / Selenium / PDF / Open API)
export type CrawlerApiSlice = { api: string; label: string; total: number; success: number; failure: number; skipped: number };
export type CrawlerApiGroup = CrawlerApiSlice & { group: string; apis: CrawlerApiSlice[] };
export type CrawlerReason = { reason: string; label: string; count: number };
export type CrawlerPeriod = {
  key: "day" | "month" | "year";
  label: string;
  start: string;
  end: string;
  search: {
    total: number;
    success: number;
    failure: number;
    skipped: number;
    xml_converted: number;
    by_api: CrawlerApiSlice[];
    groups?: CrawlerApiGroup[];
    reasons: CrawlerReason[];
    skipped_reasons: CrawlerReason[];
  };
  collect: { total: number; success: number; failure: number; reasons: CrawlerReason[] };
};
export type CrawlerTrend = {
  months: string[];
  labels: string[];
  apis: { api: string; label: string; values: number[] }[];
  groups?: { api: string; label: string; values: number[] }[];
  collect_success: number[];
  collect_failure: number[];
};
export type CrawlerDashboard = {
  date: string;
  timezone: string;
  generated_at: string;
  periods: CrawlerPeriod[];
  trend: CrawlerTrend;
  /** empty: 수집 완료 글 중 문장이 0개인 글(본문 없음·전부 제외 — E2E 2차 F-05) */
  board: { collected: number; queued: number; failed: number; works: Record<string, number>; empty?: number };
  sources?: CrawlerSources | null;
  /** 2026-12-20 수집 문장 활용: 선별 단계별 수 · 지금 추천 후보 수 · 답으로 쓰인 글 수 · 선별 전 문장 수 */
  curation?: { stages: Record<string, number>; pool: number; answered_pages: number; pending: number } | null;
  labels: { apis: Record<string, string>; reasons: Record<string, string>; [key: string]: Record<string, string> };
};
/** 두 게시판(웹크롤러·공공 데이터)이 같은 이름으로 쓰는 공통 칸(2026-12-20). */
export type BoardCommon = {
  title: string;
  collected_at?: string | null;
  /** 데이터 활용 코드(quote_answer·quote_pool·quote_reference·drawing_reference …) */
  usage_type?: string[];
  /** 데이터 활용 화면 이름(예: "오늘의 문장 - AI 답변") */
  usage_labels?: string[];
};
export type CrawlerSourceCount = { pages: number; collected: number; queued: number; candidates: number; label: string };
export type CrawlerSources = {
  by_type: (CrawlerSourceCount & { type: string })[];
  by_usage: (CrawlerSourceCount & { usage: string; servable: boolean })[];
  matrix: { type: string; usage: string; pages: number }[];
  servable_candidates: number;
  review_candidates: number;
  held: number;
  domains: Record<string, number>;
};
export type CrawlerPost = {
  id: number;
  source_id: string;
  title: string;
  author: string;
  work: string;
  language: string;
  origin: "discovered" | "curated" | string;
  api: string;
  url: string | null;
  candidates: number;
  saved: number | null;
  body_chars: number | null;
  collected_at: string | null;
  source_type?: string;
  usage_status?: string;
  servable?: boolean;
  usage_type?: string[];
  usage_labels?: string[];
};
export type CrawlerPostPage = { items: CrawlerPost[]; total: number; page: number; size: number };
export type CrawlerPostDetail = Omit<CrawlerPost, "body_chars"> & {
  api_label: string;
  rights: string | null;
  mode: string;
  body: string;
  body_chars: number | null;
  body_truncated: boolean;
  attempts: number;
  queued_at: string | null;
  author_death_year: number | null;
  verified_by: string | null;
  work_origin: string | null;
  evidence: Record<string, unknown>;
  links: { label: string; url: string }[];
  sentences: { text: string; status: string; reason: string | null }[];
  source_type_label?: string;
  usage_label?: string;
  collect_mode?: string;
  organization?: string | null;
  published_on?: string | null;
  translation?: string;
  translation_label?: string;
  primary_score?: number | null;
  domain?: string | null;
  curation?: { stages?: Record<string, number>; quotes?: string[] };
};
export type CrawlerPostQuery = {
  page?: number;
  size?: number;
  q?: string;
  language?: string;
  origin?: string;
  source_type?: string;
  usage?: string;
  usage_type?: string;
};

// ── 공공 데이터(Open API 18종) ────────────────────────────────
/** '참고' 카드 — service(Open API 서비스 이름)·provider(기관)는 언제나 있습니다. */
export type ReferenceItem = { title: string; subtitle: string; url: string | null };
export type ReferenceCard = {
  key: string;
  title: string;
  description: string;
  source: string;
  number: number;
  service: string;
  provider: string;
  license_note: string;
  as_of: string | null;
  stale: boolean;
  items: ReferenceItem[];
  finder: { regions: { code: string; label: string }[] } | null;
};
export type ReferenceList = { cards: ReferenceCard[]; enabled: boolean };
export type YouthCenterList = { region: string; region_label: string; service: string; card: ReferenceCard };

export type PublicGroup = "youth" | "life" | "books" | "speech";
export type PublicSourceStat = {
  source: string;
  number: number;
  label: string;
  group: string;
  total: number;
  success: number;
  failure: number;
  skipped: number;
  items: number;
  new_items: number;
  changed_items: number;
  dup_items: number;
};
export type PublicGroupStat = {
  group: string;
  label: string;
  total: number;
  success: number;
  failure: number;
  skipped: number;
  sources: PublicSourceStat[];
};
export type PublicReason = { reason: string; label: string; family: string; count: number };
export type PublicPeriod = {
  key: "day" | "month" | "year";
  label: string;
  start: string;
  end: string;
  total: number;
  success: number;
  failure: number;
  skipped: number;
  xml_converted: number;
  stale: number;
  items: number;
  new_items: number;
  changed_items: number;
  dup_items: number;
  /** 받았지만 저장 대상이 아닌 항목(연동 점검 시험 응답·상담글 종류). 받은 = 새로 저장 + 바뀜 + 중복 + 이것 */
  unstored_items?: number;
  sources: PublicSourceStat[];
  groups: PublicGroupStat[];
  reasons: PublicReason[];
  reason_families: { family: string; label: string; count: number }[];
  skipped_reasons: PublicReason[];
  callers: { caller: string; label: string; success: number; failure: number; skipped: number; unstored?: number }[];
};
export type PublicTrendSeries = { key: string; label: string; values: number[]; number?: number | null; group?: string | null };
export type PublicDashboard = {
  date: string;
  timezone: string;
  generated_at: string;
  periods: PublicPeriod[];
  trend: {
    months: string[];
    labels: string[];
    groups: PublicTrendSeries[];
    sources: PublicTrendSeries[];
    success: number[];
    failure: number[];
    skipped: number[];
    new_items: number[];
  };
  storage: {
    items: number;
    seen: number;
    duplicates_skipped: number;
    changed: number;
    sources: { source: string; number: number; label: string; group: string; items: number; changed: number; changes: number; seen: number; last_seen: string | null }[];
  };
  quota: { source: string; number: number; label: string; used: number; limit: number }[];
  catalog: {
    source: string;
    number: number;
    service: string;
    provider: string;
    group: string;
    group_label: string;
    usage: string;
    daily_limit: number;
    configured: boolean | null;
  }[];
  labels: { groups: Record<string, string>; reasons: Record<string, string>; families: Record<string, string>; callers: Record<string, string>; statuses: Record<string, string> };
};
export type PublicItem = {
  id: number;
  source: string;
  number: number | null;
  service: string;
  group: string | null;
  dataset: string;
  title: string;
  subtitle: string | null;
  url: string | null;
  first_caller: string;
  first_seen: string | null;
  last_seen: string | null;
  seen_count: number;
  change_count: number;
  collected_at?: string | null;
  source_type?: string | null;
  usage_type?: string[];
  usage_labels?: string[];
};
export type PublicItemPage = { items: PublicItem[]; total: number; page: number; size: number };
export type PublicItemDetail = Omit<PublicItem, "first_seen" | "last_seen"> & {
  provider: string;
  usage: string;
  item_key: string;
  license_note: string;
  first_caller_label: string;
  first_seen: string | null;
  last_seen: string | null;
  changed_at: string | null;
  truncated: boolean;
  fields: { key: string; value: string }[];
  usage_detail?: { usage_type: string; label: string; count: number; first_used: string | null; last_used: string | null }[];
};
export type PublicItemQuery = { page?: number; size?: number; q?: string; group?: string; source?: string; usage_type?: string };

/** 그림 파일 한도(MB). 화면 안내·413 안내·업로드 전 검사가 같은 값을 씁니다(E2E 2차: 5MB·12MB 안내가 달랐음). */
export const DRAWING_MAX_MB = 12;

/** 화면에 보여 줄 오류 문장(내부 정보 없이). */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.statusCode === 401) return "로그인이 끝났어요. 다시 로그인해 주세요.";
    if (error.statusCode === 403) return "이 기능을 쓸 권한이 없어요.";
    if (error.statusCode === 413) return `파일이 너무 커요. ${DRAWING_MAX_MB}MB 이하 그림을 올려 주세요.`;
    if (error.statusCode === 429) return "요청이 많아요. 잠시 뒤에 다시 눌러 주세요.";
    if (typeof error.detail === "string" && error.statusCode < 500) return error.detail;
    if (error.statusCode >= 500) return "서버에서 문제가 생겼어요. 잠시 뒤에 다시 시도해 주세요.";
    return "입력한 내용을 다시 확인해 주세요.";
  }
  return "서버에 연결하지 못했어요. 인터넷 연결을 확인해 주세요.";
}

export class ApiClient {
  private token: string | null = null;

  constructor(
    private readonly baseUrl = "",
    private readonly fetcher: typeof fetch = fetch.bind(globalThis),
  ) {}

  get isAuthenticated(): boolean {
    return this.token !== null;
  }

  setToken(token: string | null): void {
    this.token = token;
  }

  private async raw(path: string, init: RequestInit = {}): Promise<Response> {
    const headers = new Headers(init.headers);
    if (this.token) headers.set("Authorization", `Bearer ${this.token}`);
    const response = await this.fetcher(`${this.baseUrl}${path}`, { ...init, headers, credentials: "same-origin" });
    if (!response.ok) {
      const text = await response.text();
      let body: unknown = text;
      try {
        body = text ? JSON.parse(text) : {};
      } catch {
        body = "서버가 JSON이 아닌 오류 응답을 반환했습니다.";
      }
      const detail = typeof body === "object" && body !== null && "detail" in body ? (body as { detail: unknown }).detail : body;
      const code = typeof body === "object" && body !== null && "code" in body ? String((body as { code: unknown }).code) : undefined;
      throw new ApiError(response.status, detail, code);
    }
    return response;
  }

  private async json<T>(path: string, init: RequestInit = {}): Promise<T> {
    const headers = new Headers(init.headers);
    if (init.body && !(init.body instanceof FormData) && !(init.body instanceof URLSearchParams)) {
      headers.set("Content-Type", "application/json");
    }
    const response = await this.raw(path, { ...init, headers });
    if (response.status === 204) return {} as T;
    return (await response.json()) as T;
  }

  async login(username: string, password: string): Promise<TokenResponse> {
    const body = new URLSearchParams({ username, password, grant_type: "password" });
    const token = await this.json<TokenResponse>("/api/v1/auth/token", { method: "POST", body });
    this.token = token.access_token;
    return token;
  }

  logout(): void {
    this.token = null;
  }

  /** 로그인한 계정 정보와 화면에서 쓸 수 있는 기능(「연동 상태」 탭 표시 여부). */
  me(): Promise<Me> {
    return this.json("/api/v1/auth/me");
  }

  /** FastAPI·MySQL·Redis·Celery·Open API 키 점검. probeOpenApi=true 면 Open API 를 실제로 1건씩 호출합니다. */
  integrationStatus(probeOpenApi = true): Promise<IntegrationReport> {
    return this.json(`/api/v1/integrations/status?probe_openapi=${probeOpenApi ? "true" : "false"}`);
  }

  /** 웹크롤러 수집 통계(DAY·MONTH·YEAR, 최근 12개월). date 는 YYYY-MM-DD(비우면 오늘). */
  crawlerDashboard(date?: string): Promise<CrawlerDashboard> {
    const query = date ? `?date=${encodeURIComponent(date)}` : "";
    return this.json(`/api/v1/crawler/dashboard${query}`);
  }

  /** 수집 완료 게시판(최근 수집 순). */
  crawlerPosts(query: CrawlerPostQuery = {}): Promise<CrawlerPostPage> {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    const text = params.toString();
    return this.json(`/api/v1/crawler/posts${text ? `?${text}` : ""}`);
  }

  /** 게시글 상세(원문·권리 근거·뽑은 문장). */
  crawlerPost(id: number): Promise<CrawlerPostDetail> {
    return this.json(`/api/v1/crawler/posts/${encodeURIComponent(String(id))}`);
  }

  /** 공공 데이터 수집 통계(DAY·MONTH·YEAR, 최근 12개월). date 는 YYYY-MM-DD(비우면 오늘). */
  publicDataDashboard(date?: string): Promise<PublicDashboard> {
    const query = date ? `?date=${encodeURIComponent(date)}` : "";
    return this.json(`/api/v1/public-data/dashboard${query}`);
  }

  /** 저장된 공공 데이터 게시판(최근 처음 받은 순). */
  publicDataItems(query: PublicItemQuery = {}): Promise<PublicItemPage> {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    const text = params.toString();
    return this.json(`/api/v1/public-data/items${text ? `?${text}` : ""}`);
  }

  /** 저장된 항목 원본. */
  publicDataItem(id: number): Promise<PublicItemDetail> {
    return this.json(`/api/v1/public-data/items/${encodeURIComponent(String(id))}`);
  }

  /** 오늘의 문장 '참고'(공공 데이터). */
  recommendationReferences(recommendationId: string): Promise<ReferenceList> {
    return this.json(`/api/v1/public-data/references/recommendation/${encodeURIComponent(recommendationId)}`);
  }

  /** 무슨 그림일까? '참고' — 단어는 서버에서 저장·외부 전송하지 않습니다. */
  drawingReferences(words: string[]): Promise<ReferenceList> {
    return this.json("/api/v1/public-data/references/drawing", { method: "POST", body: JSON.stringify({ words }) });
  }

  /** 지역 청소년상담복지센터. */
  youthCenters(region: string): Promise<YouthCenterList> {
    return this.json(`/api/v1/public-data/youth-centers?region=${encodeURIComponent(region)}`);
  }

  recommend(payload: RecommendPayload): Promise<RecommendResponse> {
    return this.json("/api/v1/quotes/recommend", { method: "POST", body: JSON.stringify(payload) });
  }

  getRecommendation(recommendationId: string): Promise<RecommendResponse> {
    return this.json(`/api/v1/recommendations/${encodeURIComponent(recommendationId)}`);
  }

  createReport(recommendationId: string): Promise<ReportPreview> {
    return this.json(`/api/v1/recommendations/${encodeURIComponent(recommendationId)}/report`, { method: "POST" });
  }

  requestCard(recommendationId: string): Promise<JobCreateResponse> {
    return this.json("/api/v1/jobs/card", { method: "POST", body: JSON.stringify({ recommendation_id: recommendationId }) });
  }

  jobStatus(jobId: string): Promise<JobStatusResponse> {
    return this.json(`/api/v1/jobs/${encodeURIComponent(jobId)}`);
  }

  async download(path: string): Promise<Blob> {
    if (!path.startsWith("/api/v1/jobs/")) throw new ApiError(400, "허용되지 않은 다운로드 경로예요.");
    const response = await this.raw(path);
    return response.blob();
  }

  /** 그림 올리기. consent=보호자가 아이 말(개인정보 가림)을 서비스 개선용으로 저장하는 데 동의했는지. */
  startDrawing(file: Blob, filename: string, consent = false): Promise<DrawingSession> {
    const form = new FormData();
    form.append("image", file, filename);
    form.append("consent_dialogue", consent ? "true" : "false");
    return this.json("/api/v1/drawing/sessions", { method: "POST", body: form });
  }

  sendFeedback(sessionId: string, feedback: Feedback, hintText?: string): Promise<DrawingSession> {
    const body: Record<string, string> = { feedback };
    if (hintText) body.hint_text = hintText;
    return this.json(`/api/v1/drawing/sessions/${encodeURIComponent(sessionId)}/feedback`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  reveal(sessionId: string, answerText: string): Promise<DrawingSession> {
    return this.json(`/api/v1/drawing/sessions/${encodeURIComponent(sessionId)}/reveal`, {
      method: "POST",
      body: JSON.stringify({ answer_text: answerText }),
    });
  }

  /** 마무리 질문에 대답하기(skip=true 면 '다음에 말할래'). */
  reflect(sessionId: string, answerText: string | null, skip = false): Promise<DrawingSession> {
    const body: Record<string, string | boolean> = { skip };
    if (answerText) body.answer_text = answerText;
    return this.json(`/api/v1/drawing/sessions/${encodeURIComponent(sessionId)}/reflect`, {
      method: "POST",
      body: JSON.stringify(body),
    });
  }

  endDrawing(sessionId: string): Promise<DrawingSession> {
    return this.json(`/api/v1/drawing/sessions/${encodeURIComponent(sessionId)}/end`, { method: "POST" });
  }

  // ── 음성(받아쓰기·AI 낭독) ─────────────────────────────────
  /** 음성 기능을 쓸 수 있는지(화면별). */
  voiceInfo(): Promise<VoiceInfo> {
    return this.json("/api/v1/voice/info");
  }

  /** 받아쓰기 연결. 토큰은 주소가 아니라 첫 메시지로 보냅니다(주소는 접속 기록에 남음). */
  openDictation(feature: VoiceFeature): { socket: WebSocket; hello: string } {
    const url = new URL(`${this.baseUrl}/api/v1/voice/transcribe`, window.location.href);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    return { socket: new WebSocket(url), hello: JSON.stringify({ type: "start", token: this.token ?? "", feature }) };
  }

  /** AI 낭독 소리(줄 단위 JSON). 서버가 만든 이용권만 받으므로 화면에서 글을 바꿔 읽힐 수 없습니다. */
  speak(ticket: string, signal: AbortSignal): Promise<Response> {
    return this.raw("/api/v1/voice/speech", {
      method: "POST",
      body: JSON.stringify({ ticket }),
      headers: { "Content-Type": "application/json" },
      signal,
    });
  }
}
