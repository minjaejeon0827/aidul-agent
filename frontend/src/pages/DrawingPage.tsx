import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import {
  ApiError,
  DRAWING_MAX_MB,
  describeError,
  type ApiClient,
  type DialogueTurn,
  type DrawingAction,
  type DrawingSession,
  type Feedback,
} from "../api";
import { PublicReferences } from "../components/PublicReferences";
import { VoiceButtons, VoiceStatus } from "../voice/VoiceBar";
import { quickReplyOf, type VoiceSink } from "../voice/turns";
import { useVoice, type SpokenLine } from "../voice/useVoice";

// 휴대폰으로 찍은 그림(4000~6000px, 3~8MB)도 그대로 올릴 수 있게 12MB. 서버도 같은 한도로 다시 검사합니다.
const MAX_BYTES = DRAWING_MAX_MB * 1024 * 1024;
const ALLOWED = ["image/png", "image/jpeg"];

/** 힌트를 어떻게 줄지 모를 때 보여 주는 질문(언어 촉진). 누르면 입력 칸의 안내가 바뀝니다. */
const HINT_PROMPTS = [
  { ask: "누가 나와?", example: "예: 고래가 나와" },
  { ask: "어디야?", example: "예: 바닷속이야" },
  { ask: "뭐 하고 있어?", example: "예: 쿨쿨 자고 있어" },
];

type Sample = { file: string; title: string };

type Field = "hint" | "answer" | "reply";
const MAX_LINE = 100;

/** 서버가 그림 파일 자체를 받지 않을 때의 상태 코드(인증·횟수 제한·서버 오류는 그림 잘못이 아니라 미리보기를 남김). */
const REJECTED_FILE = new Set([400, 413, 415, 422]);
/** 음성 버튼 두 개가 꺼져 있는(비활성화) 이유. 버튼을 누를 수 없으므로 늘 보여 줍니다. */
export const START_FIRST = '"맞혀 봐!" 버튼 클릭해야 "받아쓰기", "음성 모드 시작" 기능을 사용할 수 있습니다';
const GAME_OVER = "놀이가 끝났어요. 새 그림을 고르고 ‘맞혀 봐!’를 누르면 다시 쓸 수 있어요.";
const NOT_HEARD = "방금 한 말을 잘 못 들었어요. 한 번 더 말하거나 글로 적어 주세요.";
const LATE_WORDS_MS = 2_000;

/** 손가락으로 쓰는 기기(칸에 커서를 두면 화면 키보드가 올라와 그림과 대화를 가림). */
const onTouch = () => typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches;

/** 음성 모드에서 읽을 말: 마지막 아이 말 뒤에 나온 AI 말 전부. */
export function spokenLineOf(session: DrawingSession): SpokenLine {
  const now = markCurrent(session.turns).filter((t) => t.current).map((t) => t.turn.text);
  return { ticket: session.speech_ticket, text: now.join(" ") || session.message };
}

/** 파일이 PNG/JPG 이고 12MB 이하인지 먼저 확인합니다(최종 검증은 서버가 매직 바이트로 다시 합니다). */
export function validateDrawing(file: { type: string; size: number }): string | null {
  if (!ALLOWED.includes(file.type)) return "PNG 또는 JPG 그림만 올릴 수 있어요.";
  if (file.size > MAX_BYTES) return `그림 파일이 너무 커요. ${DRAWING_MAX_MB}MB 이하로 올려 주세요.`;
  if (file.size === 0) return "빈 파일이에요. 다른 그림을 골라 주세요.";
  return null;
}

/** 마지막 아이 말 뒤에 나온 AI 말(= 지금 하는 말)인지 표시합니다. */
export function markCurrent(turns: DialogueTurn[]): { turn: DialogueTurn; current: boolean }[] {
  let lastChild = -1;
  turns.forEach((t, i) => {
    if (t.speaker === "child") lastChild = i;
  });
  return turns.map((turn, i) => ({ turn, current: turn.speaker === "ai" && i > lastChild }));
}

/** '참고'(공공 데이터)에 넘길 단어: 정답 → 이어 준 단서 → 마지막 추측 단서 순, 최대 6개. 서버 안 목록과만 비교해요. */
export function referenceWordsOf(session: DrawingSession | null): string[] {
  if (!session || session.status !== "closed") return [];
  if (session.outcome !== "correct" && session.outcome !== "revealed") return [];
  const last = session.guesses[session.guesses.length - 1];
  const words = [session.answer ?? "", ...session.elements, ...(last?.clues ?? [])].map((w) => w.trim()).filter(Boolean);
  return Array.from(new Set(words)).slice(0, 6);
}

export function DrawingPage({ api, active = true, onUnauthorized }: { api: ApiClient; active?: boolean; onUnauthorized: () => void }) {
  const [file, setFile] = useState<Blob | null>(null);
  const [fileName, setFileName] = useState("drawing.png");
  const [preview, setPreview] = useState<string | null>(null);
  const [session, setSession] = useState<DrawingSession | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);
  const [hintOpen, setHintOpen] = useState(false);
  const [hintPrompt, setHintPrompt] = useState(0);
  const [fields, showFields] = useState<Record<Field, string>>({ hint: "", answer: "", reply: "" });
  const fieldsRef = useRef(fields); // 받아쓴 글은 렌더링을 기다리지 않고 바로 읽고 씀
  const setField = (name: Field, value: string) => {
    fieldsRef.current = { ...fieldsRef.current, [name]: value };
    showFields(fieldsRef.current);
  };
  const { hint, answer, reply } = fields;
  const [picked, setPicked] = useState<Field | null>(null); // 직접 누른 칸(말로 적을 곳)
  const [suggest, setSuggest] = useState<"correct" | "wrong" | null>(null); // "맞았어!"라고 말했을 때 알려 줄 버튼
  const [samples, setSamples] = useState<Sample[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const previewRef = useRef<string | null>(null);

  useEffect(() => {
    let alive = true;
    fetch("/samples/manifest.json")
      .then((r) => (r.ok ? r.json() : []))
      .then((list: Sample[]) => alive && setSamples(Array.isArray(list) ? list : []))
      .catch(() => alive && setSamples([]));
    return () => {
      alive = false;
      if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    };
  }, []);

  function handleError(err: unknown) {
    if (err instanceof ApiError && err.statusCode === 401) onUnauthorized();
    setError(describeError(err));
  }

  function resetInputs() {
    (["hint", "answer", "reply"] as const).forEach((name) => setField(name, ""));
    setPicked(null);
    setSuggest(null);
    setHintOpen(false);
    setHintPrompt(0);
  }

  /** 고른 그림과 미리보기를 지웁니다(‘맞혀 봐!’도 다시 꺼짐). */
  function clearPicture() {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = null;
    setPreview(null);
    setFile(null);
    setFileName("");
  }

  /** 새 그림을 고르면 이전 놀이 기록은 모두 지웁니다(PROJECT 요구사항). */
  function choose(blob: Blob, name: string) {
    const problem = validateDrawing(blob);
    if (problem) {
      setError(problem);
      return;
    }
    // 진행 중인 놀이만 정리(이미 끝난 놀이는 서버에서 정리됨)
    if (session && session.status !== "closed") {
      void api.endDrawing(session.session_id).catch(() => undefined);
    }
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    const url = URL.createObjectURL(blob);
    previewRef.current = url;
    setPreview(url);
    setFile(blob);
    setFileName(name);
    setSession(null);
    setError(null);
    resetInputs();
  }

  function onFile(event: ChangeEvent<HTMLInputElement>) {
    const picked = event.target.files?.[0];
    if (picked) choose(picked, picked.name);
    event.target.value = "";
  }

  async function pickSample(sample: Sample) {
    try {
      const res = await fetch(`/samples/${encodeURIComponent(sample.file)}`);
      if (!res.ok) throw new Error("sample");
      const blob = await res.blob();
      choose(new Blob([blob], { type: "image/png" }), sample.file);
    } catch {
      setError("예시 그림을 불러오지 못했어요.");
    }
  }

  /** 서버 호출 한 번(버튼을 여러 번 눌러도 한 번만). 성공하면 입력 칸을 비웁니다. */
  async function call(run: () => Promise<DrawingSession>) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await voice.settle(); // 말하던 것이 있으면 마지막 글까지 받아 적은 뒤 보냄
      const next = await run();
      setSession(next);
      resetInputs();
      if (next.status === "awaiting_hint") setHintOpen(true);
    } catch (err) {
      if (err === NOT_HEARD) setError(NOT_HEARD);
      else handleError(err);
      voice.reply(null);
    } finally {
      setBusy(false);
    }
  }

  const start = () => {
    if (!file) return;
    void call(async () => {
      try {
        return await api.startDrawing(file, fileName, consent);
      } catch (err) {
        // 서버가 받지 않는 그림(깨짐·형식 속임·너무 큼)은 다시 보내도 같으므로 미리보기를 지움(E2E 3차 N-10)
        if (err instanceof ApiError && REJECTED_FILE.has(err.statusCode)) clearPicture();
        throw err;
      }
    });
  };
  const send = (feedback: Feedback, text?: string) => session && void call(() => api.sendFeedback(session.session_id, feedback, text));

  function toggleHint() {
    setPicked(null); // 힌트 칸을 열면 말한 것은 힌트 칸에
    setSuggest(null);
    setHintOpen((v) => !v);
  }

  /** 칸의 글. 방금 한 말의 글이 아직 오지 않았으면 조금 더 기다립니다. */
  async function wordsIn(name: Field): Promise<string> {
    for (let waited = 0; !fieldsRef.current[name].trim() && waited < LATE_WORDS_MS; waited += 100) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    const words = fieldsRef.current[name].trim();
    if (!words) throw NOT_HEARD;
    return words;
  }

  /** 칸에 글이 있거나, 이 칸에 넣을 말을 하고 있으면 보낼 수 있습니다(말이 끝나자마자 눌러도 됨). */
  const canSend = (name: Field) => fields[name].trim() !== "" || (voice.catching && speakTo === name);

  const submit = (name: Field, run: (id: string, words: string) => Promise<DrawingSession>) => (event: FormEvent) => {
    event.preventDefault();
    if (session && canSend(name)) void call(async () => run(session.session_id, await wordsIn(name)));
  };
  const submitHint = submit("hint", (id, words) => api.sendFeedback(id, "hint", words));
  const submitReveal = submit("answer", (id, words) => api.reveal(id, words));
  const submitReply = submit("reply", (id, words) => api.reflect(id, words, false));

  const status = session?.status;
  const can = (action: DrawingAction) => !!session?.allowed_actions.includes(action);
  const closed = status === "closed";
  const referenceWords = referenceWordsOf(session);
  const turns = session ? (session.turns.length ? session.turns : [{ speaker: "ai" as const, kind: "message", text: session.message }]) : [];
  const prompt = HINT_PROMPTS[hintPrompt] ?? HINT_PROMPTS[0]!;

  // ── 음성: 말한 것을 어느 칸에 적을까 ─────────────────────────
  const hintShown = status === "awaiting_hint" || (status === "guessing" && hintOpen);
  const answerShown = can("reveal") && status !== "reflecting";
  let speakTo: Field | null = null;
  if (status === "reflecting") speakTo = "reply";
  else if (answerShown && (picked === "answer" || !hintShown)) speakTo = "answer";
  else if (hintShown) speakTo = "hint";

  const voice = useVoice({
    api,
    feature: "drawing",
    active,
    endMs: 1500, // 아이는 말하다 오래 쉬므로 어른보다 길게 기다림
    target: (): VoiceSink | null =>
      speakTo && { id: speakTo, read: () => fieldsRef.current[speakTo], write: (value) => setField(speakTo, value), max: MAX_LINE },
    opening: () => (session ? spokenLineOf(session) : null),
    keepListening: true,
    intercept: (text) => {
      const said = status === "guessing" ? quickReplyOf(text) : null;
      setSuggest(said);
      return said !== null;
    },
    onUnauthorized,
  });
  const replyByVoice = voice.reply;
  useEffect(() => {
    replyByVoice(session ? spokenLineOf(session) : null); // 새 답이 화면에 나온 뒤 읽고, 이어서 들음(새 그림이면 쉼)
  }, [session, replyByVoice]);

  // ‘맞혀 봐!’를 누르기 전에는 음성 버튼을 쓸 수 없습니다. 켜 둔 채 새 그림을 고르면 끄고 처음 상태로 돌아갑니다.
  const started = session !== null || busy;
  const stopVoice = voice.stop;
  useEffect(() => {
    if (!started) stopVoice();
  }, [started, stopVoice]);
  const voiceLocked = !started || closed;

  const listening = voice.phase === "listening" || voice.phase === "hearing";
  const heard = (name: Field) => (listening && speakTo === name ? "field field--heard" : "field");
  const typeHere = voice.mode === "off" || !onTouch(); // 말로 할 때는 휴대폰 키보드를 올리지 않음
  /** 지금 말이 적히는 칸이라는 표시(휴대폰에서는 버튼과 상태 줄이 화면 위로 밀려 보이지 않음). */
  const ear = (name: Field) =>
    listening && speakTo === name && (
      <span className="field__ear" data-hearing={voice.phase === "hearing"} aria-hidden="true">
        {voice.phase === "hearing" ? "받아 적는 중" : "듣는 중"}
      </span>
    );
  const LISTENING: Record<Field, string> = {
    hint: answerShown ? "듣고 있어요. 힌트를 말해 줘! 정답을 말하려면 정답 칸을 눌러." : "듣고 있어요. 힌트를 말해 줘!",
    answer: "듣고 있어요. 무엇을 그렸는지 말해 줘! 힌트를 주려면 ‘힌트 줄게’를 눌러.",
    reply: "듣고 있어요. 대답을 말해 줘!",
  };

  return (
    <div className="drawing-layout">
      <div className="sketchbook">
        <div className="sketchbook__binding" aria-hidden="true" />
        <div className="sketchbook__page">
          {preview ? (
            // 정답을 들은 뒤 서버는 그림을 지워요(image_deleted). 이 미리보기는 내 기기 메모리에만 있어요.
            <img className="sketchbook__image" src={preview} alt="아이가 고른 그림 미리보기" />
          ) : (
            <button type="button" className="sketchbook__drop" onClick={() => inputRef.current?.click()}>
              <strong>그림 올리기</strong>
              <span>PNG 또는 JPG, {DRAWING_MAX_MB}MB까지(휴대폰 사진도 괜찮아요)</span>
            </button>
          )}
        </div>
        <div className="sketchbook__tools">
          <input ref={inputRef} type="file" accept="image/png,image/jpeg" className="visually-hidden" onChange={onFile} id="drawing-file" />
          <label htmlFor="drawing-file" className="button">
            {preview ? "다른 그림 고르기" : "내 그림 고르기"}
          </label>
          <button type="button" className="button button--crayon" disabled={!file || busy || !!session} onClick={start}>
            {busy && !session ? "그림 보는 중…" : "맞혀 봐!"}
          </button>
          <VoiceButtons voice={voice} locked={voiceLocked} lockedBy={voice.mode === "off" ? "voice-lock" : undefined} icons />
        </div>
        {voiceLocked && voice.mode === "off" && (
          <p className="voice-lock" id="voice-lock">
            {closed ? GAME_OVER : START_FIRST}
          </p>
        )}
        <VoiceStatus
          voice={voice}
          listeningText={LISTENING[speakTo ?? "answer"]}
          speakingText={speakTo && !voice.note ? "AI 목소리로 읽고 있어요. 다 읽으면 이어서 들을게요." : undefined}
          asleepText={speakTo ? "듣기를 잠깐 쉬고 있어요." : session ? "놀이가 끝나서 듣기를 멈췄어요." : "그림을 보고 있어요. 곧 시작할게요."}
          canWake={speakTo !== null}
        />
        {!session && (
          <label className="consent">
            <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
            <span>
              <strong>보호자 동의(선택)</strong> 아이가 한 말을 이름·연락처는 가리고 서비스 개선에만 써요. 180일 뒤 지워요. 동의하지 않아도 놀이는 똑같아요.
            </span>
          </label>
        )}
      </div>

      <div className="talk">
        <h1 className="page-title">무슨 그림일까?</h1>
        <p className="page-lede">AI가 그림을 보고 세 번까지 맞혀 봐요. 맞았는지는 그린 사람이 정해요. 틀리면 힌트를 주고, 끝나면 그림 이야기를 조금 나눠요.</p>

        {session && (
          <ol className="rounds" aria-label={`${session.max_rounds}번 중 ${session.guesses.length}번 추측`}>
            {Array.from({ length: session.max_rounds }, (_, i) => (
              <li key={i} className={i < session.guesses.length ? "rounds__dot rounds__dot--used" : "rounds__dot"}>
                {i + 1}번째
              </li>
            ))}
          </ol>
        )}

        {session ? (
          <ol className="chat" aria-live="polite" aria-label="그림 놀이 대화">
            {markCurrent(turns).map(({ turn, current }, i) => (
              <li
                key={i}
                className={`chat__line chat__line--${turn.speaker}${current ? " chat__line--now" : ""}`}
                data-kind={turn.kind}
              >
                <span className="visually-hidden">{turn.speaker === "ai" ? "AI: " : "나: "}</span>
                {turn.text}
              </li>
            ))}
          </ol>
        ) : (
          <div className="bubble bubble--idle">
            <p>그림을 고르고 ‘맞혀 봐!’를 눌러 주세요.</p>
          </div>
        )}

        {error && (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        )}

        {status === "guessing" && (
          <div className="answers">
            <button type="button" className={suggest === "correct" ? "button button--yes button--called" : "button button--yes"} disabled={busy || !can("correct")} onClick={() => send("correct")}>
              맞았어
            </button>
            <button type="button" className={suggest === "wrong" ? "button button--no button--called" : "button button--no"} disabled={busy || !can("wrong")} onClick={() => send("wrong")}>
              아니야
            </button>
            <button type="button" className="button" disabled={busy || !can("hint")} onClick={toggleHint} aria-expanded={hintOpen}>
              힌트 줄게
            </button>
          </div>
        )}
        {status === "guessing" && suggest && (
          <p className="called-tip" role="status">
            “{suggest === "correct" ? "맞았어" : "아니야"}”라고 들었어요. 맞으면 {suggest === "correct" ? "‘맞았어’" : "‘아니야’"} 버튼을 눌러 주세요.
          </p>
        )}

        {hintShown && (
          <form className="inline-form inline-form--hint" onSubmit={submitHint}>
            <div className="hint-prompts" role="group" aria-label="힌트 고르는 질문">
              {HINT_PROMPTS.map((p, i) => (
                <button
                  key={p.ask}
                  type="button"
                  className={i === hintPrompt ? "chip chip--on" : "chip"}
                  aria-pressed={i === hintPrompt}
                  onClick={() => setHintPrompt(i)}
                >
                  {p.ask}
                </button>
              ))}
            </div>
            <label className={heard("hint")}>
              <span>{prompt.ask} 하나만 말해 줘도 돼요{ear("hint")}</span>
              <input value={hint} maxLength={MAX_LINE} onChange={(e) => setField("hint", e.target.value)} onFocus={() => setPicked("hint")} placeholder={prompt.example} autoFocus={typeHere} />
            </label>
            <button type="submit" className="button button--ink" disabled={busy || !canSend("hint")}>
              힌트 보내기
            </button>
          </form>
        )}

        {status === "awaiting_hint" && can("retry") && (
          <div className="answers">
            <button type="button" className="button" disabled={busy} onClick={() => send("retry")}>
              힌트 없이 다시 맞혀 봐
            </button>
          </div>
        )}

        {answerShown && (
          <form className={status === "awaiting_reveal" ? "inline-form" : "inline-form inline-form--quiet"} onSubmit={submitReveal}>
            <label className={heard("answer")}>
              <span>{status === "awaiting_reveal" ? "무엇을 그렸는지 알려 줄래?" : "바로 정답을 알려 줘도 돼요"}{ear("answer")}</span>
              <input value={answer} maxLength={MAX_LINE} onChange={(e) => setField("answer", e.target.value)} onFocus={() => setPicked("answer")} placeholder="예: 가족이랑 바닷가에 간 날" />
            </label>
            <button type="submit" className={status === "awaiting_reveal" ? "button button--ink" : "button"} disabled={busy || !canSend("answer")}>
              정답 알려 주기
            </button>
          </form>
        )}

        {status === "reflecting" && (
          <>
            <form className="inline-form" onSubmit={submitReply}>
              <label className={heard("reply")}>
                {/* 질문은 바로 위 대화에 크게 있으니 칸 이름은 짧게(같은 문장을 두 번 보이지 않음) */}
                <span>내 대답(한마디면 충분해요){ear("reply")}</span>
                <input
                  value={reply}
                  maxLength={MAX_LINE}
                  onChange={(e) => setField("reply", e.target.value)}
                  placeholder={session?.question?.includes("기분") ? "예: 신났어" : "예: 꼬리가 제일 좋아"}
                  aria-description={session?.question ?? undefined}
                  autoFocus={typeHere}
                />
              </label>
              <button type="submit" className="button button--ink" disabled={busy || !canSend("reply") || !can("reflect")}>
                대답하기
              </button>
            </form>
            <div className="answers">
              <button type="button" className="button" disabled={busy || !can("skip")} onClick={() => session && void call(() => api.reflect(session.session_id, null, true))}>
                다음에 말할래
              </button>
            </div>
          </>
        )}

        {session && !closed && (
          <button type="button" className="link-button" disabled={busy} onClick={() => void call(() => api.endDrawing(session.session_id))}>
            그만하기
          </button>
        )}

        {closed && (
          <div className="answers">
            <button type="button" className="button button--ink" onClick={() => inputRef.current?.click()}>
              새 그림으로 다시 하기
            </button>
          </div>
        )}

        {session && referenceWords.length > 0 && (
          <PublicReferences
            key={`${session.session_id}-${session.status}`}
            api={api}
            load={() => api.drawingReferences(referenceWords)}
            onUnauthorized={onUnauthorized}
            lede="그림 속 사람이 하는 일을 더 알아보고 싶다면 읽어 봐요."
          />
        )}

        {session && session.guesses.length > 0 && (
          <details className="history">
            <summary>지금까지의 추측</summary>
            <ol>
              {session.guesses.map((g) => (
                <li key={g.round}>
                  {g.guess}
                  {g.hint_used ? " (힌트 받고)" : ""}
                </li>
              ))}
            </ol>
          </details>
        )}

        {samples.length > 0 && (
          <section className="samples" aria-labelledby="samples-title">
            <h2 id="samples-title">예시 그림으로 해 보기</h2>
            <ul>
              {samples.map((s) => (
                <li key={s.file}>
                  <button type="button" onClick={() => void pickSample(s)} aria-label={`${s.title} 고르기`}>
                    <img src={`/samples/${s.file}`} alt="" loading="lazy" />
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}
        {session && !session.image_stored && (
          <p className="privacy">
            {session.image_deleted
              ? "정답을 들은 뒤 그림은 서버에서 바로 지웠어요. 놀이가 끝나면 대화도 지워요."
              : "이 그림은 서버에 저장하지 않고 놀이하는 동안만 잠깐 써요. 놀이가 끝나면 추측 기록도 지워요."}
          </p>
        )}
      </div>
    </div>
  );
}
