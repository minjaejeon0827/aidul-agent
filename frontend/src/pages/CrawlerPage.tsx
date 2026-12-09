import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError,
  describeError,
  type ApiClient,
  type CrawlerDashboard,
  type CrawlerPeriod,
  type CrawlerPost,
  type CrawlerPostDetail,
  type CrawlerPostPage,
  type CrawlerReason,
} from "../api";
import { Donut, Legend, OutcomeBar, OutcomeMark, TrendChart, formatCount, type Series, type Slice } from "../components/CrawlerCharts";

/* 「웹크롤러」 탭 — 데이터 수집 조회.
   위: 기준 날짜(필터 한 줄) → 하루·이번 달·올해 장부(파이 차트) → 최근 12개월 선 그래프
   아래: 수집한 글 게시판. 글을 누르면 오른쪽에 원문 쪽지(논모달 사이드 드로어)가 열리고, 대시보드는 그대로 쓸 수 있어요. */

// 색은 대상(API·사유 묶음)을 따라갑니다 — 순위로 칠하지 않아 필터가 바뀌어도 같은 API 는 같은 색입니다.
// 팔레트는 dataviz 검증기(색각 이상 ΔE·일반 시각 ΔE·명도 범위)를 통과한 순서입니다.
export const API_COLORS: Record<string, string> = {
  openai: "#257de0",
  mediawiki: "#f47230",
  wikidata: "#00b894",
  gutendex: "#f2a600",
};
const API_ORDER = ["openai", "mediawiki", "wikidata", "gutendex"];
const API_SHORT: Record<string, string> = { openai: "OpenAI", mediawiki: "MediaWiki", wikidata: "Wikidata", gutendex: "Gutendex" };

type Family = "network" | "missing" | "judgement";
const FAMILIES: { key: Family; label: string; color: string }[] = [
  { key: "network", label: "연결·서버 문제", color: "#6a4ce2" },
  { key: "missing", label: "찾지 못함·본문 없음", color: "#ee7fac" },
  { key: "judgement", label: "권리·LLM 판단", color: "#008a17" },
];
const REASON_FAMILY: Record<string, Family> = {
  not_found: "missing",
  no_text: "missing",
  duplicate: "missing",
  robots_blocked: "missing",
  rights_unverified: "judgement",
  rights_protected: "judgement",
  not_public_domain_us: "judgement",
  llm_refusal: "judgement",
  llm_invalid: "judgement",
  llm_unavailable: "judgement",
};
const familyOf = (reason: string): Family => REASON_FAMILY[reason] ?? "network";

const PERIOD_NAMES: Record<CrawlerPeriod["key"], string> = { day: "하루", month: "이번 달", year: "올해" };
const LANGUAGE_NAMES: Record<string, string> = { ko: "한국어", en: "영어", zh: "한문" };
const ORIGIN_NAMES: Record<string, string> = { discovered: "자동 발견", curated: "기본 수집처" };

export function todayIn(timeZone = "Asia/Seoul", now = new Date()): string {
  // en-CA 는 YYYY-MM-DD 형식(서버의 CRAWL_TIMEZONE 기본값과 같은 한국 날짜)
  return new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(now);
}

function formatWhen(iso: string | null): string {
  if (!iso) return "";
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
  if (!match) return iso;
  return `${Number(match[2])}월 ${Number(match[3])}일 ${match[4]}:${match[5]}`;
}

function reasonSlices(reasons: CrawlerReason[]): Slice[] {
  return FAMILIES.map((family) => {
    const members = reasons.filter((r) => familyOf(r.reason) === family.key);
    return {
      key: family.key,
      label: family.label,
      color: family.color,
      value: members.reduce((sum, r) => sum + r.count, 0),
      detail: members.map((r) => `${r.label} ${formatCount(r.count)}`).join(", "),
    };
  });
}

function mergeReasons(...lists: CrawlerReason[][]): CrawlerReason[] {
  const map = new Map<string, CrawlerReason>();
  for (const list of lists) {
    for (const r of list) {
      const prev = map.get(r.reason);
      map.set(r.reason, prev ? { ...prev, count: prev.count + r.count } : { ...r });
    }
  }
  return [...map.values()].sort((a, b) => b.count - a.count);
}

type Load<T> = { data: T | null; busy: boolean; error: string | null };

export function CrawlerPage({ api, onUnauthorized }: { api: ApiClient; onUnauthorized: () => void }) {
  const [day, setDay] = useState(() => todayIn());
  const [dash, setDash] = useState<Load<CrawlerDashboard>>({ data: null, busy: true, error: null });
  const [month, setMonth] = useState<number | null>(null);
  const [query, setQuery] = useState({ page: 1, q: "", language: "", origin: "" });
  const [search, setSearch] = useState("");
  const [posts, setPosts] = useState<Load<CrawlerPostPage>>({ data: null, busy: true, error: null });
  const [openId, setOpenId] = useState<number | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);

  const fail = useCallback(
    (err: unknown) => {
      if (err instanceof ApiError && err.statusCode === 401) onUnauthorized();
      return describeError(err);
    },
    [onUnauthorized],
  );

  const loadDashboard = useCallback(
    (date: string) => {
      setDash((prev) => ({ ...prev, busy: true, error: null }));
      api
        .crawlerDashboard(date)
        .then((data) => setDash({ data, busy: false, error: null }))
        .catch((err) => setDash((prev) => ({ ...prev, busy: false, error: fail(err) })));
    },
    [api, fail],
  );

  useEffect(() => loadDashboard(day), [day, loadDashboard]);

  useEffect(() => {
    let alive = true;
    setPosts((prev) => ({ ...prev, busy: true, error: null }));
    api
      .crawlerPosts({ page: query.page, size: 15, q: query.q, language: query.language, origin: query.origin })
      .then((data) => alive && setPosts({ data, busy: false, error: null }))
      .catch((err) => alive && setPosts((prev) => ({ ...prev, busy: false, error: fail(err) })));
    return () => {
      alive = false;
    };
  }, [api, query, fail]);

  function submitSearch(event: FormEvent) {
    event.preventDefault();
    setQuery((q) => ({ ...q, page: 1, q: search.trim() }));
  }

  function openPost(post: CrawlerPost, button: HTMLButtonElement) {
    opener.current = button;
    setOpenId(post.id);
  }

  function closeDrawer() {
    setOpenId(null);
    opener.current?.focus(); // 닫으면 그 글 제목으로 돌아가 이어서 볼 수 있게
  }

  const data = dash.data;
  return (
    <div className={openId !== null ? "crawler-page crawler-page--drawer" : "crawler-page"}>
      <h1 className="page-title">웹크롤러 수집 조회</h1>
      <p className="page-lede">
        밤마다 자동 수집이 새 작품을 찾고(OpenAI·MediaWiki·Wikidata·Gutendex), 위키문헌 페이지를 내려받아 문장 후보를 모아요.
        검색 API를 몇 번 불렀는지, 무엇이 왜 실패했는지, 어떤 글을 모았는지 여기서 확인해요.
      </p>

      <div className="filter-row">
        <label className="filter-row__field">
          <span>기준 날짜</span>
          <input type="date" value={day} max={todayIn()} min="2020-01-01" onChange={(e) => e.target.value && setDay(e.target.value)} />
        </label>
        <button type="button" className="button button--small" onClick={() => setDay(todayIn())} disabled={day === todayIn()}>
          오늘
        </button>
        <button type="button" className="button button--small" onClick={() => loadDashboard(day)} disabled={dash.busy}>
          {dash.busy ? "불러오는 중…" : "새로고침"}
        </button>
        {data && (
          <p className="filter-row__meta">
            {formatWhen(data.generated_at)} 기준, 시간대 {data.timezone}
          </p>
        )}
      </div>

      {dash.error && (
        <p className="notice notice--error" role="alert">
          {dash.error}
        </p>
      )}

      <div className="crawler-board" aria-busy={dash.busy}>
        {data ? (
          <>
            <BoardStrip board={data.board} />
            <div className="ledger">
              {data.periods.map((period) => (
                <PeriodColumn key={period.key} period={period} />
              ))}
            </div>
            <section className="trends" aria-labelledby="trends-title">
              <h2 id="trends-title" className="section-title">
                최근 12개월 <span className="section-title__note">{data.trend.months[0]} ~ {data.trend.months.at(-1)}</span>
              </h2>
              <div className="trends__grid">
                <TrendChart
                  title="검색 API 월별 호출 수"
                  labels={data.trend.labels}
                  months={data.trend.months}
                  series={apiSeries(data)}
                  active={month}
                  onActive={setMonth}
                />
                <TrendChart
                  title="페이지 수집 성공·실패 수"
                  labels={data.trend.labels}
                  months={data.trend.months}
                  series={[
                    { key: "ok", label: "수집 성공", color: "#2e8b66", values: data.trend.collect_success },
                    { key: "fail", label: "수집 실패", color: "#b4232c", values: data.trend.collect_failure },
                  ]}
                  active={month}
                  onActive={setMonth}
                />
              </div>
            </section>
          </>
        ) : (
          !dash.error && <p className="hint">수집 기록을 불러오는 중이에요…</p>
        )}
      </div>

      <section className="posts" aria-labelledby="posts-title">
        <h2 id="posts-title" className="section-title">
          수집한 글{" "}
          {posts.data && <span className="section-title__note">{formatCount(posts.data.total)}편</span>}
        </h2>
        <form className="filter-row" onSubmit={submitSearch} role="search" aria-label="수집한 글 찾기">
          <label className="filter-row__field filter-row__field--grow">
            <span>제목·작가·작품</span>
            <input value={search} maxLength={60} onChange={(e) => setSearch(e.target.value)} placeholder="예: 운수 좋은 날" />
          </label>
          <label className="filter-row__field">
            <span>언어</span>
            <select value={query.language} onChange={(e) => setQuery((q) => ({ ...q, page: 1, language: e.target.value }))}>
              <option value="">전체</option>
              <option value="ko">한국어</option>
              <option value="en">영어</option>
              <option value="zh">한문</option>
            </select>
          </label>
          <label className="filter-row__field">
            <span>출처</span>
            <select value={query.origin} onChange={(e) => setQuery((q) => ({ ...q, page: 1, origin: e.target.value }))}>
              <option value="">전체</option>
              <option value="discovered">자동 발견</option>
              <option value="curated">기본 수집처</option>
            </select>
          </label>
          <button type="submit" className="button button--small">
            찾기
          </button>
        </form>
        {posts.error && (
          <p className="notice notice--error" role="alert">
            {posts.error}
          </p>
        )}
        <PostTable page={posts.data} busy={posts.busy} openId={openId} onOpen={openPost} />
        {posts.data && posts.data.total > posts.data.size && (
          <Pager page={posts.data} onPage={(page) => setQuery((q) => ({ ...q, page }))} />
        )}
      </section>

      {openId !== null && <PostDrawer api={api} id={openId} onClose={closeDrawer} onError={fail} />}
    </div>
  );
}

function apiSeries(data: CrawlerDashboard): Series[] {
  return API_ORDER.map((api) => {
    const found = data.trend.apis.find((s) => s.api === api);
    return { key: api, label: API_SHORT[api] ?? api, color: API_COLORS[api] ?? "#666", values: found?.values ?? data.trend.months.map(() => 0) };
  });
}

function BoardStrip({ board }: { board: CrawlerDashboard["board"] }) {
  const works = board.works;
  return (
    <dl className="board-strip">
      <div>
        <dt>수집 완료 글</dt>
        <dd>{formatCount(board.collected)}</dd>
      </div>
      <div>
        <dt>수집 대기열</dt>
        <dd>{formatCount(board.queued)}</dd>
      </div>
      <div>
        <dt>수집 포기</dt>
        <dd>{formatCount(board.failed)}</dd>
      </div>
      <div>
        <dt>확인한 작품</dt>
        <dd>
          {formatCount(Object.values(works).reduce((a, b) => a + b, 0))}
          <span className="board-strip__note">제외 {formatCount(works.rejected ?? 0)}</span>
        </dd>
      </div>
    </dl>
  );
}

function PeriodColumn({ period }: { period: CrawlerPeriod }) {
  const search = period.search;
  const apiSlices: Slice[] = API_ORDER.map((api) => {
    const row = search.by_api.find((r) => r.api === api);
    return {
      key: api,
      label: API_SHORT[api] ?? api,
      color: API_COLORS[api] ?? "#666",
      value: row?.total ?? 0,
      detail: row ? `성공 ${formatCount(row.success)}, 실패 ${formatCount(row.failure)}${row.skipped ? `, 건너뜀 ${formatCount(row.skipped)}` : ""}` : undefined,
    };
  });
  const reasons = mergeReasons(search.reasons, period.collect.reasons);
  const reasonTotal = reasons.reduce((sum, r) => sum + r.count, 0);
  const skippedNote = search.skipped_reasons.map((r) => `${r.label} ${formatCount(r.count)}`).join(", ");
  const headingId = `period-${period.key}`;
  return (
    <section className="period" aria-labelledby={headingId}>
      <h2 id={headingId} className="period__title">
        {PERIOD_NAMES[period.key]} <span className="period__date">{period.label}</span>
      </h2>

      <div className="period__chart">
        <Donut slices={apiSlices} title={`${period.label} 검색 API 호출`} centerLabel="API 호출" />
        <div className="period__side">
          <p className="period__chart-title">검색 API 유형</p>
          <Legend slices={apiSlices} total={search.total} />
        </div>
      </div>

      <OutcomeBar label="검색 API 결과" success={search.success} failure={search.failure} skipped={search.skipped} />
      {skippedNote && <p className="period__note">건너뜀: {skippedNote}</p>}
      {search.xml_converted > 0 && <p className="period__note">XML 응답 {formatCount(search.xml_converted)}건은 JSON으로 바꿔 읽었어요.</p>}
      <OutcomeBar label="페이지 수집(httpx·BS4·Selenium)" success={period.collect.success} failure={period.collect.failure} />

      <div className="period__chart">
        <Donut slices={reasonSlices(reasons)} title={`${period.label} 실패 사유`} centerLabel="실패" size={112} />
        <div className="period__side">
          <p className="period__chart-title">실패 사유</p>
          {reasonTotal ? <Legend slices={reasonSlices(reasons)} total={reasonTotal} /> : <p className="hint">실패한 호출이 없어요.</p>}
        </div>
      </div>

      <details className="table-view">
        <summary>표로 보기</summary>
        <div className="table-view__scroll">
          <table>
            <caption className="visually-hidden">{period.label} 검색 API·수집 결과</caption>
            <thead>
              <tr>
                <th scope="col">대상</th>
                <th scope="col">호출</th>
                <th scope="col">성공</th>
                <th scope="col">실패</th>
                <th scope="col">건너뜀</th>
              </tr>
            </thead>
            <tbody>
              {API_ORDER.map((api) => {
                const row = search.by_api.find((r) => r.api === api);
                return (
                  <tr key={api}>
                    <th scope="row">{API_SHORT[api]}</th>
                    <td>{formatCount(row?.total ?? 0)}</td>
                    <td>{formatCount(row?.success ?? 0)}</td>
                    <td>{formatCount(row?.failure ?? 0)}</td>
                    <td>{formatCount(row?.skipped ?? 0)}</td>
                  </tr>
                );
              })}
              <tr>
                <th scope="row">페이지 수집</th>
                <td>{formatCount(period.collect.total)}</td>
                <td>{formatCount(period.collect.success)}</td>
                <td>{formatCount(period.collect.failure)}</td>
                <td>-</td>
              </tr>
            </tbody>
          </table>
          {reasons.length > 0 && (
            <table>
              <caption className="visually-hidden">{period.label} 실패 사유</caption>
              <thead>
                <tr>
                  <th scope="col">실패 사유</th>
                  <th scope="col">건수</th>
                </tr>
              </thead>
              <tbody>
                {reasons.map((r) => (
                  <tr key={r.reason}>
                    <th scope="row">{r.label}</th>
                    <td>{formatCount(r.count)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </details>
    </section>
  );
}

function PostTable({
  page,
  busy,
  openId,
  onOpen,
}: {
  page: CrawlerPostPage | null;
  busy: boolean;
  openId: number | null;
  onOpen: (post: CrawlerPost, button: HTMLButtonElement) => void;
}) {
  if (!page) return busy ? <p className="hint">글 목록을 불러오는 중이에요…</p> : null;
  if (!page.items.length) {
    return <p className="empty-note">아직 모은 글이 없어요. 자동 수집이 돌면 여기에 쌓여요(기본 00:00~06:00).</p>;
  }
  return (
    <div className="post-table" aria-busy={busy}>
      <table>
        <thead>
          <tr>
            <th scope="col">글</th>
            <th scope="col">작가</th>
            <th scope="col">언어</th>
            <th scope="col">출처</th>
            <th scope="col" className="num">
              문장
            </th>
            <th scope="col">수집</th>
          </tr>
        </thead>
        <tbody>
          {page.items.map((post) => (
            <tr key={post.id} className={post.id === openId ? "is-open" : undefined}>
              <td>
                <button
                  type="button"
                  className="post-link"
                  aria-expanded={post.id === openId}
                  aria-controls="post-drawer"
                  onClick={(e) => onOpen(post, e.currentTarget)}
                >
                  {post.title}
                </button>
              </td>
              <td data-label="작가">{post.author}</td>
              <td data-label="언어" className="nowrap">
                {LANGUAGE_NAMES[post.language] ?? post.language}
              </td>
              <td data-label="출처" className="nowrap">
                {ORIGIN_NAMES[post.origin] ?? post.origin}
              </td>
              <td data-label="문장" className="num">
                {formatCount(post.candidates)}
              </td>
              <td data-label="수집" className="nowrap">
                {formatWhen(post.collected_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Pager({ page, onPage }: { page: CrawlerPostPage; onPage: (page: number) => void }) {
  const last = Math.max(1, Math.ceil(page.total / page.size));
  return (
    <nav className="pager" aria-label="게시판 쪽 넘기기">
      <button type="button" className="button button--small" disabled={page.page <= 1} onClick={() => onPage(page.page - 1)}>
        이전
      </button>
      <span>
        {page.page} / {last}쪽
      </span>
      <button type="button" className="button button--small" disabled={page.page >= last} onClick={() => onPage(page.page + 1)}>
        다음
      </button>
    </nav>
  );
}

/** 논모달 사이드 드로어: 배경을 막지 않고(포커스 가두기 없음) 오른쪽에 원문을 펼칩니다. Esc·닫기로 닫아요. */
function PostDrawer({
  api,
  id,
  onClose,
  onError,
}: {
  api: ApiClient;
  id: number;
  onClose: () => void;
  onError: (err: unknown) => string;
}) {
  const [state, setState] = useState<Load<CrawlerPostDetail>>({ data: null, busy: true, error: null });
  const heading = useRef<HTMLHeadingElement | null>(null);

  useEffect(() => {
    let alive = true;
    setState({ data: null, busy: true, error: null });
    api
      .crawlerPost(id)
      .then((data) => alive && setState({ data, busy: false, error: null }))
      .catch((err) => alive && setState({ data: null, busy: false, error: onError(err) }));
    return () => {
      alive = false;
    };
  }, [api, id, onError]);

  useEffect(() => {
    heading.current?.focus(); // 열리면 제목을 읽어 주도록(화면 낭독기)
  }, [state.data, state.error]);

  const post = state.data;
  const paragraphs = post ? post.body.split(/\n{2,}/).filter((p) => p.trim()) : [];
  return (
    <aside
      id="post-drawer"
      className="drawer"
      aria-labelledby="drawer-title"
      onKeyDown={(e) => {
        if (e.key === "Escape") onClose();
      }}
    >
      <div className="drawer__head">
        <h2 id="drawer-title" className="drawer__title" tabIndex={-1} ref={heading}>
          {post ? post.title : state.error ? "글을 열지 못했어요" : "원문을 펼치는 중…"}
        </h2>
        <button type="button" className="drawer__close" onClick={onClose} aria-label="원문 닫기">
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" />
          </svg>
        </button>
      </div>
      {state.error && (
        <p className="notice notice--error" role="alert">
          {state.error}
        </p>
      )}
      {post && (
        <div className="drawer__body">
          <dl className="drawer__facts">
            <div>
              <dt>작품</dt>
              <dd>
                {post.work}, {post.author}
                {post.author_death_year ? ` (${post.author_death_year}년 사망)` : ""}
              </dd>
            </div>
            <div>
              <dt>권리</dt>
              <dd>{post.rights || "확인 기록 없음"}</dd>
            </div>
            <div>
              <dt>찾은 경로</dt>
              <dd>
                {post.api_label}
                {post.verified_by ? `, 확인 ${post.verified_by}` : ""}
              </dd>
            </div>
            <div>
              <dt>수집</dt>
              <dd>
                {formatWhen(post.collected_at)}, 문장 {formatCount(post.candidates)}개
                {post.saved !== null ? `(새로 저장 ${formatCount(post.saved)})` : ""}
              </dd>
            </div>
          </dl>
          {(post.url || post.links.length > 0) && (
            <ul className="drawer__links">
              {post.url && (
                <li>
                  <a href={post.url} target="_blank" rel="noopener noreferrer">
                    원문 페이지 열기
                  </a>
                </li>
              )}
              {post.links.map((link) => (
                <li key={link.url}>
                  <a href={link.url} target="_blank" rel="noopener noreferrer">
                    {link.label}
                  </a>
                </li>
              ))}
            </ul>
          )}
          <h3 className="drawer__subtitle">원문</h3>
          <article className="manuscript" lang={post.language}>
            {paragraphs.length ? paragraphs.map((p, i) => <p key={i}>{p}</p>) : <p className="hint">보관한 본문이 없어요.</p>}
          </article>
          {post.body_truncated && post.body_chars !== null && (
            <p className="hint">
              전체 {formatCount(post.body_chars)}자 중 앞부분만 보관했어요(책 전문을 저장하지 않아요). 나머지는 원문 페이지에서 읽어요.
            </p>
          )}
          {post.sentences.length > 0 && (
            <>
              <h3 className="drawer__subtitle">뽑은 문장 후보</h3>
              <ul className="sentences">
                {post.sentences.map((s, i) => (
                  <li key={i} className={`sentence sentence--${s.status}`}>
                    <OutcomeMark kind={s.status === "collected" ? "ok" : "skip"} />
                    <span>
                      {s.text}
                      {s.status !== "collected" && <span className="sentence__why">{s.reason || "제외"}</span>}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </aside>
  );
}
