// AI 낭독 재생: 서버가 확인해 보낸 소리 조각을 받는 대로 이어서 재생합니다(다 받을 때까지 기다리지 않음).
import type { ApiClient } from "../api";
import { TARGET_RATE, decodePcm } from "./pcm";

export type SpeechResult = "done" | "stopped" | "failed";
type Line = { type: "audio" | "done" | "error"; pcm?: string; message?: string };

/** 줄 단위 JSON 응답을 한 줄씩 읽습니다. */
export async function* readLines(body: ReadableStream<Uint8Array>): AsyncGenerator<Line> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      rest += decoder.decode(value, { stream: !done });
      const lines = rest.split("\n");
      rest = lines.pop() ?? "";
      for (const line of lines) if (line.trim()) yield JSON.parse(line) as Line;
      if (done) return;
    }
  } finally {
    reader.releaseLock();
  }
}

export class SpeechPlayer {
  private abort: AbortController | null = null;
  private sources: AudioBufferSourceNode[] = [];
  private wake: (() => void) | null = null;

  constructor(
    private readonly api: ApiClient,
    private readonly context: AudioContext,
  ) {}

  /** 이용권의 글을 읽습니다. 서버 낭독이 안 되면 기기에 설치된 한국어 목소리로 화면 글을 읽습니다. */
  async play(ticket: string, screenText: string): Promise<SpeechResult> {
    this.stop();
    const abort = new AbortController();
    this.abort = abort;
    let endsAt = 0;
    try {
      const response = await this.api.speak(ticket, abort.signal);
      if (!response.body) throw new Error("no body");
      let finished = false;
      for await (const line of readLines(response.body)) {
        if (abort.signal.aborted) return "stopped";
        if (line.type === "audio" && line.pcm) endsAt = this.enqueue(decodePcm(line.pcm), endsAt);
        else if (line.type === "error") throw new Error(line.message);
        else if (line.type === "done") finished = true;
      }
      if (!finished) throw new Error("cut off");
      await this.until(endsAt);
      return abort.signal.aborted ? "stopped" : "done";
    } catch {
      if (abort.signal.aborted) return "stopped";
      if (endsAt > 0) {
        this.silence(); // 읽다가 다른 말이 섞임 — 바로 멈춤(화면 글은 그대로)
        return "failed";
      }
      return (await this.deviceVoice(screenText, abort.signal)) ? "done" : abort.signal.aborted ? "stopped" : "failed";
    } finally {
      if (this.abort === abort) this.abort = null;
    }
  }

  stop(): void {
    this.abort?.abort();
    this.abort = null;
    this.silence();
    if (typeof speechSynthesis !== "undefined") speechSynthesis.cancel();
  }

  private enqueue(samples: Float32Array, endsAt: number): number {
    if (!samples.length) return endsAt;
    const buffer = this.context.createBuffer(1, samples.length, TARGET_RATE);
    buffer.getChannelData(0).set(samples);
    const source = this.context.createBufferSource();
    source.buffer = buffer;
    source.connect(this.context.destination);
    const at = Math.max(endsAt, this.context.currentTime + 0.06);
    source.start(at);
    this.sources.push(source);
    return at + buffer.duration;
  }

  private silence(): void {
    for (const source of this.sources) {
      try {
        source.stop();
      } catch {
        /* 이미 끝난 조각 */
      }
    }
    this.sources = [];
    this.wake?.();
  }

  /** 마지막 조각이 끝날 때까지 기다립니다(멈추면 바로 깨어남). */
  private until(endsAt: number): Promise<void> {
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, Math.max(0, endsAt - this.context.currentTime) * 1000 + 80);
      this.wake = () => {
        clearTimeout(timer);
        resolve();
      };
    });
  }

  /** 기기 안 한국어 목소리(인터넷으로 글을 보내지 않는 목소리만). */
  private deviceVoice(text: string, signal: AbortSignal): Promise<boolean> {
    if (typeof speechSynthesis === "undefined") return Promise.resolve(false);
    const voice = speechSynthesis.getVoices().find((v) => v.lang.startsWith("ko") && v.localService);
    if (!voice) return Promise.resolve(false);
    return new Promise((resolve) => {
      const utterance = new SpeechSynthesisUtterance(text.replace(/\p{Extended_Pictographic}/gu, ""));
      utterance.voice = voice;
      utterance.lang = "ko-KR";
      utterance.onend = () => resolve(!signal.aborted);
      utterance.onerror = () => resolve(false);
      speechSynthesis.speak(utterance);
    });
  }
}
