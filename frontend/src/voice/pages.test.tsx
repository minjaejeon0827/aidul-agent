// 요청서의 CASE 를 화면에서 그대로 따라 합니다(가짜 마이크·가짜 받아쓰기 서버·가짜 낭독기).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type ApiClient, type DrawingAction, type DrawingSession, type RecommendResponse } from "../api";
import { DrawingPage } from "../pages/DrawingPage";
import { QuotePage } from "../pages/QuotePage";

const fake = vi.hoisted(() => ({
  micError: null as Error | null,
  spoken: [] as { ticket: string; text: string }[],
  endSpeech: [] as ((result: "done" | "stopped" | "failed") => void)[],
  stopped: 0,
  onChunk: (() => undefined) as (pcm: Int16Array) => void,
  muted: false,
}));

vi.mock("./engine", () => ({
  createEngine: () => ({
    mic: {
      start: async (handler: (pcm: Int16Array) => void) => {
        if (fake.micError) throw fake.micError;
        fake.onChunk = handler;
      },
      mute: (muted: boolean) => void (fake.muted = muted),
      stop: () => void (fake.stopped += 1),
    },
    player: {
      play: (ticket: string, text: string) =>
        new Promise((resolve) => {
          fake.spoken.push({ ticket, text });
          fake.endSpeech.push(resolve);
        }),
      stop: () => fake.endSpeech.splice(0).forEach((end) => end("stopped")),
    },
    close: () => undefined,
  }),
}));

/** 가짜 받아쓰기 서버: say() 로 넣은 말을 글로 돌려줍니다. */
class Ear {
  static now: Ear;
  onopen: (() => void) | null = null;
  onmessage: ((e: MessageEvent) => void) | null = null;
  onclose: (() => void) | null = null;
  turn = 0;
  late: string | null = null;
  constructor() {
    Ear.now = this;
    queueMicrotask(() => {
      this.onopen?.();
      this.emit({ type: "ready", max_seconds: 50 });
    });
  }
  emit(body: object) {
    this.onmessage?.({ data: JSON.stringify(body) } as MessageEvent);
  }
  send(data: unknown) {
    if (typeof data !== "string" || !data.includes('"stop"')) return;
    if (this.late) this.emit({ type: "final", turn: this.turn, text: this.late });
    this.emit({ type: "closed", reason: "done" });
  }
  close() {
    this.onclose?.();
  }
}
const say = (partial: string, final: string | null = null) =>
  act(async () => {
    const ear = Ear.now;
    ear.turn += 1;
    ear.emit({ type: "delta", turn: ear.turn, text: partial });
    if (final) ear.emit({ type: "final", turn: ear.turn, text: final });
  });
/** 마이크에 0.3초 동안 말소리가 들어옴(글은 아직 오지 않음). */
const speakSound = () =>
  act(async () => {
    for (let i = 0; i < 3; i += 1) fake.onChunk(new Int16Array(2400).fill(9000));
  });
const finishSpeech = (result: "done" | "failed" = "done") => act(async () => fake.endSpeech.splice(0).forEach((end) => end(result)));
const click = (name: string | RegExp) => act(async () => void fireEvent.click(screen.getByRole("button", { name })));

function client(extra: Partial<Record<keyof ApiClient, unknown>> = {}): ApiClient {
  return {
    voiceInfo: async () => ({ features: { quote: true, drawing: true }, message: null }),
    openDictation: () => ({ socket: new Ear(), hello: "{}" }),
    recommendationReferences: async () => ({ cards: [], enabled: false }),
    drawingReferences: async () => ({ cards: [], enabled: false }),
    ...extra,
  } as unknown as ApiClient;
}

beforeEach(() => {
  Object.assign(fake, { micError: null, spoken: [], endSpeech: [], stopped: 0, muted: false });
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]")));
});

const RESULT: RecommendResponse = {
  request_id: "r", recommendation_id: "rec", status: "ok",
  quote: { quote_id: "Q001", text: "아름드리나무도 싹에서 자란다.", author: "노자", work_title: "도덕경", source_type: "public_domain", source: "위키문헌",
           source_url: null, translator: null, translation_type: "original", original_text: null },
  reason: "기말고사 그렇게 달렸는데 속상했겠다. 기세 풀충전하자! 🔥", matched_topics: [], matched_messages: [], safety_notice: null,
  block_code: null, engine: { llm: "x" }, reused: false, latency_ms: 1, reason_tone: "playful", speech_ticket: "ticket-reason",
};

describe("오늘의 문장", () => {
  const box = () => screen.getByLabelText<HTMLTextAreaElement>(/어떤 이야기를/);

  it("CASE 1 받아쓰기: 말 → 글 → 문장 추천받기. 말하던 마지막 글까지 보내고, 소리로 읽지 않는다", async () => {
    const recommend = vi.fn(async () => RESULT);
    render(<QuotePage api={client({ recommend })} onUnauthorized={() => undefined} />);
    await click("받아쓰기");
    expect(screen.getByRole("button", { name: "받아쓰기 끄기" }).getAttribute("aria-pressed")).toBe("true");
    await say("기말고사를 열심히");
    expect(box().value).toBe("기말고사를 열심히");
    Ear.now.late = "기말고사를 열심히 준비했는데 실망했어."; // 누르는 순간 아직 확정되지 않은 말
    await click("문장 추천받기");
    await waitFor(() => expect(recommend).toHaveBeenCalled());
    expect(recommend.mock.calls[0]).toEqual([expect.objectContaining({ summary: "기말고사를 열심히 준비했는데 실망했어." })]);
    await screen.findByText(/기세 풀충전하자/);
    expect(fake.spoken).toEqual([]);
    await click("이어서 말하기");
    await say("친구랑도 싸웠어");
    expect(box().value).toBe("기말고사를 열심히 준비했는데 실망했어. 친구랑도 싸웠어");
  });

  it("CASE 2 음성 모드: 결과가 나오면 고른 이유만 읽고(인용문 제외), 읽는 동안 듣지 않는다", async () => {
    render(<QuotePage api={client({ recommend: async () => RESULT })} onUnauthorized={() => undefined} />);
    await click("음성 모드 시작");
    await say("시험을 망쳤어", "시험을 망쳤어.");
    await click("문장 추천받기");
    await screen.findByText(/아름드리나무도/);
    await waitFor(() => expect(fake.spoken).toHaveLength(1));
    expect(fake.spoken[0]).toEqual({ ticket: "ticket-reason", text: RESULT.reason });
    expect(fake.spoken[0]!.text).not.toContain("아름드리나무");
    expect(fake.muted).toBe(true);
    expect(screen.getByText("AI 목소리로 읽고 있어요.")).toBeTruthy();
    await finishSpeech();
    expect(screen.getByRole("button", { name: "이어서 말하기" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "음성 모드 끄기" })).toBeTruthy(); // 토글은 사용자가 끌 때까지 켜져 있음
  });

  it("토글: 다시 누르면 꺼지고, 다른 버튼을 누르면 하나만 켜진다. 탭을 옮기면 꺼진다", async () => {
    const api = client();
    const { rerender } = render(<QuotePage api={api} active onUnauthorized={() => undefined} />);
    await click("받아쓰기");
    await click("음성 모드 시작");
    expect(screen.getByRole("button", { name: "받아쓰기" }).getAttribute("aria-pressed")).toBe("false");
    await click("음성 모드 끄기");
    expect(screen.queryByText(/듣고 있어요/)).toBeNull();
    await click("받아쓰기");
    const before = fake.stopped;
    await act(async () => rerender(<QuotePage api={api} active={false} onUnauthorized={() => undefined} />));
    expect(fake.stopped).toBe(before + 1);
    expect(screen.getByRole("button", { name: "받아쓰기" }).getAttribute("aria-pressed")).toBe("false");
  });

  it("마이크가 막히면 이유를 화면에 보여 준다(음성 모드는 AI 목소리만으로 계속)", async () => {
    fake.micError = new DOMException("denied", "NotAllowedError");
    render(<QuotePage api={client({ recommend: async () => RESULT })} onUnauthorized={() => undefined} />);
    await click("받아쓰기");
    expect(screen.getByRole("alert").textContent).toContain("마이크가 막혀 있어요");
    expect(screen.getByRole("button", { name: "받아쓰기" }).getAttribute("aria-pressed")).toBe("false");
    await click("음성 모드 시작");
    expect(screen.getByText(/AI 목소리만 들려 드려요/)).toBeTruthy();
    fireEvent.change(box(), { target: { value: "글로 적은 고민" } });
    await click("문장 추천받기");
    await waitFor(() => expect(fake.spoken).toHaveLength(1));
  });

  it("서버가 받아쓰기를 거절하면 그 이유를 보여 주고 끈다. 낭독 실패는 글로 안내한다", async () => {
    render(<QuotePage api={client({ recommend: async () => RESULT })} onUnauthorized={() => undefined} />);
    await click("받아쓰기");
    await act(async () => Ear.now.emit({ type: "error", code: "VOICE_BUSY", message: "지금 음성 기능을 쓰는 사람이 많아요." }));
    expect(screen.getByRole("alert").textContent).toContain("쓰는 사람이 많아요");
    await click("음성 모드 시작");
    await say("시험을 망쳤어");
    await click("문장 추천받기");
    await waitFor(() => expect(fake.spoken).toHaveLength(1));
    await finishSpeech("failed");
    expect(screen.getByText(/소리로 읽지 못했어요/)).toBeTruthy();
  });
});

function game(patch: Partial<DrawingSession>): DrawingSession {
  return {
    session_id: "s1", status: "guessing", outcome: null, round: 1, max_rounds: 3, message: "", question: null, guesses: [],
    turns: [{ speaker: "ai", kind: "guess", text: "혹시 고래일까?" }], answer: null, elements: [],
    allowed_actions: ["correct", "wrong", "hint", "reveal", "end"] as DrawingAction[], can_hint: true, engine: {}, image_stored: false,
    image_deleted: false, latency_ms: 1, speech_ticket: "t1", ...patch,
  };
}

async function openGame(api: ApiClient) {
  const view = render(<DrawingPage api={api} onUnauthorized={() => undefined} />);
  const file = new File([new Uint8Array(10)], "a.png", { type: "image/png" });
  await act(async () => void fireEvent.change(view.container.querySelector("input[type=file]")!, { target: { files: [file] } }));
  return view;
}

describe("무슨 그림일까?", () => {
  const hintBox = () => screen.getByLabelText<HTMLInputElement>(/하나만 말해 줘도 돼요/);
  const answerBox = () => screen.getByLabelText<HTMLInputElement>(/바로 정답을 알려 줘도 돼요/);
  const second = game({
    round: 2, speech_ticket: "t2",
    turns: [
      { speaker: "ai", kind: "guess", text: "혹시 고래일까?" },
      { speaker: "child", kind: "hint", text: "꼬리가 길어" },
      { speaker: "ai", kind: "ack", text: "꼬리가 길구나!" },
      { speaker: "ai", kind: "guess", text: "그럼 공룡일까?" },
    ],
  });

  const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name });
  const pickPicture = async (view: { container: HTMLElement }) => {
    const file = new File([new Uint8Array(10)], "b.png", { type: "image/png" });
    await act(async () => void fireEvent.change(view.container.querySelector("input[type=file]")!, { target: { files: [file] } }));
  };

  it("‘맞혀 봐!’를 누르기 전에는 두 토글이 비활성화되고 이유가 보인다. 누르면 풀린다", async () => {
    const voiceInfo = vi.fn(async () => ({ features: { quote: true, drawing: true }, message: null }));
    const empty = render(<DrawingPage api={client()} onUnauthorized={() => undefined} />);
    expect([button("받아쓰기").disabled, button("음성 모드 시작").disabled]).toEqual([true, true]); // 그림도 고르기 전
    empty.unmount();
    await openGame(client({ voiceInfo, startDrawing: async () => game({}) }));
    for (const name of ["받아쓰기", "음성 모드 시작"]) {
      expect(button(name).disabled).toBe(true);
      expect(document.getElementById(button(name).getAttribute("aria-describedby")!)!.textContent).toBe(
        '"맞혀 봐!" 버튼 클릭해야 "받아쓰기", "음성 모드 시작" 기능을 사용할 수 있습니다',
      );
      await click(name);
      expect(button(name).getAttribute("aria-pressed")).toBe("false");
    }
    expect(voiceInfo).not.toHaveBeenCalled(); // 마이크도 서버도 건드리지 않음
    await click("맞혀 봐!");
    expect([button("받아쓰기").disabled, button("음성 모드 시작").disabled]).toEqual([false, false]);
    expect(screen.queryByText(/클릭해야/)).toBeNull();
  });

  it("켜 둔 채 새 그림을 고르면 꺼지고 다시 비활성화된다. 그림이 거절돼도 같다", async () => {
    let refuse = false;
    const startDrawing = async () => {
      if (refuse) throw new ApiError(400, "그림을 읽을 수 없어요.", "INVALID_IMAGE");
      return game({});
    };
    const view = await openGame(client({ startDrawing, endDrawing: async () => game({ status: "closed" }) }));
    await click("맞혀 봐!");
    await click("받아쓰기");
    await say("하늘을 나는");
    const released = fake.stopped;
    await pickPicture(view);
    expect(fake.stopped).toBeGreaterThan(released); // 마이크를 놓음
    expect(button("받아쓰기").disabled).toBe(true);
    expect(button("받아쓰기").getAttribute("aria-pressed")).toBe("false");
    refuse = true;
    await click("맞혀 봐!");
    expect(screen.getByRole("alert").textContent).toContain("그림을 읽을 수 없어요");
    expect(button("음성 모드 시작").disabled).toBe(true);
  });

  it("말이 끝나자마자(글이 보이기 전) 보내기를 눌러도 마지막 말까지 받아 보낸다", async () => {
    const sendFeedback = vi.fn(async () => second);
    await openGame(client({ startDrawing: async () => game({}), sendFeedback }));
    await click("맞혀 봐!");
    await click("받아쓰기");
    await click("힌트 줄게");
    expect(button("힌트 보내기").disabled).toBe(true); // 아직 아무 말도 하지 않음
    await speakSound();
    expect(hintBox().value).toBe("");
    expect(button("힌트 보내기").disabled).toBe(false);
    expect(button("정답 알려 주기").disabled).toBe(true); // 말이 적힐 칸의 버튼만 켜짐
    Ear.now.turn = 1;
    Ear.now.late = "바닷가야";
    await click("힌트 보내기");
    await waitFor(() => expect(sendFeedback).toHaveBeenCalledWith("s1", "hint", "바닷가야"));
  });

  it("소리는 났는데 글이 없으면 빈 힌트를 보내지 않고 다시 말해 달라고 한다", async () => {
    const sendFeedback = vi.fn(async () => second);
    await openGame(client({ startDrawing: async () => game({}), sendFeedback }));
    await click("맞혀 봐!");
    await click("받아쓰기");
    await click("힌트 줄게");
    await speakSound();
    await click("힌트 보내기");
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("한 번 더 말하거나 글로 적어 주세요"), { timeout: 4000 });
    expect(sendFeedback).not.toHaveBeenCalled();
    expect(button("받아쓰기 끄기").getAttribute("aria-pressed")).toBe("true"); // 계속 듣는 중
    await say("바닷가야");
    expect(hintBox().value).toBe("바닷가야");
  });

  it("휴대폰에서 말로 할 때는 칸에 커서를 두지 않고(키보드가 가림), 듣는 칸에 표시를 단다", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
    await openGame(client({ startDrawing: async () => game({}) }));
    await click("맞혀 봐!");
    await click("받아쓰기");
    expect(answerBox().closest("label")!.textContent).toContain("듣는 중");
    await click("힌트 줄게");
    expect(document.activeElement).not.toBe(hintBox());
    expect(hintBox().closest("label")!.textContent).toContain("듣는 중");
    expect(answerBox().closest("label")!.textContent).not.toContain("듣는 중");
    await click("받아쓰기 끄기");
    await click("힌트 줄게");
    await click("힌트 줄게");
    expect(document.activeElement).toBe(hintBox()); // 글로 적을 때는 예전과 같음
    vi.unstubAllGlobals();
  });

  it("CASE 1·2 받아쓰기: 힌트 칸에, 힌트를 닫으면 정답 칸에 적힌다", async () => {
    const sendFeedback = vi.fn(async () => second);
    const reveal = vi.fn(async () => game({ status: "reflecting", question: "어디가 제일 좋아?", allowed_actions: ["reflect", "skip", "end"] }));
    await openGame(client({ startDrawing: async () => game({}), sendFeedback, reveal }));
    await click("맞혀 봐!");
    await click("받아쓰기");
    await click("힌트 줄게");
    await say("꼬리가", "꼬리가 길어");
    expect(hintBox().value).toBe("꼬리가 길어");
    expect(answerBox().value).toBe("");
    await click("힌트 보내기");
    expect(sendFeedback).toHaveBeenCalledWith("s1", "hint", "꼬리가 길어");
    expect(fake.spoken).toEqual([]); // 받아쓰기만 켰으면 소리로 읽지 않음
    await say("티라노사우루스야");
    expect(answerBox().value).toBe("티라노사우루스야"); // 이어서 듣기 — 토글을 다시 누를 필요 없음
    await click("정답 알려 주기");
    expect(reveal).toHaveBeenCalledWith("s1", "티라노사우루스야");
    await say("꼬리가 제일 좋아");
    expect(screen.getByLabelText<HTMLInputElement>(/내 대답/).value).toBe("꼬리가 제일 좋아");
  });

  it("CASE 3·4 음성 모드: 켜면 지금 AI 말을 읽고, 답할 때마다 AI 말을 모두 읽는다", async () => {
    const closed = game({ status: "closed", outcome: "revealed", allowed_actions: [], speech_ticket: "t3",
                          turns: [...second.turns, { speaker: "child", kind: "answer", text: "공룡" }, { speaker: "ai", kind: "close", text: "공룡이었구나!" }] });
    await openGame(client({ startDrawing: async () => game({}), sendFeedback: async () => second, reveal: async () => closed }));
    await click("맞혀 봐!");
    await click("음성 모드 시작");
    expect(fake.spoken).toEqual([{ ticket: "t1", text: "혹시 고래일까?" }]);
    expect(screen.getByText("AI 목소리로 읽고 있어요. 다 읽으면 이어서 들을게요.")).toBeTruthy();
    await finishSpeech();
    await click("힌트 줄게");
    await say("꼬리가 길어");
    await click("힌트 보내기");
    expect(fake.spoken[1]).toEqual({ ticket: "t2", text: "꼬리가 길구나! 그럼 공룡일까?" }); // 새로 나온 AI 말 전부(앞 말 제외)
    await finishSpeech();
    await say("공룡이야");
    await click("정답 알려 주기");
    expect(fake.spoken[2]).toEqual({ ticket: "t3", text: "공룡이었구나!" });
    await finishSpeech();
    expect(screen.getByText("놀이가 끝나서 듣기를 멈췄어요.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "이어서 말하기" })).toBeNull();
    expect(fake.stopped).toBeGreaterThan(0); // 마이크를 놓음
    expect(button("받아쓰기").disabled).toBe(true); // 끝난 놀이에서는 새로 켤 수 없고,
    await click("음성 모드 끄기"); // 켜져 있던 것은 끌 수 있음
    expect(button("음성 모드 시작").disabled).toBe(true);
    expect(screen.getByText(/놀이가 끝났어요\. 새 그림을 고르고/)).toBeTruthy();
  });

  it("‘맞았어!’라고만 말하면 정답 칸에 적지 않고 누를 버튼을 알려 준다", async () => {
    await openGame(client({ startDrawing: async () => game({}) }));
    await click("맞혀 봐!");
    await click("받아쓰기");
    await say("맞았", "맞았어!");
    expect(answerBox().value).toBe("");
    expect(screen.getByText(/라고 들었어요/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "맞았어" }).className).toContain("button--called");
  });

  it("AI 가 읽는 도중 답하면 읽기를 멈추고 다음 답만 읽는다", async () => {
    await openGame(client({ startDrawing: async () => game({}), sendFeedback: async () => second }));
    await click("맞혀 봐!");
    await click("음성 모드 시작");
    await click("아니야"); // 아직 읽는 중
    expect(fake.spoken.map((s) => s.ticket)).toEqual(["t1", "t2"]);
    expect(fake.endSpeech).toHaveLength(1);
  });
});
