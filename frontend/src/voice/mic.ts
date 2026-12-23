// 마이크 열기 → 24kHz PCM16 0.1초 조각. 소리는 파일로도, 메모리에도 남기지 않습니다(보내고 버림).
import workletUrl from "./pcm-worklet.js?url&no-inline";
import { Resampler } from "./pcm";

export type ChunkHandler = (pcm: Int16Array) => void;
export type MicSource = { start: (onChunk: ChunkHandler) => Promise<void>; mute: (muted: boolean) => void; stop: () => void };

/** 마이크를 열지 못한 이유를 사람이 고칠 수 있는 말로. */
export function micProblem(error: unknown): string {
  const name = error instanceof DOMException || error instanceof Error ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError")
    return "마이크가 막혀 있어요. 주소창 왼쪽 아이콘을 눌러 마이크를 ‘허용’으로 바꾼 뒤 다시 눌러 주세요.";
  if (name === "NotFoundError" || name === "OverconstrainedError")
    return "마이크를 찾지 못했어요. 마이크를 연결하고 다시 누르거나, 글로 적어 주세요.";
  if (name === "NotReadableError") return "다른 프로그램이 마이크를 쓰고 있어요. 그 프로그램을 닫고 다시 눌러 주세요.";
  if (name === "MicUnsupported") return "이 브라우저나 주소에서는 마이크를 쓸 수 없어요(https 필요). 글로 적어 주세요.";
  return "마이크를 켜지 못했어요. 다시 누르거나 글로 적어 주세요.";
}

export class BrowserMic implements MicSource {
  private stream: MediaStream | null = null;
  private nodes: AudioNode[] = [];

  constructor(private readonly context: AudioContext) {}

  async start(onChunk: ChunkHandler): Promise<void> {
    if (!navigator.mediaDevices?.getUserMedia || !this.context.audioWorklet) {
      throw Object.assign(new Error("mic unsupported"), { name: "MicUnsupported" });
    }
    this.stream = await navigator.mediaDevices.getUserMedia({
      // 메아리 제거: 음성 모드에서 스피커로 나온 AI 목소리가 다시 들어오는 것을 줄임(+ AI 가 말하는 동안은 아예 듣지 않음)
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    await this.context.audioWorklet.addModule(workletUrl);
    const source = this.context.createMediaStreamSource(this.stream);
    const tap = new AudioWorkletNode(this.context, "pcm-tap", { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1 });
    const resampler = new Resampler(this.context.sampleRate);
    tap.port.onmessage = (event: MessageEvent<Float32Array>) => {
      for (const chunk of resampler.push(event.data)) onChunk(chunk);
    };
    const silent = this.context.createGain();
    silent.gain.value = 0; // 일부 브라우저는 출력에 이어진 노드만 돌림 — 소리는 내지 않음
    source.connect(tap).connect(silent).connect(this.context.destination);
    this.nodes = [source, tap, silent];
  }

  mute(muted: boolean): void {
    this.stream?.getAudioTracks().forEach((track) => {
      track.enabled = !muted;
    });
  }

  stop(): void {
    this.nodes.forEach((node) => node.disconnect());
    this.nodes = [];
    this.stream?.getTracks().forEach((track) => track.stop()); // 브라우저의 '마이크 사용 중' 표시도 꺼짐
    this.stream = null;
  }
}
