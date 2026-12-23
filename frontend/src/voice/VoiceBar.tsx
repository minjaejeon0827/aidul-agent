import type { Voice } from "./useVoice";

type Gate = (label: string) => string | null;

/** 받아쓰기·음성 모드 토글 버튼 두 개. 하나를 켜면 다른 하나는 꺼집니다. */
export function VoiceButtons({ voice, gate }: { voice: Voice; gate?: Gate }) {
  const press = (kind: "dictation" | "voice", label: string) => {
    const blocked = voice.mode === kind ? null : gate?.(label);
    if (blocked) voice.warn(blocked);
    else voice.toggle(kind);
  };
  return (
    <>
      <button
        type="button"
        className="button voice-toggle"
        aria-pressed={voice.mode === "dictation"}
        onClick={() => press("dictation", "받아쓰기")}
      >
        <span className="voice-toggle__dot" aria-hidden="true" />
        {voice.mode === "dictation" ? "받아쓰기 끄기" : "받아쓰기"}
      </button>
      <button
        type="button"
        className="button voice-toggle"
        aria-pressed={voice.mode === "voice"}
        onClick={() => press("voice", "음성 모드 시작")}
      >
        <span className="voice-toggle__dot" aria-hidden="true" />
        {voice.mode === "voice" ? "음성 모드 끄기" : "음성 모드 시작"}
      </button>
    </>
  );
}

/** 지금 무엇을 하는지 한 줄 + 할 수 있는 행동. 꺼져 있고 문제도 없으면 아무것도 보이지 않습니다. */
export function VoiceStatus({ voice, listeningText, asleepText, canWake = true }: {
  voice: Voice;
  listeningText: string;
  asleepText: string;
  canWake?: boolean;
}) {
  if (voice.mode === "off") {
    return voice.problem ? (
      <p className="notice notice--warn voice-problem" role="alert">
        {voice.problem}
      </p>
    ) : null;
  }
  const TEXT: Record<Voice["phase"], string> = {
    off: "",
    opening: "마이크를 켜고 있어요. 허용할지 물어보면 ‘허용’을 눌러 주세요.",
    listening: listeningText,
    hearing: "받아 적고 있어요…",
    paused: "잠깐만 기다려 주세요…",
    speaking: "AI 목소리로 읽고 있어요.",
    asleep: asleepText,
  };
  return (
    <div className="voice-status" data-phase={voice.phase}>
      <p className="voice-status__now" role="status">
        <span className="voice-status__light" aria-hidden="true" />
        {TEXT[voice.phase]}
      </p>
      {voice.phase === "speaking" && (
        <button type="button" className="link-button" onClick={voice.hush}>
          그만 듣기
        </button>
      )}
      {voice.phase === "asleep" && canWake && (
        <button type="button" className="link-button" onClick={voice.wake}>
          이어서 말하기
        </button>
      )}
      {voice.problem && (
        <p className="voice-status__note" role="alert">
          {voice.problem}
        </p>
      )}
      {voice.note && <p className="voice-status__note">{voice.note}</p>}
      <p className="voice-status__privacy">
        말소리는 글로 바꾸려고 OpenAI에 보내고, 우리 서버에는 남기지 않아요.
        {voice.mode === "voice" ? " 읽어 주는 목소리는 사람이 아니라 AI예요." : ""}
      </p>
    </div>
  );
}
