import { useEffect, useMemo, useState, type FormEvent } from "react";
import { ApiClient, ApiError, describeError } from "./api";
import { QuotePage } from "./pages/QuotePage";
import { DrawingPage } from "./pages/DrawingPage";
import { IntegrationsPage } from "./pages/IntegrationsPage";
import { CrawlerPage } from "./pages/CrawlerPage";
import { PublicDataPage } from "./pages/PublicDataPage";

type Tab = "quote" | "drawing" | "status" | "crawler" | "openapi";

const TABS: { id: Tab; label: string; caption: string }[] = [
  { id: "quote", label: "오늘의 문장", caption: "고민에 맞는 한 문장" },
  { id: "drawing", label: "무슨 그림일까?", caption: "그리면 AI가 맞혀요" },
  { id: "status", label: "연동 상태", caption: "서버 연결 점검" },
  { id: "crawler", label: "웹크롤러", caption: "데이터 수집 조회" },
  { id: "openapi", label: "공공 데이터", caption: "공공 데이터 수집 조회" },
];
// 운영 정보가 담긴 탭: 서버가 허용한 계정(can_check_integrations)에만 보입니다.
const OPS_TABS: Tab[] = ["status", "crawler", "openapi"];

export function App({ api: injected }: { api?: ApiClient }) {
  const api = useMemo(() => injected ?? new ApiClient(), [injected]);
  const [signedIn, setSignedIn] = useState(api.isAuthenticated);
  const [tab, setTab] = useState<Tab>("quote");
  const [canCheck, setCanCheck] = useState(false);
  const [crawlerSeen, setCrawlerSeen] = useState(false);
  const [openapiSeen, setOpenapiSeen] = useState(false);

  // 「연동 상태」·「웹크롤러」 탭은 서버가 허용한 계정에만 보입니다(운영에서는 OPS_USERNAMES 계정만).
  useEffect(() => {
    if (!signedIn) {
      setCanCheck(false);
      return;
    }
    let alive = true;
    api
      .me()
      .then((me) => {
        if (alive) setCanCheck(Boolean(me?.can_check_integrations));
      })
      .catch(() => {
        if (alive) setCanCheck(false);
      });
    return () => {
      alive = false;
    };
  }, [api, signedIn]);

  if (!signedIn) return <LoginView api={api} onSignedIn={() => setSignedIn(true)} />;

  const tabs = TABS.filter((t) => !OPS_TABS.includes(t.id) || canCheck);
  const current = tabs.some((t) => t.id === tab) ? tab : "quote";
  if (current === "crawler" && !crawlerSeen) setCrawlerSeen(true); // 처음 열 때 불러오고, 그 뒤엔 상태를 유지
  if (current === "openapi" && !openapiSeen) setOpenapiSeen(true);

  return (
    <div className="shell">
      <header className="masthead">
        <a className="wordmark" href="#main" aria-label="아이들 에이전트 본문으로 이동">
          <span className="wordmark__ribbon" aria-hidden="true" />
          아이들 에이전트
        </a>
        <nav className="tabs" role="tablist" aria-label="기능 선택">
          {tabs.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`tab-${t.id}`}
              aria-selected={current === t.id}
              aria-controls={`panel-${t.id}`}
              className={`tab tab--${t.id}`}
              onClick={() => setTab(t.id)}
            >
              <span className="tab__label">{t.label}</span>
              <span className="tab__caption">{t.caption}</span>
            </button>
          ))}
        </nav>
        <button
          type="button"
          className="link-button"
          onClick={() => {
            api.logout();
            setSignedIn(false);
          }}
        >
          로그아웃
        </button>
      </header>
      <main id="main">
        <section id="panel-quote" role="tabpanel" aria-labelledby="tab-quote" hidden={current !== "quote"}>
          <QuotePage api={api} active={current === "quote"} onUnauthorized={() => setSignedIn(false)} />
        </section>
        <section id="panel-drawing" role="tabpanel" aria-labelledby="tab-drawing" hidden={current !== "drawing"}>
          <DrawingPage api={api} active={current === "drawing"} onUnauthorized={() => setSignedIn(false)} />
        </section>
        {canCheck && (
          <section id="panel-status" role="tabpanel" aria-labelledby="tab-status" hidden={current !== "status"}>
            <IntegrationsPage api={api} onUnauthorized={() => setSignedIn(false)} />
          </section>
        )}
        {canCheck && crawlerSeen && (
          <section id="panel-crawler" role="tabpanel" aria-labelledby="tab-crawler" hidden={current !== "crawler"}>
            <CrawlerPage api={api} onUnauthorized={() => setSignedIn(false)} />
          </section>
        )}
        {canCheck && openapiSeen && (
          <section id="panel-openapi" role="tabpanel" aria-labelledby="tab-openapi" hidden={current !== "openapi"}>
            <PublicDataPage api={api} onUnauthorized={() => setSignedIn(false)} />
          </section>
        )}
      </main>
      <footer className="colophon">
        문장은 저작권이 만료된 작품과 속담에서만 골라요. 그림은 서버에 저장하지 않아요.
      </footer>
    </div>
  );
}

/**
 * 로그인 실패 안내. 401 은 아이디·비밀번호, 423(잠김)·403(데모 기간 끝)은 서버가 준 안내를 그대로 보여 줍니다.
 * (일반 화면의 403 "권한이 없어요"와 달리 로그인에서는 이유를 알아야 다시 시도하거나 담당자에게 물어볼 수 있음)
 */
export function loginErrorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.statusCode === 401) return "아이디 또는 비밀번호가 맞지 않아요.";
    if ((err.statusCode === 403 || err.statusCode === 423) && typeof err.detail === "string") return err.detail;
    if (err.statusCode === 429) return "로그인 시도가 많아요. 1분 뒤에 다시 해 주세요.";
  }
  return describeError(err);
}

function LoginView({ api, onSignedIn }: { api: ApiClient; onSignedIn: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.login(username.trim(), password);
      onSignedIn();
    } catch (err) {
      setError(loginErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <form className="login__card" onSubmit={submit} aria-describedby={error ? "login-error" : undefined}>
        <h1 className="login__title">
          <span className="wordmark__ribbon" aria-hidden="true" />
          아이들 에이전트
        </h1>
        <p className="login__lede">상담 기록에 어울리는 한 문장을 찾고, 아이와 그림 맞히기 놀이를 해요.</p>
        <label className="field">
          <span>아이디</span>
          <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required maxLength={40} />
        </label>
        <label className="field">
          <span>비밀번호</span>
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            maxLength={128}
          />
        </label>
        {error && (
          <p id="login-error" className="notice notice--error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="button button--ink" disabled={busy}>
          {busy ? "확인하는 중…" : "로그인"}
        </button>
        {import.meta.env.DEV && <p className="hint">개발 환경 데모 계정: demo, demo1, demo2, demo3 / 0000</p>}
      </form>
    </main>
  );
}
