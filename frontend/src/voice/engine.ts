// 브라우저 소리 장치를 한곳에 모음(시험에서는 이 파일만 가짜로 바꿈).
import type { ApiClient } from "../api";
import { BrowserMic, type MicSource } from "./mic";
import { SpeechPlayer } from "./speech";

export type Engine = { mic: MicSource; player: Pick<SpeechPlayer, "play" | "stop">; close: () => void };

/** 버튼을 누른 순간에 불러야 합니다 — 브라우저는 사용자가 누른 뒤에만 소리를 켤 수 있게 합니다. */
export function createEngine(api: ApiClient): Engine {
  const context = new AudioContext();
  void context.resume();
  return {
    mic: new BrowserMic(context),
    player: new SpeechPlayer(api, context),
    close: () => void context.close().catch(() => undefined),
  };
}
