import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { ApiError, describeError, type ApiClient, type DrawingSession, type Feedback } from "../api";
import { PublicReferences } from "../components/PublicReferences";

const MAX_BYTES = 5 * 1024 * 1024;
const ALLOWED = ["image/png", "image/jpeg"];

type Sample = { file: string; title: string };

/** 파일이 PNG/JPG 이고 5MB 이하인지 먼저 확인합니다(최종 검증은 서버가 매직 바이트로 다시 합니다). */
export function validateDrawing(file: { type: string; size: number }): string | null {
  if (!ALLOWED.includes(file.type)) return "PNG 또는 JPG 그림만 올릴 수 있어요.";
  if (file.size > MAX_BYTES) return "그림 파일이 너무 커요. 5MB 이하로 올려 주세요.";
  if (file.size === 0) return "빈 파일이에요. 다른 그림을 골라 주세요.";
  return null;
}

export function DrawingPage({ api, onUnauthorized }: { api: ApiClient; onUnauthorized: () => void }) {
  const [file, setFile] = useState<Blob | null>(null);
  const [fileName, setFileName] = useState("drawing.png");
  const [preview, setPreview] = useState<string | null>(null);
  const [session, setSession] = useState<DrawingSession | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hintOpen, setHintOpen] = useState(false);
  const [hint, setHint] = useState("");
  const [answer, setAnswer] = useState("");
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

  /** 새 그림을 고르면 이전 놀이 기록은 모두 지웁니다(PROJECT 요구사항). */
  function choose(blob: Blob, name: string) {
    const problem = validateDrawing(blob);
    if (problem) {
      setError(problem);
      return;
    }
    // 진행 중인 놀이만 정리(이미 끝난 놀이는 서버에서 정리됨)
    if (session && (session.status === "guessing" || session.status === "awaiting_reveal")) {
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
    setHint("");
    setAnswer("");
    setHintOpen(false);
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

  async function start() {
    if (!file) return;
    setBusy(true);
    setError(null);
    try {
      setSession(await api.startDrawing(file, fileName));
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function send(feedback: Feedback, hintText?: string) {
    if (!session) return;
    setBusy(true);
    setError(null);
    try {
      setSession(await api.sendFeedback(session.session_id, feedback, hintText));
      setHint("");
      setHintOpen(false);
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function reveal(event: FormEvent) {
    event.preventDefault();
    if (!session || !answer.trim()) return;
    setBusy(true);
    try {
      setSession(await api.reveal(session.session_id, answer.trim()));
    } catch (err) {
      handleError(err);
    } finally {
      setBusy(false);
    }
  }

  async function end() {
    if (!session) return;
    try {
      setSession(await api.endDrawing(session.session_id));
    } catch (err) {
      handleError(err);
    }
  }

  const status = session?.status;
  const playing = status === "guessing";
  const finished = status === "correct" || status === "revealed" || status === "ended";
  const lastGuess = session?.guesses[session.guesses.length - 1];
  // '참고'(공공 데이터): 맞혔으면 그 추측, 정답을 알려 줬으면 그 정답 — 단어는 서버 안 목록과만 비교하고 밖으로 보내지 않아요
  const referenceWords =
    status === "correct" && lastGuess
      ? [lastGuess.guess, ...lastGuess.clues].slice(0, 6)
      : status === "revealed" && answer.trim()
        ? [answer.trim(), ...(lastGuess ? [lastGuess.guess] : [])]
        : [];

  return (
    <div className="drawing-layout">
      <div className="sketchbook">
        <div className="sketchbook__binding" aria-hidden="true" />
        <div className="sketchbook__page">
          {preview ? (
            <img className="sketchbook__image" src={preview} alt="아이가 고른 그림 미리보기" />
          ) : (
            <button type="button" className="sketchbook__drop" onClick={() => inputRef.current?.click()}>
              <strong>그림 올리기</strong>
              <span>PNG 또는 JPG, 5MB까지</span>
            </button>
          )}
        </div>
        <div className="sketchbook__tools">
          <input ref={inputRef} type="file" accept="image/png,image/jpeg" className="visually-hidden" onChange={onFile} id="drawing-file" />
          <label htmlFor="drawing-file" className="button">
            {preview ? "다른 그림 고르기" : "내 그림 고르기"}
          </label>
          <button type="button" className="button button--crayon" disabled={!file || busy || !!session} onClick={() => void start()}>
            {busy && !session ? "그림 보는 중…" : "맞혀 봐!"}
          </button>
        </div>
      </div>

      <div className="talk">
        <h1 className="page-title">무슨 그림일까?</h1>
        <p className="page-lede">AI가 그림을 보고 세 번까지 맞혀 봐요. 맞았는지는 그린 사람이 정해요.</p>

        {session && (
          <ol className="rounds" aria-label={`${session.max_rounds}번 중 ${session.round}번째 추측`}>
            {Array.from({ length: session.max_rounds }, (_, i) => (
              <li key={i} className={i < session.guesses.length ? "rounds__dot rounds__dot--used" : "rounds__dot"}>
                {i + 1}번째
              </li>
            ))}
          </ol>
        )}

        {session ? (
          <div className="bubble" aria-live="polite">
            {lastGuess && status === "guessing" && <p className="bubble__guess">{lastGuess.guess}</p>}
            {!(lastGuess && status === "guessing" && session.message === lastGuess.guess) && (
              <p className={lastGuess && status === "guessing" ? "bubble__note" : "bubble__guess"}>{session.message}</p>
            )}
          </div>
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

        {playing && (
          <div className="answers">
            <button type="button" className="button button--yes" disabled={busy} onClick={() => void send("correct")}>
              맞았어
            </button>
            <button type="button" className="button button--no" disabled={busy} onClick={() => void send("wrong")}>
              아니야
            </button>
            <button type="button" className="button" disabled={busy || !session?.can_hint} onClick={() => setHintOpen((v) => !v)} aria-expanded={hintOpen}>
              힌트 줄게
            </button>
          </div>
        )}

        {playing && hintOpen && (
          <form
            className="inline-form"
            onSubmit={(e) => {
              e.preventDefault();
              if (hint.trim()) void send("hint", hint.trim());
            }}
          >
            <label className="field">
              <span>어떤 힌트를 줄까요?</span>
              <input value={hint} maxLength={100} onChange={(e) => setHint(e.target.value)} placeholder="예: 바다에서 놀았어" autoFocus />
            </label>
            <button type="submit" className="button button--ink" disabled={busy || !hint.trim()}>
              힌트 보내기
            </button>
          </form>
        )}

        {(status === "awaiting_reveal" || playing) && session && (
          <form className="inline-form inline-form--quiet" onSubmit={reveal}>
            <label className="field">
              <span>{status === "awaiting_reveal" ? "무엇을 그렸는지 알려 줄래?" : "바로 정답을 알려 줘도 돼요"}</span>
              <input value={answer} maxLength={100} onChange={(e) => setAnswer(e.target.value)} placeholder="예: 가족이랑 바닷가에 간 날" />
            </label>
            <button type="submit" className="button" disabled={busy || !answer.trim()}>
              정답 알려 주기
            </button>
          </form>
        )}

        {session && !finished && (
          <button type="button" className="link-button" onClick={() => void end()}>
            그만하기
          </button>
        )}

        {finished && (
          <div className="answers">
            <button type="button" className="button button--ink" onClick={() => inputRef.current?.click()}>
              새 그림으로 다시 하기
            </button>
          </div>
        )}

        {finished && session && referenceWords.length > 0 && (
          <PublicReferences
            key={`${session.session_id}-${status}`}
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
        {session && !session.image_stored && <p className="privacy">이 그림은 서버에 저장되지 않았어요. 놀이가 끝나면 추측 기록도 지워져요.</p>}
      </div>
    </div>
  );
}
