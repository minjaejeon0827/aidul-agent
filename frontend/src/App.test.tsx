import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App } from "./App";
import { ApiClient, ApiError } from "./api";
import { validateDrawing } from "./pages/DrawingPage";

function signedInApi(overrides: Partial<ApiClient> = {}): ApiClient {
  const api = new ApiClient("", vi.fn() as unknown as typeof fetch);
  api.setToken("t");
  return Object.assign(api, overrides);
}

describe("App", () => {
  it("shows the login form first", () => {
    render(<App api={new ApiClient("", vi.fn() as unknown as typeof fetch)} />);
    expect(screen.getByRole("button", { name: "로그인" })).toBeTruthy();
  });

  it("renders the recommended quote with source, translation label and reason", async () => {
    const recommend = vi.fn().mockResolvedValue({
      request_id: "r", recommendation_id: "rec_0123456789abcdef", status: "ok",
      quote: { quote_id: "Q060", text: "천 리 길도 한 걸음부터", author: "속담", work_title: "한국 속담", source_type: "속담",
               source: "국립국어원 표준국어대사전", source_url: null, translator: null, translation_type: "none", original_text: null },
      reason: "작게 시작해도 괜찮다는 마음을 전해요.", matched_topics: ["STUDY"], matched_messages: ["SMALL_START"],
      safety_notice: null, block_code: null, engine: { llm: "offline-rules" }, reused: false, latency_ms: 7,
    });
    render(<App api={signedInApi({ recommend })} />);
    fireEvent.change(screen.getByLabelText("어떤 이야기를 나눴나요?"), { target: { value: "수행평가를 미루고 있다고 함." } });
    fireEvent.click(screen.getByRole("button", { name: "문장 추천받기" }));
    await waitFor(() => expect(screen.getByText("천 리 길도 한 걸음부터")).toBeTruthy());
    expect(screen.getByText("작게 시작해도 괜찮다는 마음을 전해요.")).toBeTruthy();
    expect(screen.getByText("작은 시작")).toBeTruthy();

    // 다른 문장 보기: 방금 본 ID 를 recent_quote_ids 로 보냄
    fireEvent.click(screen.getByRole("button", { name: "다른 문장 보기" }));
    await waitFor(() => expect(recommend).toHaveBeenCalledTimes(2));
    expect(recommend.mock.calls[1]![0].recent_quote_ids).toEqual(["Q060"]);
  });

  it("shows help resources instead of a quote when a crisis signal is returned", async () => {
    const recommend = vi.fn().mockResolvedValue({
      request_id: "r", recommendation_id: null, status: "no_result", quote: null, reason: null, matched_topics: [],
      matched_messages: [], block_code: "CRISIS:SELF_HARM", engine: { llm: "offline-rules" }, reused: false, latency_ms: 3,
      safety_notice: { message: "지금 많이 힘들구나.", resources: [{ name: "자살예방상담전화", contact: "109 (24시간)", note: "" }] },
    });
    render(<App api={signedInApi({ recommend })} />);
    fireEvent.change(screen.getByLabelText("어떤 이야기를 나눴나요?"), { target: { value: "죽고 싶다고 함." } });
    fireEvent.click(screen.getByRole("button", { name: "문장 추천받기" }));
    await waitFor(() => expect(screen.getByText("109 (24시간)")).toBeTruthy());
    expect(screen.queryByRole("button", { name: "다른 문장 보기" })).toBeNull();
  });
});

describe("validateDrawing", () => {
  it("accepts PNG/JPG up to 5MB and rejects the rest", () => {
    expect(validateDrawing({ type: "image/png", size: 1000 })).toBeNull();
    expect(validateDrawing({ type: "image/gif", size: 1000 })).toContain("PNG");
    expect(validateDrawing({ type: "image/jpeg", size: 6 * 1024 * 1024 })).toContain("5MB");
    expect(validateDrawing({ type: "image/png", size: 0 })).toContain("빈 파일");
  });
});

const REPORT = {
  overall: "warn",
  checked_at: "2026-12-03T07:58:54Z",
  duration_ms: 3210,
  openapi_probed: true,
  counts: { ok: 4, warn: 2, error: 0, off: 2 },
  components: [
    { id: "fastapi", name: "FastAPI 웹서버", status: "ok", summary: "응답하고 있어요.", hint: null, latency_ms: null, facts: {} },
    { id: "database", name: "MySQL 데이터베이스", status: "ok", summary: "MySQL 'aidul' 데이터베이스가 응답해요.", hint: null, latency_ms: 3.2, facts: {} },
    { id: "redis", name: "Redis 세션 저장소", status: "ok", summary: "Redis가 응답해요.", hint: null, latency_ms: 1.1, facts: {} },
    {
      id: "celery", name: "Celery 작업 워커", status: "warn",
      summary: "워커 1개는 켜져 있지만, FastAPI가 워커보다 먼저 켜져서 FastAPI 안에서 처리하고 있어요.",
      hint: "backend 폴더에서 워커를 켠 뒤 FastAPI를 다시 시작하세요: celery -A app.tasks.celery_app.celery_app worker --loglevel=INFO --pool=solo",
      latency_ms: null, facts: { workers: 1 },
      checks: [
        { label: "브로커 Redis 127.0.0.1:6379/1", status: "ok", summary: "응답 2ms." },
        { label: "워커", status: "ok", summary: "1개 응답 (celery@PC)" },
      ],
    },
    {
      id: "mcp", name: "MCP 서버", status: "ok", summary: "stdio 실행 점검 통과: 도구 11개, MCP → FastAPI 왕복 성공.",
      hint: null, latency_ms: null, facts: {},
      checks: [
        { label: "서비스 키 AIDUL_MCP_API_KEY", status: "ok", summary: "FastAPI 의 API_KEYS 에 있는 키예요." },
        { label: "HTTP 모드 http://127.0.0.1:8765/mcp", status: "off", summary: "켜져 있지 않아요." },
      ],
    },
    {
      id: "crawler", name: "웹크롤러(Selenium·BS4)", status: "ok", summary: "마지막 수집 12-04 17:08: 후보 22건, Selenium 1쪽·정적 2쪽.",
      hint: null, latency_ms: null, facts: {},
      checks: [{ label: "Selenium", status: "ok", summary: "헤드리스 크롬으로 1쪽 수집" }],
    },
  ],
  openapi: [
    {
      env: "DATA_GO_KR_SERVICE_KEY", name: "공공데이터포털 인증키", configured: true, status: "warn",
      summary: "4개는 응답하고 1개는 실패했어요.", hint: "키는 맞아요. 실패한 API는 활용신청이 승인됐는지 확인하세요.",
      sources: [
        { source: "youth_center", title: "청소년상담복지센터", status: "ok", summary: "응답 1건을 받았어요.", code: null, items: 1, latency_ms: 412 },
        { source: "youth_mental", title: "청소년 상담 정신건강 문제 현황", status: "error", summary: "SERVICE_KEY_IS_NOT_REGISTERED_ERROR(30)", code: "UPSTREAM_AUTH", items: null, latency_ms: 230 },
      ],
    },
    { env: "KOSIS_API_KEY", name: "KOSIS 국가통계포털 인증키", configured: false, status: "off", summary: "키가 비어 있어요.", hint: "backend/.env 에 KOSIS_API_KEY 값을 넣고 FastAPI를 다시 시작하세요.", sources: [] },
    { env: "CAREERNET_API_KEY", name: "커리어넷 인증키", configured: true, status: "ok", summary: "1개 모두 응답해요.", hint: null, sources: [] },
    { env: "EASYLAW_API_KEY", name: "생활법령 공동활용 인증키", configured: false, status: "off", summary: "키가 비어 있어요.", hint: "backend/.env 에 EASYLAW_API_KEY 값을 넣고 FastAPI를 다시 시작하세요.", sources: [] },
    {
      env: "NL_CERT_KEY", name: "국립중앙도서관 인증키", configured: true, status: "ok", summary: "1개 모두 응답해요.", hint: null,
      sources: [{ source: "nl_isbn", title: "국립중앙도서관 ISBN 서지정보", status: "ok", summary: "응답 1건을 받았어요.", code: null, items: 1, latency_ms: 380 }],
    },
    {
      env: "ASSEMBLY_API_KEY", name: "열린국회정보 인증키", configured: true, status: "ok", summary: "3개 모두 응답해요.", hint: null,
      sources: [
        { source: "assembly_guest", title: "국회 외빈연설 회의록", status: "ok", summary: "응답 1건을 받았어요.", code: null, items: 1, latency_ms: 290 },
        { source: "assembly_inaugural", title: "국회 대통령취임연설 회의록", status: "ok", summary: "응답 1건을 받았어요.", code: null, items: 1, latency_ms: 301 },
        { source: "assembly_policy", title: "국회 대통령시정연설 회의록", status: "ok", summary: "응답 1건을 받았어요.", code: null, items: 1, latency_ms: 310 },
      ],
    },
  ],
};

describe("연동 상태 탭", () => {
  it("is hidden when the server says this account cannot check integrations", async () => {
    const me = vi.fn().mockResolvedValue({ subject: "demo", kind: "user", scopes: ["web"], can_check_integrations: false });
    render(<App api={signedInApi({ me })} />);
    await waitFor(() => expect(me).toHaveBeenCalled());
    expect(screen.queryByRole("tab", { name: /연동 상태/ })).toBeNull();
  });

  it("runs every check with one button and shows marks, the stamp and how to fix", async () => {
    const me = vi.fn().mockResolvedValue({ subject: "demo", kind: "user", scopes: ["web"], can_check_integrations: true });
    const integrationStatus = vi.fn().mockResolvedValue(REPORT);
    render(<App api={signedInApi({ me, integrationStatus })} />);
    fireEvent.click(await screen.findByRole("tab", { name: /연동 상태/ }));
    expect(screen.getAllByText("아직 점검하지 않았어요.")).toHaveLength(12); // 구성 요소 6 + 인증키 6(국립중앙도서관·열린국회정보 추가)

    fireEvent.click(screen.getByRole("button", { name: "연동 점검하기" }));
    await waitFor(() => expect(screen.getByText("확인 필요", { selector: ".stamp__word" })).toBeTruthy());
    expect(integrationStatus).toHaveBeenCalledWith(true);
    expect(screen.getByText("2곳")).toBeTruthy();
    expect(screen.getByText("celery -A app.tasks.celery_app.celery_app worker --loglevel=INFO --pool=solo")).toBeTruthy();
    expect(screen.getByText("SERVICE_KEY_IS_NOT_REGISTERED_ERROR(30)")).toBeTruthy();
    expect(screen.getByText("서비스 키 AIDUL_MCP_API_KEY")).toBeTruthy();
    expect(screen.getByRole("list", { name: "웹크롤러(Selenium·BS4) 세부 점검" })).toBeTruthy();
    expect(screen.getByText("헤드리스 크롬으로 1쪽 수집")).toBeTruthy();
    expect(screen.getByText("국립중앙도서관 인증키")).toBeTruthy(); // Open API 14
    expect(screen.getByText("국회 외빈연설 회의록")).toBeTruthy(); // Open API 15·17·18
    expect(screen.getByRole("button", { name: "다시 점검하기" })).toBeTruthy();
    expect(screen.queryByText("아직 점검하지 않았어요.")).toBeNull();
  });

  it("explains a 403 without crashing", async () => {
    const me = vi.fn().mockResolvedValue({ subject: "demo", kind: "user", scopes: ["web"], can_check_integrations: true });
    const integrationStatus = vi.fn().mockRejectedValue(new ApiError(403, "연동 상태는 운영 계정만 볼 수 있어요."));
    render(<App api={signedInApi({ me, integrationStatus })} />);
    fireEvent.click(await screen.findByRole("tab", { name: /연동 상태/ }));
    fireEvent.click(screen.getByRole("button", { name: "연동 점검하기" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("권한"));
  });
});
