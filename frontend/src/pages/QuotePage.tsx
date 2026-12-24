import { useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError,
  describeError,
  type ApiClient,
  type RecommendResponse,
  type ReportPreview,
  type TopicCode,
} from "../api";
import { EXAMPLES, MESSAGE_LABEL, TOPIC_LABEL, TOPICS, TRANSLATION_LABEL } from "../labels";
import { SafetyPanel } from "../components/SafetyPanel";
import { PublicReferences } from "../components/PublicReferences";
import { VoiceButtons, VoiceStatus } from "../voice/VoiceBar";
import { useVoice } from "../voice/useVoice";

type CardState =
  | { phase: "idle" }
  | { phase: "working"; message: string; progress: number }
  | { phase: "done"; url: string }
  | { phase: "failed"; message: string };

const MAX_RECENT = 30;
const MAX_SUMMARY = 1000;
/** '이 문장을 고른 이유' 말투 이름(원문 문장은 바꾸지 않아요 — 이유 글만 말투가 달라요). */
const TONE_LABEL: Record<"playful" | "calm", string> = { playful: "발랄", calm: "차분" };

export function QuotePage({ api, active = true, onUnauthorized }: { api: ApiClient; active?: boolean; onUnauthorized: () => void }) {
  const [summary, showSummary] = useState("");
  const summaryRef = useRef(""); // 받아쓴 글은 렌더링을 기다리지 않고 바로 읽고 씀
  const [topics, setTopics] = useState<TopicCode[]>([]);
  const exampleRef = useRef<string | null>(null); // 예시를 눌러 주제가 켜졌을 때의 예시 글
  const setSummary = (value: string) => {
    summaryRef.current = value;
    showSummary(value);
    if (exampleRef.current !== null && value !== exampleRef.current) {
      exampleRef.current = null;
      setTopics([]); // 새 글을 쓰기 시작하면 예시가 켠 주제는 끔(직접 고른 주제는 남김)
    }
  };
  const [recentIds, setRecentIds] = useState<string[]>([]);
  const [result, setResult] = useState<RecommendResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [report, setReport] = useState<ReportPreview | null>(null);
  const [card, setCard] = useState<CardState>({ phase: "idle" });
  const cardUrlRef = useRef<string | null>(null);
  const pollRef = useRef<number | null>(null);
  const voice = useVoice({
    api,
    feature: "quote",
    active,
    endMs: 1200,
    target: () => ({ id: "summary", read: () => summaryRef.current, write: setSummary, max: MAX_SUMMARY }),
    keepListening: false,
    onUnauthorized,
  });

  useEffect(
    () => () => {
      if (cardUrlRef.current) URL.revokeObjectURL(cardUrlRef.current);
      if (pollRef.current) window.clearTimeout(pollRef.current);
    },
    [],
  );

  function handleError(err: unknown) {
    if (err instanceof ApiError && err.statusCode === 401) onUnauthorized();
    setError(describeError(err));
  }

  function resetArtifacts() {
    setReport(null);
    if (pollRef.current) window.clearTimeout(pollRef.current);
    if (cardUrlRef.current) URL.revokeObjectURL(cardUrlRef.current);
    cardUrlRef.current = null;
    setCard({ phase: "idle" });
  }

  /**
   * 문장을 추천받습니다.
   * @param recent 이번에 본 문장 ID(반복 방지)
   * @param another '다른 문장 보기'로 눌렀는지. E2E 2차 F-08: 이때 결과가 없으면 보던 카드를 지우지 않고 안내만 보여 줍니다.
   */
  async function recommend(recent: string[], another = false) {
    if (busy) return;
    setBusy(true);
    await voice.settle(); // 말하던 것이 있으면 마지막 글까지 받아 적은 뒤 추천
    const text = summaryRef.current.trim();
    if (text.length < 2) {
      setBusy(false);
      setError("고민이나 대화 내용을 두 글자 이상 적어 주세요.");
      voice.reply(null);
      return;
    }
    if (text.length > MAX_SUMMARY) {
      setBusy(false);
      setError(`${MAX_SUMMARY.toLocaleString("ko-KR")}자까지 쓸 수 있어요. 지금 ${text.length.toLocaleString("ko-KR")}자라 조금 줄여 주세요.`);
      voice.reply(null);
      return;
    }
    setError(null);
    setNotice(null);
    try {
      const res = await api.recommend({ summary: text, recent_quote_ids: recent, topic_tags: topics.length ? topics : undefined });
      if (another && res.status === "no_result" && !res.safety_notice && result?.status === "ok" && result.quote) {
        setNotice("지금은 새 문장을 더 찾지 못했어요. 보던 문장은 그대로 둘게요. 잠시 뒤에 다시 눌러 보세요.");
        voice.reply(null);
        return;
      }
      resetArtifacts();
      setResult(res);
      voice.reply({ ticket: res.speech_ticket, text: res.reason ?? "" }); // 음성 모드면 '고른 이유'만 읽음(인용문 제외)
      if (res.quote) {
        const id = res.quote.quote_id;
        setRecentIds((prev) => [id, ...prev.filter((x) => x !== id)].slice(0, MAX_RECENT));
      }
    } catch (err) {
      handleError(err);
      voice.reply(null);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void recommend(recentIds);
  }

  async function attachReport() {
    if (!result?.recommendation_id) return;
    setError(null);
    try {
      setReport(await api.createReport(result.recommendation_id));
    } catch (err) {
      handleError(err);
    }
  }

  async function makeCard() {
    if (!result?.recommendation_id) return;
    setError(null);
    try {
      const job = await api.requestCard(result.recommendation_id);
      setCard({ phase: "working", message: job.message, progress: 5 });
      const poll = async () => {
        try {
          const status = await api.jobStatus(job.job_id);
          if (status.status === "done" && status.download_url) {
            const blob = await api.download(status.download_url);
            const url = URL.createObjectURL(blob);
            cardUrlRef.current = url;
            setCard({ phase: "done", url });
          } else if (status.status === "failed") {
            setCard({ phase: "failed", message: "카드를 만들지 못했어요. 다시 눌러 주세요." });
          } else {
            setCard({ phase: "working", message: "카드를 만드는 중이에요…", progress: status.progress });
            pollRef.current = window.setTimeout(() => void poll(), 700);
          }
        } catch (err) {
          setCard({ phase: "failed", message: describeError(err) });
        }
      };
      pollRef.current = window.setTimeout(() => void poll(), 400);
    } catch (err) {
      handleError(err);
    }
  }

  function toggleTopic(code: TopicCode) {
    exampleRef.current = null; // 직접 고른 주제는 글을 고쳐도 남김
    setTopics((prev) => (prev.includes(code) ? prev.filter((t) => t !== code) : [...prev, code]));
  }

  return (
    <div className="quote-layout">
      <form className="desk" onSubmit={submit} aria-busy={busy}>
        <h1 className="page-title">오늘의 문장</h1>
        <p className="page-lede">
          상담하며 나눈 이야기를 짧게 적으면, 등록된 문장 가운데 지금 마음에 맞는 한 문장을 골라 드려요. 문장을 새로 지어내지 않아요.
        </p>

        <label className="field" htmlFor="summary">
          <span>어떤 이야기를 나눴나요?</span>
        </label>
        <textarea
          id="summary"
          className="notebook"
          rows={6}
          maxLength={MAX_SUMMARY}
          value={summary}
          placeholder="예: 시험을 열심히 준비했는데 결과가 기대보다 낮아서 실망했다고 함."
          onChange={(e) => setSummary(e.target.value)}
        />
        <div className="field-meta">
          <span>이름·연락처는 적지 않아도 돼요. 적더라도 서버가 가린 뒤 처리해요.</span>
          <span aria-live="polite">{summary.length}/{MAX_SUMMARY}</span>
        </div>

        <fieldset className="chips">
          <legend>주제를 알고 있다면 골라 주세요(선택)</legend>
          {TOPICS.map((t) => (
            <label key={t.code} className={`chip ${topics.includes(t.code) ? "chip--on" : ""}`}>
              <input type="checkbox" checked={topics.includes(t.code)} onChange={() => toggleTopic(t.code)} />
              {t.label}
            </label>
          ))}
        </fieldset>

        <div className="actions">
          <button type="submit" className="button button--ink" disabled={busy}>
            {busy ? "문장을 고르는 중…" : "문장 추천받기"}
          </button>
          <VoiceButtons voice={voice} />
        </div>
        <VoiceStatus
          voice={voice}
          listeningText="듣고 있어요. 이야기를 말하면 위 칸에 적혀요. 다 말했으면 ‘문장 추천받기’를 눌러 주세요."
          asleepText="듣기를 잠깐 쉬고 있어요."
        />

        <details className="examples">
          <summary>예시 상황으로 해 보기</summary>
          <ul>
            {EXAMPLES.map((ex) => (
              <li key={ex.title}>
                <button
                  type="button"
                  className="example"
                  onClick={() => {
                    exampleRef.current = null;
                    setSummary(ex.summary);
                    setTopics(ex.topics ?? []);
                    exampleRef.current = ex.topics?.length ? ex.summary : null;
                  }}
                >
                  <strong>{ex.title}</strong>
                  <span>{ex.summary}</span>
                </button>
              </li>
            ))}
          </ul>
        </details>
      </form>

      <div className="result" aria-live="polite">
        {error && (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="notice notice--info" role="status">
            {notice}
          </p>
        )}
        {!result && !error && <EmptyBookmark />}
        {result && <ResultView result={result} />}
        {result?.recommendation_id && result.status !== "blocked" && (
          <PublicReferences
            key={result.recommendation_id}
            api={api}
            load={() => api.recommendationReferences(result.recommendation_id as string)}
            onUnauthorized={onUnauthorized}
            lede="추천 문장과 함께 보면 좋은 공공 데이터예요. 고민 내용은 공공 기관에 보내지 않아요."
          />
        )}
        {result?.status === "ok" && result.quote && (
          <div className="result-actions">
            <button type="button" className="button" disabled={busy} onClick={() => void recommend(recentIds, true)}>
              다른 문장 보기
            </button>
            <button type="button" className="button" disabled={card.phase === "working"} onClick={() => void makeCard()}>
              카드 이미지 만들기
            </button>
            <button type="button" className="button" onClick={() => void attachReport()}>
              리포트에 담기
            </button>
          </div>
        )}
        {card.phase === "working" && (
          <div className="progress" role="status">
            <span>{card.message}</span>
            <progress max={100} value={card.progress} />
          </div>
        )}
        {card.phase === "failed" && <p className="notice notice--error">{card.message}</p>}
        {card.phase === "done" && (
          <figure className="card-preview">
            <img src={card.url} alt="추천 문장 카드 이미지" />
            <figcaption>
              <a className="button button--ink" href={card.url} download={`today-quote-${result?.quote?.quote_id ?? "card"}.png`}>
                카드 내려받기
              </a>
            </figcaption>
          </figure>
        )}
        {report && (
          <aside className="report">
            <h2>{report.title}</h2>
            <p>
              리포트에는 방금 고른 문장({report.recommendation.quote?.quote_id})이 그대로 담겨요. 리포트를 다시 열어도 새로 추천하지 않아요.
            </p>
            <p className="report__meta">리포트 번호 {report.report_id}</p>
          </aside>
        )}
        {recentIds.length > 0 && <p className="recent">이번에 본 문장: {recentIds.join(", ")}</p>}
      </div>
    </div>
  );
}

function EmptyBookmark() {
  return (
    <div className="bookmark-empty">
      <p>추천된 문장이 여기에 꽂혀요.</p>
    </div>
  );
}

function ResultView({ result }: { result: RecommendResponse }) {
  if (result.status === "blocked") {
    return (
      <div className="notice notice--warn" role="alert">
        <strong>이 요청은 처리할 수 없어요.</strong>
        <p>고민 내용을 다시 적어 주세요. 규칙을 바꾸거나 숨겨진 지시를 넣는 문장은 받지 않아요.</p>
      </div>
    );
  }
  if (result.status === "no_result" || !result.quote) {
    return (
      <div className="no-result">
        {result.safety_notice ? <SafetyPanel notice={result.safety_notice} /> : null}
        {!result.safety_notice && (
          <div className="bookmark-empty">
            <p>
              지금 이야기에 꼭 맞는 문장을 찾지 못했어요.
              <br />
              고민이나 기분을 조금 더 적어 주면 다시 찾아볼게요.
            </p>
            {result.reason?.includes("1388") && (
              <p>
                많이 힘든 날이면 청소년상담전화 <a href="tel:1388">1388</a>에 바로 이야기해도 돼요.
              </p>
            )}
          </div>
        )}
      </div>
    );
  }
  const q = result.quote;
  const translation = TRANSLATION_LABEL[q.translation_type] ?? q.translation_type;
  return (
    <article className="bookmark" aria-labelledby="quote-text">
      <div className="bookmark__paper">
      <blockquote id="quote-text" className="bookmark__quote">
        {q.text.split("\n").map((line, i) => (
          <span key={i}>
            {line}
            <br />
          </span>
        ))}
      </blockquote>
      <p className="bookmark__byline">
        {q.author}, 『{q.work_title}』
      </p>
      <dl className="bookmark__facts">
        <div>
          <dt>출처</dt>
          <dd>{q.source_url ? <a href={q.source_url} target="_blank" rel="noopener noreferrer">{q.source}</a> : q.source}</dd>
        </div>
        <div>
          <dt>표기</dt>
          <dd>{q.translator && q.translator.startsWith(translation) ? q.translator : `${translation}${q.translator ? ` (${q.translator})` : ""}`}</dd>
        </div>
        <div>
          <dt>문구 ID</dt>
          <dd>{q.quote_id}</dd>
        </div>
      </dl>
      {q.original_text && (
        <p className="bookmark__original">
          {q.original_text}
        </p>
      )}
      <div className="bookmark__reason">
        <h2>이 문장을 고른 이유</h2>
        <p>{result.reason}</p>
        {(result.matched_topics.length > 0 || result.matched_messages.length > 0) && (
          <ul className="tags" aria-label="연결된 태그">
            {result.matched_topics.map((t) => (
              <li key={t}>{TOPIC_LABEL[t] ?? t}</li>
            ))}
            {result.matched_messages.map((m) => (
              <li key={m} className="tags__message">
                {MESSAGE_LABEL[m] ?? m}
              </li>
            ))}
          </ul>
        )}
      </div>
      <p className="bookmark__engine">
        {result.reused ? "저장된 결과를 다시 보여 줬어요. " : ""}
        처리 엔진 {result.engine.llm === "offline-rules" ? "오프라인 규칙" : result.engine.llm}, 응답 {result.latency_ms}ms
        {result.reason_tone ? `, 고른 이유 말투 ${TONE_LABEL[result.reason_tone]}` : ""}
      </p>
      </div>
    </article>
  );
}
