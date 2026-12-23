// 음성 모듈(순수 함수·받아쓰기 클라이언트·낭독 줄 읽기) — 가짜 마이크·가짜 소켓
import { describe, expect, it, vi } from "vitest";
import { Dictation, QUIET_HINT_MS, SLEEP_AFTER_MS, type SocketLike } from "./dictation";
import { micProblem, type ChunkHandler } from "./mic";
import { CHUNK_SAMPLES, Resampler, decodePcm, loudness, toPcm16 } from "./pcm";
import { readLines } from "./speech";
import { TurnDetector, TurnWriter, quickReplyOf, type VoiceSink } from "./turns";

describe("24kHz 변환", () => {
  it.each([48000, 44100, 16000])("%dHz 1초를 24kHz 약 1초로 바꾸고 조각 사이가 끊기지 않는다", (rate) => {
    const r = new Resampler(rate);
    const tone = Float32Array.from({ length: rate * 2 }, (_, i) => 0.5 * Math.sin((2 * Math.PI * 440 * i) / rate));
    const chunks: Int16Array[] = [];
    for (let i = 0; i < tone.length; i += 2048) chunks.push(...r.push(tone.slice(i, i + 2048)));
    expect(chunks.length).toBeGreaterThanOrEqual(19);
    expect(chunks.every((c) => c.length === CHUNK_SAMPLES)).toBe(true);
    const all = Int16Array.from(chunks.flatMap((c) => [...c]));
    const crossings = all.reduce((n, v, i) => n + (i > 0 && (all[i - 1] ?? 0) < 0 && v >= 0 ? 1 : 0), 0);
    expect(Math.abs(crossings / (all.length / 24000) - 440)).toBeLessThan(3); // 음높이 그대로
    expect(loudness(all)).toBeCloseTo(0.5 / Math.SQRT2, 1);
  });

  it("범위를 넘는 소리는 자르고, 서버 소리(base64)는 되돌린다", () => {
    expect([...toPcm16([2, -2, 0])]).toEqual([32767, -32767, 0]);
    const bytes = new Uint8Array(new Int16Array([0, 16384, -16384]).buffer);
    expect([...decodePcm(btoa(String.fromCharCode(...bytes)))]).toEqual([0, 0.5, -0.5]);
  });
});

describe("한마디 나누기", () => {
  const feed = (d: TurnDetector, level: number, n: number) => Array.from({ length: n }, () => d.push(level, 100)).filter(Boolean);
  it("두 조각 넘게 크면 시작, 정한 시간만큼 조용하면 끝", () => {
    const d = new TurnDetector(1200);
    expect(feed(d, 0.002, 20)).toEqual([]);
    expect(feed(d, 0.2, 1)).toEqual([]); // 딱 소리 한 번
    expect(feed(d, 0.002, 3)).toEqual([]);
    expect(feed(d, 0.1, 10)).toEqual(["start"]);
    expect(feed(d, 0.002, 11)).toEqual([]);
    expect(feed(d, 0.002, 1)).toEqual(["end"]);
  });
  it("시끄러운 교실에서도 소음을 말로 착각해 계속 듣지 않는다", () => {
    const d = new TurnDetector(1200);
    feed(d, 0.012, 60); // 선풍기·웅성거림
    expect(d.speaking).toBe(false);
    expect(feed(d, 0.012, 20)).toEqual([]);
    expect(feed(d, 0.12, 5)).toEqual(["start"]);
  });
});

describe("받아쓴 글을 칸에 넣기", () => {
  function box(id: string, initial = "", max = 1000) {
    const state = { value: initial };
    const sink: VoiceSink = { id, read: () => state.value, write: (v) => (state.value = v), max };
    return { state, sink };
  }
  it("앞에 적어 둔 글 뒤에 붙이고, 이번에 말한 부분만 바꿔 쓴다", () => {
    const { state, sink } = box("a", "어제 있던 일.");
    const w = new TurnWriter(() => sink);
    w.write("1:1", "기말");
    w.write("1:1", "기말고사를 망쳤어");
    w.write("1:2", "너무 속상해");
    w.write("1:1", "기말고사를 망쳤어."); // 앞 한마디가 늦게 확정돼도 순서 그대로
    expect(state.value).toBe("어제 있던 일. 기말고사를 망쳤어. 너무 속상해");
  });
  it("손으로 고치거나 보낸 뒤에는 늦게 온 글이 덮어쓰지 않는다", () => {
    const { state, sink } = box("a");
    const w = new TurnWriter(() => sink);
    w.write("1:1", "고래야");
    state.value = "고래 상어야"; // 직접 고침
    w.write("1:1", "고래야.");
    expect(state.value).toBe("고래 상어야");
    w.write("1:2", "바닷속이야"); // 다음 말은 고친 글 뒤에
    expect(state.value).toBe("고래 상어야 바닷속이야");
    w.seal();
    state.value = "";
    w.write("1:2", "바닷속이야.");
    expect(state.value).toBe("");
  });
  it("말하는 도중 다른 칸을 눌러도 시작한 칸에 끝까지 적고, 길이 제한을 지킨다", () => {
    const [hint, answer] = [box("hint", "", 10), box("answer")];
    let target = hint.sink;
    const w = new TurnWriter(() => target);
    w.write("1:1", "꼬리가");
    target = answer.sink;
    w.write("1:1", "꼬리가 아주 길고 뾰족해");
    w.write("1:2", "공룡이야");
    expect([hint.state.value, answer.state.value]).toEqual(["꼬리가 아주 길고 ", "공룡이야"]);
  });
  it.each([
    ["맞았어!", "correct"], ["응, 맞아", "correct"], ["아니야", "wrong"], ["아니 아니야", "wrong"],
    ["아니야 고래야", null], ["맞았어 근데 고래야", null], ["정답은 고래", null], ["", null],
  ])("짧은 대답 구분: %s", (text, expected) => expect(quickReplyOf(text)).toBe(expected));
});

class FakeSocket implements SocketLike {
  sent: (string | ArrayBuffer)[] = [];
  onopen: SocketLike["onopen"] = null;
  onmessage: SocketLike["onmessage"] = null;
  onclose: SocketLike["onclose"] = null;
  send(data: unknown) {
    this.sent.push(data as string);
  }
  close() {
    this.onclose?.({} as CloseEvent);
  }
  say(body: object) {
    this.onmessage?.({ data: JSON.stringify(body) } as MessageEvent);
  }
  ready(max_seconds = 50) {
    this.onopen?.({} as Event);
    this.say({ type: "ready", max_seconds });
  }
  get audio() {
    return this.sent.filter((s) => typeof s !== "string").length;
  }
  get controls() {
    return this.sent.filter((s): s is string => typeof s === "string").map((s) => (JSON.parse(s) as { type: string }).type);
  }
}

function rig() {
  let push: ChunkHandler = () => undefined;
  let clock = 0;
  const sockets: FakeSocket[] = [];
  const log = { phases: [] as string[], turns: [] as string[], problems: [] as string[], quiet: 0 };
  const mic = { start: vi.fn(async (h: ChunkHandler) => void (push = h)), mute: vi.fn(), stop: vi.fn() };
  const dictation = new Dictation({
    mic,
    open: () => {
      const socket = new FakeSocket();
      sockets.push(socket);
      return { socket, hello: JSON.stringify({ type: "start", token: "t" }) };
    },
    endMs: 1200,
    onTurn: (key, text) => log.turns.push(`${key} ${text}`),
    onPhase: (p) => log.phases.push(p),
    onProblem: (_message, code) => log.problems.push(code),
    onQuiet: () => (log.quiet += 1),
    now: () => clock,
  });
  const feed = (level: number, chunks: number) => {
    for (let i = 0; i < chunks; i += 1) {
      clock += 100;
      push(new Int16Array(CHUNK_SAMPLES).fill(Math.round(level * 32768)));
    }
  };
  return { dictation, mic, sockets, log, feed };
}

describe("받아쓰기 클라이언트", () => {
  it("말하는 동안만 소리를 보내고, 말이 끝나면 한마디를 마무리한다", async () => {
    const { dictation, sockets, log, feed } = rig();
    await dictation.resume();
    sockets[0]!.ready();
    feed(0.001, 30); // 조용한 3초
    expect(sockets[0]!.audio).toBe(0); // 기기 밖으로 나간 소리 없음
    feed(0.1, 10);
    feed(0.001, 12);
    expect(sockets[0]!.audio).toBe(5 - 1 + 10 + 12); // 앞 0.4초 + 말 + 말끝(두 번째 큰 조각에서 시작을 알아챔)
    expect(sockets[0]!.controls).toEqual(["start", "commit"]);
    sockets[0]!.say({ type: "delta", turn: 1, text: "고래" });
    sockets[0]!.say({ type: "final", turn: 1, text: "고래야" });
    expect(log.turns).toEqual(["1:1 고래", "1:1 고래야"]);
    expect(log.phases).toEqual(["listening", "hearing", "listening"]);
  });

  it("연결되기 전에 한 말은 모아 두었다가 보낸다", async () => {
    const { dictation, sockets, feed } = rig();
    await dictation.resume();
    feed(0.1, 10);
    expect(sockets[0]!.sent).toEqual([]);
    sockets[0]!.ready();
    expect(sockets[0]!.audio).toBe(10);
  });

  it("보내기 전에 마지막 글을 기다린다(연결 전이어도)", async () => {
    const { dictation, sockets, log, feed } = rig();
    await dictation.resume();
    feed(0.1, 5);
    let settled = false;
    const paused = dictation.pause().then(() => (settled = true));
    await Promise.resolve();
    expect(settled).toBe(false);
    sockets[0]!.ready();
    expect(sockets[0]!.controls).toEqual(["start", "stop"]);
    sockets[0]!.say({ type: "final", turn: 1, text: "바다야" });
    sockets[0]!.say({ type: "closed", reason: "done" });
    await paused;
    expect(log.turns).toEqual(["1:1 바다야"]);
    expect(log.problems).toEqual([]);
  });

  it("연결 제한 시간 전에 말 없는 틈에서 새 연결로 이어 간다", async () => {
    const { dictation, sockets, log, feed } = rig();
    await dictation.resume();
    sockets[0]!.ready(50);
    for (let i = 0; i < 9; i += 1) {
      feed(0.1, 30);
      feed(0.001, 15);
    }
    expect(sockets.length).toBe(2);
    expect(sockets[0]!.controls.at(-1)).toBe("stop");
    sockets[1]!.ready();
    sockets[0]!.say({ type: "error", code: "REPLACED", message: "옛 연결" }); // 옛 연결의 알림은 무시
    feed(0.1, 5);
    expect(sockets[1]!.audio).toBeGreaterThan(0);
    expect(log.problems).toEqual([]);
  });

  it("쉬지 않고 길게 말해도 소리를 잃지 않고 이어 간다", async () => {
    const { dictation, sockets, feed } = rig();
    await dictation.resume();
    sockets[0]!.ready(50);
    feed(0.1, 480);
    sockets[1]!.ready(50);
    feed(0.1, 20);
    expect(sockets[0]!.audio + sockets[1]!.audio).toBe(500);
  });

  it("오래 조용하면 알려 주고, 더 조용하면 쉰다", async () => {
    const { dictation, mic, log, feed } = rig();
    await dictation.resume();
    feed(0.001, QUIET_HINT_MS / 100 + 1);
    expect(log.quiet).toBe(1);
    feed(0.001, (SLEEP_AFTER_MS - QUIET_HINT_MS) / 100 + 1);
    expect(log.phases.at(-1)).toBe("asleep");
    expect(mic.mute).toHaveBeenLastCalledWith(true);
  });

  it("끊기면 한 번은 다시 연결하고, 또 끊기거나 서버가 거절하면 이유를 알린다", async () => {
    const { dictation, sockets, log } = rig();
    await dictation.resume();
    sockets[0]!.close();
    expect(sockets.length).toBe(2);
    sockets[1]!.close();
    expect(log.problems).toEqual(["LOST"]);
    const other = rig();
    await other.dictation.resume();
    other.sockets[0]!.say({ type: "error", code: "VOICE_DAILY_LIMIT", message: "오늘 쓸 수 있는…" });
    expect(other.log.problems).toEqual(["VOICE_DAILY_LIMIT"]);
  });
});

describe("도움말·낭독 줄", () => {
  it("마이크 문제를 고칠 수 있는 말로 알려 준다", () => {
    expect(micProblem(new DOMException("x", "NotAllowedError"))).toContain("허용");
    expect(micProblem(new DOMException("x", "NotFoundError"))).toContain("연결");
    expect(micProblem("이상한 값")).toContain("글로 적어");
  });
  it("조각이 줄 중간에서 끊겨 와도 한 줄씩 읽는다", async () => {
    const encoder = new TextEncoder();
    const text = '{"type":"audio","pcm":"AAA="}\n{"type":"error","message":"읽지 못했어요"}\n';
    const bytes = encoder.encode(text);
    const body = new ReadableStream<Uint8Array>({
      start(c) {
        for (let i = 0; i < bytes.length; i += 7) c.enqueue(bytes.slice(i, i + 7)); // 한글 글자 중간에서도 끊음
        c.close();
      },
    });
    const lines = [];
    for await (const line of readLines(body)) lines.push(line);
    expect(lines).toEqual([{ type: "audio", pcm: "AAA=" }, { type: "error", message: "읽지 못했어요" }]);
  });
});
