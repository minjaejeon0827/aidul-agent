// 소리 숫자 다루기(순수 함수) — 받아쓰기 서버는 PCM16 모노 24kHz 만 받습니다.

export const TARGET_RATE = 24000;
/** 서버로 보내는 조각 하나: 0.1초 */
export const CHUNK_SAMPLES = 2400;
export const CHUNK_MS = 100;

/**
 * 브라우저 마이크(보통 48kHz·44.1kHz)를 24kHz 로 줄이고 0.1초 조각으로 나눕니다.
 * 구간 평균을 써서 높은 소리가 접혀 들어오는 잡음을 줄입니다. 조각 사이의 나머지는 다음 입력으로 이어집니다.
 */
export class Resampler {
  private carry: Float32Array = new Float32Array(0);
  private position = 0;
  private out: number[] = [];

  constructor(private readonly inputRate: number) {}

  push(input: Float32Array): Int16Array[] {
    const data = new Float32Array(this.carry.length + input.length);
    data.set(this.carry);
    data.set(input, this.carry.length);
    const step = this.inputRate / TARGET_RATE;
    let at = this.position;
    while (at + step <= data.length) {
      const from = Math.floor(at);
      const to = Math.max(from + 1, Math.floor(at + step));
      let sum = 0;
      for (let i = from; i < to; i += 1) sum += data[i] ?? 0;
      this.out.push(sum / (to - from));
      at += step;
    }
    const used = Math.floor(at);
    this.carry = data.slice(used);
    this.position = at - used;
    const chunks: Int16Array[] = [];
    while (this.out.length >= CHUNK_SAMPLES) chunks.push(toPcm16(this.out.splice(0, CHUNK_SAMPLES)));
    return chunks;
  }
}

export function toPcm16(samples: ArrayLike<number>): Int16Array {
  const pcm = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i += 1) {
    const v = Math.max(-1, Math.min(1, samples[i] ?? 0));
    pcm[i] = Math.round(v * 32767);
  }
  return pcm;
}

/** 소리 크기(0~1, 제곱 평균). */
export function loudness(pcm: Int16Array): number {
  if (pcm.length === 0) return 0;
  let sum = 0;
  for (const v of pcm) sum += (v / 32768) ** 2;
  return Math.sqrt(sum / pcm.length);
}

/** base64 PCM16(리틀 엔디언) → 재생용 실수 배열. */
export function decodePcm(base64: string): Float32Array {
  const binary = atob(base64);
  const samples = new Float32Array(Math.floor(binary.length / 2));
  for (let i = 0; i < samples.length; i += 1) {
    const raw = binary.charCodeAt(i * 2) | (binary.charCodeAt(i * 2 + 1) << 8);
    samples[i] = (raw >= 0x8000 ? raw - 0x10000 : raw) / 32768;
  }
  return samples;
}
