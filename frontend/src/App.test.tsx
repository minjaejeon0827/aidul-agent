import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { App, loginErrorMessage } from "./App";
import { ApiClient, ApiError } from "./api";
import { DrawingPage, markCurrent, referenceWordsOf, validateDrawing } from "./pages/DrawingPage";
import type { DrawingSession } from "./api";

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

  it("keeps the card when '다른 문장 보기' finds nothing and shows the reason tone (E2E 2차 F-08)", async () => {
    const ok = {
      request_id: "r", recommendation_id: "rec_0123456789abcdef", status: "ok",
      quote: { quote_id: "Q035", text: "마음으로 보아야 잘 보여.", author: "앙투안 드 생텍쥐페리", work_title: "어린 왕자",
               source_type: "동화", source: "어린 왕자 21장", source_url: null, translator: null, translation_type: "self",
               original_text: null },
      reason: "외모로 놀림을 받으면 속상할 수 있어요.", matched_topics: ["SELF"], matched_messages: ["SELF_ACCEPT"],
      safety_notice: null, block_code: null, engine: { llm: "gpt-6-luna" }, reused: false, latency_ms: 9, reason_tone: "calm",
    };
    const none = { ...ok, recommendation_id: "rec_fedcba9876543210", status: "no_result", quote: null, reason: "못 찾음",
                   reason_tone: null };
    const recommend = vi.fn().mockResolvedValueOnce(ok).mockResolvedValueOnce(none);
    render(<App api={signedInApi({ recommend })} />);
    fireEvent.change(screen.getByLabelText("어떤 이야기를 나눴나요?"), { target: { value: "친구가 나보고 못생겼다고 놀렸어." } });
    fireEvent.click(screen.getByRole("button", { name: "문장 추천받기" }));
    await waitFor(() => expect(screen.getByText("마음으로 보아야 잘 보여.")).toBeTruthy());
    expect(screen.getByText(/고른 이유 말투 차분/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "다른 문장 보기" }));
    await waitFor(() => expect(screen.getByText(/새 문장을 더 찾지 못했어요/)).toBeTruthy());
    expect(screen.getByText("마음으로 보아야 잘 보여.")).toBeTruthy(); // 보던 카드는 그대로
    expect(screen.getByRole("button", { name: "다른 문장 보기" })).toBeTruthy();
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

describe("E2E 3차 화면 결함", () => {
  const box = () => screen.getByLabelText("어떤 이야기를 나눴나요?");

  it("turns off the topics an example switched on as soon as a new story is typed", () => {
    render(<App api={signedInApi()} />);
    fireEvent.click(screen.getByText("진로와 가족"));
    const chip = () => screen.getAllByRole("checkbox").filter((c) => (c as HTMLInputElement).checked).length;
    expect(chip()).toBeGreaterThan(0);
    fireEvent.change(box(), { target: { value: "친구랑 싸워서 속상해." } });
    expect(chip()).toBe(0);
    // 직접 고른 주제는 글을 고쳐도 남음
    fireEvent.click(screen.getAllByRole("checkbox")[0]!);
    fireEvent.change(box(), { target: { value: "친구랑 싸워서 속상해. 화해하고 싶어." } });
    expect(chip()).toBe(1);
  });

  it("says how long a story can be before sending it (N-09)", async () => {
    const recommend = vi.fn();
    render(<App api={signedInApi({ recommend })} />);
    fireEvent.change(box(), { target: { value: "가".repeat(1003) } });
    fireEvent.click(screen.getByRole("button", { name: "문장 추천받기" }));
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("1,000자까지 쓸 수 있어요. 지금 1,003자"));
    expect(recommend).not.toHaveBeenCalled();
  });

  it("adds the 1388 number when a worry has no matching sentence (N-01)", async () => {
    const recommend = vi.fn().mockResolvedValue({
      request_id: "r", recommendation_id: null, status: "no_result", quote: null,
      reason: "지금 이야기에 꼭 맞는 문장을 찾지 못했어요. 많이 힘든 날이면 청소년상담전화 1388에 바로 이야기해도 돼요.",
      matched_topics: [], matched_messages: [], block_code: null, safety_notice: null, engine: { llm: "x" }, reused: false,
      latency_ms: 3,
    });
    render(<App api={signedInApi({ recommend })} />);
    fireEvent.change(box(), { target: { value: "요즘 다 힘들어." } });
    fireEvent.click(screen.getByRole("button", { name: "문장 추천받기" }));
    await waitFor(() => expect(screen.getByRole("link", { name: "1388" }).getAttribute("href")).toBe("tel:1388"));
  });

  it.each([
    [400, false],
    [429, true],
  ])("clears a picture the server refuses but keeps it when the server is busy (N-10, %i)", async (status, kept) => {
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const startDrawing = vi.fn().mockRejectedValue(new ApiError(status, "그림을 읽지 못했어요."));
    const { container } = render(<DrawingPage api={signedInApi({ startDrawing })} onUnauthorized={() => undefined} />);
    fireEvent.change(container.querySelector("#drawing-file")!, {
      target: { files: [new File(["x"], "broken.png", { type: "image/png" })] },
    });
    const go = screen.getByRole("button", { name: "맞혀 봐!" }) as HTMLButtonElement;
    fireEvent.click(go);
    await waitFor(() => expect(screen.getByRole("alert")).toBeTruthy());
    await waitFor(() => expect(screen.queryByAltText("아이가 고른 그림 미리보기") !== null).toBe(kept));
    expect(go.disabled).toBe(!kept);
  });
});

describe("validateDrawing", () => {
  it("accepts PNG/JPG up to 12MB (phone photos) and rejects the rest", () => {
    expect(validateDrawing({ type: "image/png", size: 1000 })).toBeNull();
    expect(validateDrawing({ type: "image/jpeg", size: 8 * 1024 * 1024 })).toBeNull();
    expect(validateDrawing({ type: "image/gif", size: 1000 })).toContain("PNG");
    expect(validateDrawing({ type: "image/jpeg", size: 13 * 1024 * 1024 })).toContain("12MB");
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
      id: "mcp", name: "MCP 서버", status: "ok", summary: "stdio 실행 점검 통과: 도구 12개, MCP → FastAPI 왕복 성공.",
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

function drawingSession(patch: Partial<DrawingSession>): DrawingSession {
  return {
    session_id: "drw_0123456789abcdef", status: "guessing", outcome: null, round: 1, max_rounds: 3,
    message: "와, 뭘 그린 걸까? 내가 한번 맞춰볼게. 파란 동그라미가 보여! 바다일까?", question: null,
    guesses: [{ round: 1, guess: "와, 뭘 그린 걸까? 내가 한번 맞춰볼게. 파란 동그라미가 보여! 바다일까?", clues: ["파란 동그라미"], hint_used: false }],
    turns: [{ speaker: "ai", kind: "guess", text: "와, 뭘 그린 걸까? 내가 한번 맞춰볼게. 파란 동그라미가 보여! 바다일까?" }],
    answer: null, elements: [], allowed_actions: ["correct", "wrong", "hint", "reveal", "end"], can_hint: true,
    engine: { llm: "offline-rules" }, image_stored: false, image_deleted: false, latency_ms: 5, ...patch,
  };
}

describe("drawing dialogue", () => {
  it("marks only the AI lines after the child's last word as current", () => {
    const marked = markCurrent([
      { speaker: "ai", kind: "guess", text: "a" },
      { speaker: "child", kind: "wrong", text: "아니야" },
      { speaker: "ai", kind: "ask_hint", text: "b" },
    ]);
    expect(marked.map((m) => m.current)).toEqual([false, false, true]);
  });

  it("uses the answer and its clues for references only after the game is closed", () => {
    expect(referenceWordsOf(drawingSession({ status: "reflecting", outcome: "revealed", answer: "고래" }))).toEqual([]);
    expect(referenceWordsOf(drawingSession({ status: "closed", outcome: "ended" }))).toEqual([]);
    expect(referenceWordsOf(drawingSession({ status: "closed", outcome: "revealed", answer: "고래", elements: ["큰 꼬리", "고래"] })))
      .toEqual(["고래", "큰 꼬리", "파란 동그라미"]);
  });

  it("walks wrong → hint request → hint → reveal → question → closing with the server's allowed actions", async () => {
    const api = signedInApi({
      startDrawing: vi.fn().mockResolvedValue(drawingSession({})),
      sendFeedback: vi.fn()
        .mockResolvedValueOnce(drawingSession({
          status: "awaiting_hint", allowed_actions: ["hint", "retry", "reveal", "correct", "wrong", "end"],
          message: "아니라구? 음~ 그럼 힌트를 좀 줄래?",
          turns: [{ speaker: "ai", kind: "guess", text: "바다일까?" }, { speaker: "child", kind: "wrong", text: "아니야" },
                  { speaker: "ai", kind: "ask_hint", text: "아니라구? 음~ 그럼 힌트를 좀 줄래?" }],
        }))
        .mockResolvedValueOnce(drawingSession({ round: 2, turns: [{ speaker: "ai", kind: "guess", text: "아~ 바다 동물이구나! 고래일까?" }] })),
      reveal: vi.fn().mockResolvedValue(drawingSession({
        status: "reflecting", outcome: "revealed", allowed_actions: ["reflect", "skip", "end"], answer: "고래가 자고 있는 그림",
        question: "그런데 이 그림을 그릴 때 기분이 어땠어?", image_deleted: true,
        turns: [{ speaker: "child", kind: "reveal", text: "고래가 자고 있어요" },
                { speaker: "ai", kind: "connect", text: "아~ 고래가 자고 있는 그림을 그린 거였구나!" },
                { speaker: "ai", kind: "question", text: "그런데 이 그림을 그릴 때 기분이 어땠어?" }],
      })),
      reflect: vi.fn().mockResolvedValue(drawingSession({
        status: "closed", outcome: "revealed", allowed_actions: [], answer: "고래가 자고 있는 그림",
        turns: [{ speaker: "child", kind: "reflect", text: "신났어" },
                { speaker: "ai", kind: "reflect", text: "그릴 때 신났구나! 다음에 또 그려줘. 내가 맞춰볼게!" }],
      })),
      drawingReferences: vi.fn().mockResolvedValue({ items: [], engine: {} }),
    });
    const { container } = render(<DrawingPage api={api} onUnauthorized={() => undefined} />);
    fireEvent.click(screen.getByLabelText(/보호자 동의/));
    fireEvent.change(container.querySelector("#drawing-file")!, { target: { files: [new File(["x"], "a.png", { type: "image/png" })] } });
    fireEvent.click(screen.getByRole("button", { name: "맞혀 봐!" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "맞았어" })).toBeTruthy());
    expect((api.startDrawing as ReturnType<typeof vi.fn>).mock.calls[0]![2]).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: "아니야" }));
    await waitFor(() => expect(screen.getByText("아니라구? 음~ 그럼 힌트를 좀 줄래?")).toBeTruthy());
    expect(screen.getByRole("button", { name: "힌트 없이 다시 맞혀 봐" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "맞았어" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "어디야?" }));
    fireEvent.change(screen.getByLabelText(/어디야\? 하나만/), { target: { value: "바다에 사는 큰 동물이야" } });
    fireEvent.click(screen.getByRole("button", { name: "힌트 보내기" }));
    await waitFor(() => expect(screen.getByText("아~ 바다 동물이구나! 고래일까?")).toBeTruthy());
    expect((api.sendFeedback as ReturnType<typeof vi.fn>).mock.calls[1]).toEqual(["drw_0123456789abcdef", "hint", "바다에 사는 큰 동물이야"]);

    fireEvent.change(screen.getByLabelText("바로 정답을 알려 줘도 돼요"), { target: { value: "고래가 자고 있어요" } });
    fireEvent.click(screen.getByRole("button", { name: "정답 알려 주기" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "다음에 말할래" })).toBeTruthy());
    expect(screen.getByText(/서버에서 바로 지웠어요/)).toBeTruthy();
    expect(screen.getAllByText("그런데 이 그림을 그릴 때 기분이 어땠어?")).toHaveLength(1);
    fireEvent.change(screen.getByLabelText(/내 대답/), { target: { value: "신났어" } });
    fireEvent.click(screen.getByRole("button", { name: "대답하기" }));
    await waitFor(() => expect(screen.getByText(/다음에 또 그려줘/)).toBeTruthy());
    expect(screen.getByRole("button", { name: "새 그림으로 다시 하기" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "그만하기" })).toBeNull();
    await waitFor(() => expect(api.drawingReferences).toHaveBeenCalledWith(["고래가 자고 있는 그림", "파란 동그라미"]));
  });
});

describe("login error message", () => {
  it("explains wrong password, lock, demo expiry and rate limit", () => {
    expect(loginErrorMessage(new ApiError(401, "아이디 또는 비밀번호가 올바르지 않습니다."))).toBe("아이디 또는 비밀번호가 맞지 않아요.");
    expect(loginErrorMessage(new ApiError(423, "로그인 시도가 너무 많아 잠시 잠겼어요."))).toContain("잠시 잠겼어요");
    expect(loginErrorMessage(new ApiError(403, "데모 계정 사용 기간이 끝났어요."))).toContain("기간이 끝났어요");
    expect(loginErrorMessage(new ApiError(429, "rate"))).toContain("1분 뒤");
  });
});
