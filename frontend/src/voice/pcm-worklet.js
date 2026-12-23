// 마이크 소리를 2048개씩 모아 화면 코드로 넘기는 오디오 작업자(별도 스레드 — 화면이 바빠도 소리가 끊기지 않음).
// 계산(24kHz 변환·말소리 감지)은 시험하기 쉽게 화면 쪽 pcm.ts·turns.ts 에서 합니다.
class PcmTap extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array(2048);
    this.filled = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel) {
      for (let i = 0; i < channel.length; i += 1) {
        this.buffer[this.filled] = channel[i];
        this.filled += 1;
        if (this.filled === this.buffer.length) {
          this.port.postMessage(this.buffer.slice());
          this.filled = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("pcm-tap", PcmTap);
