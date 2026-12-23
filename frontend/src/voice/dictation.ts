// 받아쓰기: 마이크 → (말하는 동안만) 우리 서버 WebSocket → 글.
// 화면 라이브러리와 무관한 클래스라 가짜 마이크·가짜 소켓으로 시험합니다.
import { CHUNK_MS, loudness } from "./pcm";
import type { MicSource } from "./mic";
import { TurnDetector } from "./turns";

export type DictationPhase = "listening" | "hearing" | "paused" | "asleep";
export type SocketLike = Pick<WebSocket, "send" | "close"> & {
  onopen: ((ev: Event) => unknown) | null;
  onmessage: ((ev: MessageEvent) => unknown) | null;
  onclose: ((ev: CloseEvent) => unknown) | null;
};
export type DictationOptions = {
  mic: MicSource;
  /** 연결과 첫 메시지(로그인 토큰 포함) */
  open: () => { socket: SocketLike; hello: string };
  /** 이만큼 조용하면 한마디가 끝난 것으로 봄 */
  endMs: number;
  /** key 는 한마디마다 다름. text 는 조각이 아니라 지금까지의 전체 글 */
  onTurn: (key: string, text: string) => void;
  onPhase: (phase: DictationPhase) => void;
  onProblem: (message: string, code: string) => void;
  /** 듣기 시작하고 한참 말이 없음 */
  onQuiet: () => void;
  now?: () => number;
};

const PREROLL = 5; // 말의 첫소리가 잘리지 않게 0.5초 앞부터 보냄
const MAX_QUEUE = 45; // 연결되는 동안 모아 둘 조각(4.5초 — 서버가 받아 주는 6초보다 짧게)
export const SLEEP_AFTER_MS = 25_000;
export const QUIET_HINT_MS = 8_000;
export const SETTLE_MS = 1_800;
const RENEW_BEFORE_S = 12; // 제한 시간 12초 전부터 말 없는 틈을 찾고, 3초 전이면 말하는 중이라도 넘김
const FORCE_BEFORE_S = 3;
const LOST = "받아쓰기 연결이 끊겼어요. 다시 누르거나 글로 적어 주세요.";
const STOP = JSON.stringify({ type: "stop" });
const COMMIT = JSON.stringify({ type: "commit" });

type Item = string | Int16Array;
type Connection = {
  id: number;
  socket: SocketLike;
  ready: boolean;
  queue: Item[];
  ending: boolean;
  renewAt: number;
  forceAt: number;
  finished: Promise<void>;
  finish: () => void;
};

export class Dictation {
  private connection: Connection | null = null;
  private micOpen: Promise<void> | null = null;
  private listening = false;
  private count = 0;
  private drops = 0;
  private preroll: Int16Array[] = [];
  private readonly detector: TurnDetector;
  private lastVoiceAt = 0;
  private hinted = false;
  private readonly now: () => number;

  constructor(private readonly options: DictationOptions) {
    this.detector = new TurnDetector(options.endMs);
    this.now = options.now ?? (() => performance.now());
  }

  /** 마이크 허락을 받고 엽니다(소리는 아직 보내지 않음). */
  openMic(): Promise<void> {
    this.micOpen ??= this.options.mic.start((pcm) => this.onChunk(pcm)).then(() => {
      if (!this.listening) this.options.mic.mute(true);
    });
    return this.micOpen;
  }

  async resume(): Promise<void> {
    if (this.listening) return;
    this.listening = true;
    this.preroll = [];
    this.detector.reset();
    this.lastVoiceAt = this.now();
    this.hinted = false;
    this.drops = 0;
    this.options.onPhase("listening");
    this.connect(); // 연결되는 동안 한 말도 모아 두었다가 보냄
    await this.openMic();
    if (this.listening) this.options.mic.mute(false);
  }

  /** 듣기를 멈추고, 말하던 것의 마지막 글을 기다립니다(최대 1.8초). */
  async pause(phase: "paused" | "asleep" = "paused"): Promise<void> {
    if (!this.listening) return;
    this.listening = false;
    this.detector.reset();
    this.preroll = [];
    this.options.mic.mute(true);
    this.options.onPhase(phase);
    const c = this.connection;
    if (!c) return;
    this.end(c);
    await Promise.race([c.finished, new Promise<void>((resolve) => setTimeout(resolve, SETTLE_MS))]);
  }

  /** 마이크를 놓습니다(브라우저의 '마이크 사용 중' 표시도 꺼짐). */
  release(): void {
    if (this.listening) void this.pause();
    this.micOpen = null;
    this.options.mic.stop();
  }

  // ── 마이크 ──────────────────────────────────────────────
  private onChunk(pcm: Int16Array): void {
    if (!this.listening) return;
    const event = this.detector.push(loudness(pcm), CHUNK_MS);
    if (event === "start") {
      this.preroll.forEach((chunk) => this.send(chunk));
      this.preroll = [];
      this.options.onPhase("hearing");
    }
    if (event === null && !this.detector.speaking) {
      this.preroll = [...this.preroll, pcm].slice(-PREROLL); // 말하지 않을 때의 소리는 기기 밖으로 나가지 않음
      this.whileQuiet();
      return;
    }
    this.lastVoiceAt = this.now();
    this.send(pcm);
    if (event === "end") {
      this.send(COMMIT);
      this.options.onPhase("listening");
    }
    this.renewIfDue();
  }

  private whileQuiet(): void {
    const quiet = this.now() - this.lastVoiceAt;
    if (quiet > SLEEP_AFTER_MS) {
      void this.pause("asleep");
      return;
    }
    if (quiet > QUIET_HINT_MS && !this.hinted) {
      this.hinted = true;
      this.options.onQuiet();
    }
    this.renewIfDue();
  }

  // ── 연결 ───────────────────────────────────────────────
  private send(item: Item): void {
    const c = this.connection;
    if (!c) return;
    if (c.ready) this.put(c, item);
    else {
      c.queue.push(item);
      if (c.queue.length > MAX_QUEUE) c.queue.shift();
    }
  }

  private put(c: Connection, item: Item): void {
    c.socket.send(typeof item === "string" ? item : (item.buffer as ArrayBuffer));
  }

  /** 이 연결에 더 보내지 않습니다. 서버가 마지막 글을 주고 닫으면 finished. */
  private end(c: Connection): void {
    if (c.ending) return;
    c.ending = true;
    if (c.ready) this.put(c, STOP);
    else if (c.queue.length) c.queue.push(STOP); // 연결되면 모아 둔 말까지 보내고 끝냄
    else {
      c.finish();
      c.socket.close();
    }
  }

  /** 연결 제한 시간이 다가오면 새 연결로 이어 갑니다(사용자는 모름). 앞 연결은 마지막 글을 주고 스스로 닫힘. */
  private renewIfDue(): void {
    const c = this.connection;
    if (!c?.ready || this.now() < (this.detector.speaking ? c.forceAt : c.renewAt)) return;
    this.end(c);
    this.connect();
  }

  private connect(): void {
    this.count += 1;
    let finish: () => void = () => undefined;
    const finished = new Promise<void>((resolve) => {
      finish = resolve;
    });
    const { socket, hello } = this.options.open();
    const c: Connection = { id: this.count, socket, ready: false, queue: [], ending: false, renewAt: Infinity,
                            forceAt: Infinity, finished, finish };
    this.connection = c;
    socket.onopen = () => socket.send(hello);
    socket.onmessage = (event) => this.onMessage(c, String(event.data));
    socket.onclose = () => this.onClosed(c);
  }

  private onMessage(c: Connection, data: string): void {
    const message = JSON.parse(data) as {
      type: string; turn?: number; text?: string; code?: string; message?: string; max_seconds?: number;
    };
    if (message.type === "ready") {
      c.ready = true;
      const limit = message.max_seconds ?? 50;
      c.renewAt = this.now() + Math.max(1, limit - RENEW_BEFORE_S) * 1000;
      c.forceAt = this.now() + Math.max(2, limit - FORCE_BEFORE_S) * 1000;
      c.queue.splice(0).forEach((item) => this.put(c, item));
    } else if (message.type === "delta" || message.type === "final") {
      this.drops = 0;
      if (message.text) this.options.onTurn(`${c.id}:${message.turn}`, message.text);
    } else if (message.type === "closed") {
      const expected = c.ending;
      c.ending = true;
      c.finish();
      if (!expected && c === this.connection && this.listening) this.connect(); // 서버가 제한 시간으로 닫음 → 이어서
    } else if (message.type === "error") {
      const stale = c.ending || c !== this.connection;
      c.ending = true;
      c.finish();
      if (!stale || message.code === "UNAUTHORIZED") this.fail(message.message ?? LOST, message.code ?? "ERROR");
    }
  }

  private onClosed(c: Connection): void {
    c.finish();
    if (c.ending || c !== this.connection || !this.listening) return;
    this.drops += 1; // 예고 없이 끊김(배포·네트워크) — 한 번은 조용히 다시 연결
    if (this.drops <= 1) this.connect();
    else this.fail(LOST, "LOST");
  }

  private fail(message: string, code: string): void {
    this.listening = false;
    this.options.mic.mute(true);
    this.options.onProblem(message, code);
  }
}
