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

export type GameStatus = "guessing" | "awaiting_reveal" | "correct" | "revealed" | "ended";
export type GuessTurn = { round: number; guess: string; clues: string[]; hint_used: boolean };
export type DrawingSession = {
  session_id: string;
  status: GameStatus;
  round: number;
  max_rounds: number;
  message: string;
  guesses: GuessTurn[];
  can_hint: boolean;
  engine: Record<string, string>;
  image_stored: boolean;
  latency_ms: number;
};

export type Feedback = "correct" | "wrong" | "hint";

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
  board: { collected: number; queued: number; failed: number; works: Record<string, number> };
  sources?: CrawlerSources | null;
  labels: { apis: Record<string, string>; reasons: Record<string, string>; [key: string]: Record<string, string> };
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
};
export type CrawlerPostQuery = {
  page?: number;
  size?: number;
  q?: string;
  language?: string;
  origin?: string;
  source_type?: string;
  usage?: string;
};

/** 화면에 보여 줄 오류 문장(내부 정보 없이). */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.statusCode === 401) return "로그인이 끝났어요. 다시 로그인해 주세요.";
    if (error.statusCode === 403) return "이 기능을 쓸 권한이 없어요.";
    if (error.statusCode === 413) return "파일이 너무 커요. 5MB 이하 그림을 올려 주세요.";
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

  startDrawing(file: Blob, filename: string): Promise<DrawingSession> {
    const form = new FormData();
    form.append("image", file, filename);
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

  endDrawing(sessionId: string): Promise<DrawingSession> {
    return this.json(`/api/v1/drawing/sessions/${encodeURIComponent(sessionId)}/end`, { method: "POST" });
  }
}
