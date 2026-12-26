// 음성 기능의 상태(꺼짐·받아쓰기·음성 모드)를 화면과 잇는 훅. 두 탭이 같은 훅을 씁니다.
//
//   꺼짐 ─(받아쓰기)→ 듣기 ─(보내기)→ 기다림 ─(답)→ 듣기 또는 쉬기
//   꺼짐 ─(음성 모드)→ [AI 가 할 말이 있으면 읽기] → 듣기 ─(보내기)→ 기다림 ─(답)→ 읽기 → 듣기 또는 쉬기
//
// AI 가 말하는 동안에는 듣지 않습니다(스피커 소리가 아이 말로 적히는 것을 막음).
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, describeError, type ApiClient, type VoiceFeature } from "../api";
import { Dictation } from "./dictation";
import { createEngine, type Engine } from "./engine";
import { micProblem } from "./mic";
import { TurnWriter, type VoiceSink } from "./turns";

export type VoiceMode = "off" | "dictation" | "voice";
export type VoicePhase = "off" | "opening" | "listening" | "hearing" | "paused" | "speaking" | "asleep";
/** 읽어 줄 AI 말: 서버가 준 이용권과 화면에 보이는 글(서버 낭독이 안 될 때 기기 목소리용). */
export type SpokenLine = { ticket: string | null | undefined; text: string };

export type VoiceOptions = {
  api: ApiClient;
  feature: VoiceFeature;
  /** 이 탭이 보이는지. 다른 탭으로 가면 마이크를 끕니다. */
  active: boolean;
  endMs: number;
  /** 지금 받아쓴 글을 넣을 칸(없으면 듣지 않고 쉼) */
  target: () => VoiceSink | null;
  /** 음성 모드를 켠 순간 읽어 줄 말(그림 놀이: 지금 AI 말) */
  opening?: () => SpokenLine | null;
  /** 답이 온 뒤 이어서 들을지(그림 놀이는 주고받기, 오늘의 문장은 쉬기) */
  keepListening: boolean;
  /** 받아쓴 글을 칸에 넣기 전에 살펴봄. true 면 칸에 넣지 않음 */
  intercept?: (text: string) => boolean;
  onUnauthorized: () => void;
};

export type Voice = {
  mode: VoiceMode;
  phase: VoicePhase;
  note: string | null;
  problem: string | null;
  /** 말하는 중이거나, 방금 한 말의 글을 기다리는 중(글이 보이기 전에도 ‘보내기’를 누를 수 있게) */
  catching: boolean;
  toggle: (kind: "dictation" | "voice") => void;
  /** 켜져 있으면 끕니다(새 그림을 골랐을 때). */
  stop: () => void;
  settle: () => Promise<void>;
  reply: (line: SpokenLine | null) => void;
  wake: () => void;
  hush: () => void;
};

const QUIET = "말소리가 안 들려요. 마이크를 확인하거나 조금 더 크게 말해 주세요.";
const SPEECH_FAILED = "이번 말은 소리로 읽지 못했어요. 화면의 글을 봐 주세요.";
const TEXT_ONLY_MIC = " 지금은 AI 목소리만 들려 드려요.";

type Session = {
  engine: Engine;
  dictation: Dictation;
  writer: TurnWriter;
  hasMic: boolean;
  ready: boolean;
  /** 준비되기 전에 온 답(undefined = 없음) */
  pending: SpokenLine | null | undefined;
  /** 지금 차례 번호 — 새 차례가 시작되면 앞 차례의 남은 일은 멈춤 */
  step: number;
};

export function useVoice(options: VoiceOptions): Voice {
  const [mode, setMode] = useState<VoiceMode>("off");
  const [phase, setPhase] = useState<VoicePhase>("off");
  const [note, setNote] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [catching, setCatching] = useState(false);
  const live = useRef(options);
  live.current = options;
  const modeRef = useRef<VoiceMode>("off");
  const session = useRef<Session | null>(null);

  const off = useCallback((why: string | null = null) => {
    const s = session.current;
    session.current = null;
    modeRef.current = "off";
    setMode("off");
    setPhase("off");
    setNote(null);
    setProblem(why);
    setCatching(false);
    if (!s) return;
    s.engine.player.stop();
    const last = s.dictation.pause(); // 끄기 직전에 한 말도 칸에 마저 적음
    s.dictation.release();
    void last.finally(() => {
      s.writer.seal();
      s.engine.close();
    });
  }, []);

  /** 읽을 말이 있으면 읽고, 들을 칸이 있으면 듣습니다. */
  const run = useCallback(async (s: Session, line: SpokenLine | null, listen: boolean) => {
    s.step += 1;
    const step = s.step;
    const alive = () => session.current === s && s.step === step;
    if (modeRef.current === "voice" && line?.ticket) {
      await s.dictation.pause();
      if (!alive()) return;
      setNote(null);
      setPhase("speaking");
      const result = await s.engine.player.play(line.ticket, line.text);
      if (!alive()) return;
      if (result === "failed") setNote(SPEECH_FAILED);
    }
    if (!alive()) return;
    setCatching(false);
    if (listen && s.hasMic && live.current.target()) {
      s.writer.seal();
      try {
        await s.dictation.resume();
      } catch (error) {
        if (alive()) off(micProblem(error));
      }
      return;
    }
    await s.dictation.pause("asleep");
    if (!alive()) return;
    setPhase("asleep");
    if (!live.current.target()) s.dictation.release(); // 놀이가 끝남 — 마이크를 놓음(다음 놀이에서 다시 엶)
  }, [off]);

  const turnOn = useCallback(async (kind: "dictation" | "voice") => {
    const { api, feature, endMs } = live.current;
    let s: Session;
    try {
      const engine = createEngine(api);
      const writer = new TurnWriter(() => live.current.target());
      const alive = () => session.current?.dictation === dictation;
      const dictation: Dictation = new Dictation({
        mic: engine.mic,
        open: () => api.openDictation(feature),
        endMs,
        onTurn: (key, text) => {
          writer.write(key, live.current.intercept?.(text) ? "" : text);
          if (alive()) setCatching(false);
        },
        onPhase: (next) => {
          if (!alive()) return;
          if (next === "hearing") setNote(null);
          if (next === "hearing" || next === "asleep") setCatching(next === "hearing");
          setPhase(next);
        },
        onQuiet: () => alive() && setNote(QUIET),
        onProblem: (message, code) => {
          if (!alive()) return;
          off(message);
          if (code === "UNAUTHORIZED") live.current.onUnauthorized();
        },
      });
      s = { engine, dictation, writer, hasMic: true, ready: false, pending: undefined, step: 0 };
    } catch {
      setProblem(micProblem(Object.assign(new Error("no audio"), { name: "MicUnsupported" })));
      return;
    }
    session.current = s;
    modeRef.current = kind;
    setMode(kind);
    setPhase("opening");
    setNote(null);
    setProblem(null);
    const alive = () => session.current === s;
    try {
      const info = await api.voiceInfo();
      if (!alive()) return;
      if (!info.features[feature]) {
        off(info.message ?? "지금은 이 화면에서 음성 기능을 쓸 수 없어요. 글로 적어 주세요.");
        return;
      }
      try {
        await s.dictation.openMic();
      } catch (error) {
        if (!alive()) return;
        if (kind === "dictation") {
          off(micProblem(error));
          return;
        }
        s.hasMic = false; // 마이크가 없어도 AI 목소리는 들을 수 있음
        setNote(micProblem(error) + TEXT_ONLY_MIC);
      }
      if (!alive()) return;
      s.ready = true;
      const line = s.pending !== undefined ? s.pending : (live.current.opening?.() ?? null);
      await run(s, line, true);
    } catch (error) {
      if (!alive()) return;
      off(describeError(error));
      if (error instanceof ApiError && error.statusCode === 401) live.current.onUnauthorized();
    }
  }, [off, run]);

  const toggle = useCallback((kind: "dictation" | "voice") => {
    const wasOn = modeRef.current === kind;
    if (modeRef.current !== "off") off();
    if (!wasOn) void turnOn(kind);
  }, [off, turnOn]);

  /** 보내기 직전: 말하던 것의 마지막 글까지 칸에 들어오게 합니다(최대 1.8초). */
  const settle = useCallback(async () => {
    const s = session.current;
    if (!s) return;
    s.step += 1;
    s.engine.player.stop();
    await s.dictation.pause();
    s.writer.seal();
    if (session.current === s) setPhase("paused");
  }, []);

  /** 답이 왔을 때(실패했으면 null). */
  const reply = useCallback((line: SpokenLine | null) => {
    const s = session.current;
    if (!s) return;
    if (!s.ready) s.pending = line;
    else void run(s, line, live.current.keepListening);
  }, [run]);

  const wake = useCallback(() => {
    const s = session.current;
    if (s?.ready) void run(s, null, true);
  }, [run]);

  const hush = useCallback(() => session.current?.engine.player.stop(), []);
  const stop = useCallback(() => {
    if (modeRef.current !== "off") off();
  }, [off]);

  // 다른 탭·다른 앱으로 가면 끕니다(보이지 않는 곳에서 마이크가 켜져 있지 않게)
  const { active } = options;
  useEffect(() => {
    if (!active && modeRef.current !== "off") off();
  }, [active, off]);
  useEffect(() => {
    const onHide = () => {
      if (document.hidden && modeRef.current !== "off") off();
    };
    document.addEventListener("visibilitychange", onHide);
    return () => {
      document.removeEventListener("visibilitychange", onHide);
      if (modeRef.current !== "off") off();
    };
  }, [off]);

  return { mode, phase, note, problem, catching, toggle, stop, settle, reply, wake, hush };
}
