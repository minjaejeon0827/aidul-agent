import type { Voice } from "./useVoice";

type Kind = "dictation" | "voice";
const BUTTONS: { kind: Kind; off: string; on: string }[] = [
  { kind: "dictation", off: "받아쓰기", on: "받아쓰기 끄기" },
  { kind: "voice", off: "음성 모드 시작", on: "음성 모드 끄기" },
];

/** 글을 못 읽는 아이도 알아보게: 받아쓰기 = 마이크, 음성 모드 = 소리 물결. */
function KindIcon({ kind }: { kind: Kind }) {
  return (
    <svg className="voice-toggle__icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      {kind === "dictation" ? (
        <path d="M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3Zm-6.5 8a6.5 6.5 0 0 0 13 0M12 17.5V21" />
      ) : (
        <path d="M3 10.5v3M7.5 7.5v9M12 4v16M16.5 7.5v9M21 10.5v3" />
      )}
    </svg>
  );
}

/**
 * 받아쓰기·음성 모드 토글 버튼 두 개. 하나를 켜면 다른 하나는 꺼집니다.
 * locked: 아직 쓸 수 없음(비활성화). 켜져 있는 버튼은 언제든 끌 수 있게 잠그지 않습니다. 이유는 lockedBy 가 가리키는 글이 알려 줍니다.
 */
export function VoiceButtons({ voice, locked = false, lockedBy, icons = false }: {
  voice: Voice;
  locked?: boolean;
  lockedBy?: string;
  icons?: boolean;
}) {
  return (
    <>
      {BUTTONS.map(({ kind, off, on }) => {
        const pressed = voice.mode === kind;
        const disabled = locked && !pressed;
        return (
          <button
            key={kind}
            type="button"
            className="button voice-toggle"
            aria-pressed={pressed}
            disabled={disabled}
            aria-describedby={disabled ? lockedBy : undefined}
            onClick={() => voice.toggle(kind)}
          >
            {icons ? <KindIcon kind={kind} /> : <span className="voice-toggle__dot" aria-hidden="true" />}
            {pressed ? on : off}
          </button>
        );
      })}
    </>
  );
}

/** 지금 무엇을 하는지 한 줄 + 할 수 있는 행동. 꺼져 있고 문제도 없으면 아무것도 보이지 않습니다. */
export function VoiceStatus({ voice, listeningText, speakingText = "AI 목소리로 읽고 있어요.", asleepText, canWake = true }: {
  voice: Voice;
  listeningText: string;
  speakingText?: string;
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
    speaking: speakingText,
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
