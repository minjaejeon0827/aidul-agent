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
  type CrawlerSources,
} from "../api";
import { Donut, Legend, OutcomeBar, OutcomeMark, TrendChart, formatCount, type Series, type Slice } from "../components/CrawlerCharts";
import { CRAWLER_DATA_USES, DATA_USE_NAMES, DataUseCell } from "../components/DataUseCell";

/* 「웹크롤러」 탭 — 데이터 수집 조회.
   위: 기준 날짜(필터 한 줄) → 하루·이번 달·올해 장부(파이 차트) → 최근 12개월 선 그래프
   아래: 수집한 글 게시판. 글을 누르면 오른쪽에 원문 쪽지(논모달 사이드 드로어)가 열리고, 대시보드는 그대로 쓸 수 있어요. */

// 색은 대상(API 묶음·사유 묶음)을 따라갑니다 — 순위로 칠하지 않아 필터가 바뀌어도 같은 묶음은 같은 색입니다.
// 검색 API 가 10종이 넘어 종류마다 다른 색으로는 구분할 수 없으므로(색각 이상·인접색 기준), dataviz 검증기를 통과한
// 4색 그대로 '묶음'을 칠하고, 묶음 안 API 별 건수는 범례 아랫줄과 '표로 보기'에 모두(0건 포함) 적습니다.
export const API_COLORS: Record<string, string> = {
  llm: "#257de0",
  wiki: "#f47230",
  catalog: "#00b894",
  public: "#f2a600",
};
const GROUP_ORDER = ["llm", "wiki", "catalog", "public"];
const GROUP_SHORT: Record<string, string> = {
  llm: "OpenAI",
  wiki: "위키미디어",
  catalog: "도서·저작권 목록",
  public: "공공 연설 Open API·출처 확인",
};
export const API_ORDER = [
  "openai",
  "openai_search",
  "openai_judge",
  "mediawiki",
  "wikidata",
  "wikiquote",
  "gutendex",
  "nl_isbn",
  "copyright_expired",
  "assembly_guest",
  "mofa_speech",
  "assembly_inaugural",
  "assembly_policy",
  "page_check",
];
export const API_SHORT: Record<string, string> = {
  openai: "OpenAI 작품 추천",
  openai_search: "OpenAI 웹 검색",
  openai_judge: "OpenAI 후보 문장 선별",
  mediawiki: "MediaWiki(위키문헌)",
  wikidata: "Wikidata",
  wikiquote: "Wikiquote",
  gutendex: "Gutendex",
  nl_isbn: "14 국립중앙도서관 ISBN",
  copyright_expired: "8 공유(만료)저작물",
  assembly_guest: "15 국회 외빈연설 회의록",
  mofa_speech: "16 외교부 연설문",
  assembly_inaugural: "17 국회 대통령취임연설 회의록",
  assembly_policy: "18 국회 대통령시정연설 회의록",
  page_check: "출처 페이지 확인",
};
const API_GROUP: Record<string, string> = {
  openai: "llm",
  openai_search: "llm",
  openai_judge: "llm",
  mediawiki: "wiki",
  wikidata: "wiki",
  wikiquote: "wiki",
  gutendex: "catalog",
  nl_isbn: "catalog",
  copyright_expired: "catalog",
  assembly_guest: "public",
  mofa_speech: "public",
  assembly_inaugural: "public",
  assembly_policy: "public",
  page_check: "public",
};
const TYPE_NAMES: Record<string, string> = {
  literature: "문학 작품",
  speech: "연설",
  interview: "인터뷰",
  publisher_intro: "출판사·작가 공식 소개",
  institution_record: "기관 기록",
};
const USAGE_NAMES: Record<string, string> = {
  public_domain: "퍼블릭 도메인",
  licensed: "이용허락 표시 있음",
  political_speech: "공개 정치 연설",
  needs_review: "확인 필요",
};
const SERVABLE = new Set(["public_domain", "licensed", "political_speech"]);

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
  url_unverified: "missing",
  rights_unverified: "judgement",
  domain_pending: "judgement",
  domain_blocked: "judgement",
  pii_detected: "judgement",
  not_original: "judgement",
  misattributed: "judgement",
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
  const [query, setQuery] = useState({ page: 1, q: "", language: "", origin: "", source_type: "", usage: "", usage_type: "" });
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
      .crawlerPosts({
        page: query.page,
        size: 15,
        q: query.q,
        language: query.language,
        origin: query.origin,
        source_type: query.source_type,
        usage: query.usage,
        usage_type: query.usage_type,
      })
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
        밤마다 자동 수집이 새 출처를 찾고(문학 작품·공식 연설 Open API·OpenAI 웹 검색), 승인된 도메인의 페이지만 내려받아 문장
        후보를 모아요. 검색 API를 몇 번 불렀는지, 무엇이 왜 실패했는지, 어떤 글을 어떤 이용 확인 상태로 모았는지 여기서 확인해요.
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
            <BoardStrip board={data.board} sources={data.sources ?? null} curation={data.curation ?? null} />
            {data.sources && <SourceTable sources={data.sources} />}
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
                  title="검색 API 묶음별 월 호출 수"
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
              <ApiMonthTable data={data} />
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
          <label className="filter-row__field">
            <span>출처 유형</span>
            <select value={query.source_type} onChange={(e) => setQuery((q) => ({ ...q, page: 1, source_type: e.target.value }))}>
              <option value="">전체</option>
              {Object.entries(TYPE_NAMES).map(([key, name]) => (
                <option key={key} value={key}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="filter-row__field">
            <span>이용 확인 상태</span>
            <select value={query.usage} onChange={(e) => setQuery((q) => ({ ...q, page: 1, usage: e.target.value }))}>
              <option value="">전체</option>
              {Object.entries(USAGE_NAMES).map(([key, name]) => (
                <option key={key} value={key}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label className="filter-row__field">
            <span>데이터 활용</span>
            <select value={query.usage_type} onChange={(e) => setQuery((q) => ({ ...q, page: 1, usage_type: e.target.value }))}>
              <option value="">전체</option>
              {CRAWLER_DATA_USES.map((key) => (
                <option key={key} value={key}>
                  {DATA_USE_NAMES[key]}
                </option>
              ))}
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
        <PostTable
          page={posts.data}
          busy={posts.busy}
          openId={openId}
          onOpen={openPost}
          filtered={Boolean(query.q || query.language || query.origin || query.source_type || query.usage || query.usage_type)}
        />
        {posts.data && posts.data.total > posts.data.size && (
          <Pager page={posts.data} onPage={(page) => setQuery((q) => ({ ...q, page }))} />
        )}
      </section>

      {openId !== null && <PostDrawer api={api} id={openId} onClose={closeDrawer} onError={fail} />}
    </div>
  );
}

function apiSeries(data: CrawlerDashboard): Series[] {
  const zeros = () => data.trend.months.map(() => 0);
  return GROUP_ORDER.map((group) => {
    const found = data.trend.groups?.find((s) => s.api === group);
    // 예전 응답(묶음 없음)도 그릴 수 있게 API 별 줄을 묶음으로 더함
    const values =
      found?.values ??
      data.trend.apis
        .filter((s) => (API_GROUP[s.api] ?? "public") === group)
        .reduce((acc, s) => acc.map((v, i) => v + (s.values[i] ?? 0)), zeros());
    return { key: group, label: GROUP_SHORT[group] ?? group, color: API_COLORS[group] ?? "#666", values };
  });
}

/** 최근 12개월 API 별 월 호출 수 표(선 그래프는 묶음 4줄, 표는 모든 종류 — 14~18 도 0건이면 0). 제목의 숫자는 실제 줄 수(E2E 3차 N-08). */
function ApiMonthTable({ data }: { data: CrawlerDashboard }) {
  const rows = API_ORDER.map((api) => ({
    api,
    values: data.trend.apis.find((s) => s.api === api)?.values ?? data.trend.months.map(() => 0),
  }));
  return (
    <details className="table-view table-view--wide">
      <summary>검색 API {rows.length}종 월별 호출 수 표로 보기</summary>
      <div className="table-view__scroll">
        <table>
          <caption className="visually-hidden">최근 12개월 검색 API 별 월 호출 수</caption>
          <thead>
            <tr>
              <th scope="col">검색 API</th>
              {data.trend.labels.map((label) => (
                <th scope="col" key={label}>
                  {label}
                </th>
              ))}
              <th scope="col">합계</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.api}>
                <th scope="row">{API_SHORT[row.api] ?? row.api}</th>
                {row.values.map((v, i) => (
                  <td key={i}>{formatCount(v)}</td>
                ))}
                <td>{formatCount(row.values.reduce((a, b) => a + b, 0))}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

/** 출처 유형 × 이용 확인 상태(페이지 수). '확인 필요'는 수집·검토까지만, 서비스에는 내보내지 않아요. */
function SourceTable({ sources }: { sources: CrawlerSources }) {
  const usages = Object.keys(USAGE_NAMES);
  const cell = (type: string, usage: string) =>
    sources.matrix.filter((m) => m.type === type && m.usage === usage).reduce((sum, m) => sum + m.pages, 0);
  return (
    <section className="source-sheet" aria-labelledby="source-sheet-title">
      <h2 id="source-sheet-title" className="section-title">
        출처 유형·이용 확인 상태 <span className="section-title__note">페이지 수(수집 완료 + 대기열 + 실패)</span>
      </h2>
      <div className="table-view__scroll">
        <table className="source-table">
          <thead>
            <tr>
              <th scope="col">출처 유형</th>
              {usages.map((u) => (
                <th scope="col" key={u}>
                  {USAGE_NAMES[u]}
                  <span className="source-table__note">{SERVABLE.has(u) ? "서비스 가능" : "서비스 금지 · 검토만"}</span>
                </th>
              ))}
              <th scope="col">합계</th>
              <th scope="col">후보 문장</th>
            </tr>
          </thead>
          <tbody>
            {sources.by_type.map((t) => (
              <tr key={t.type}>
                <th scope="row">{TYPE_NAMES[t.type] ?? t.label}</th>
                {usages.map((u) => {
                  const n = cell(t.type, u);
                  return (
                    <td key={u} className={n ? undefined : "is-zero"}>
                      {formatCount(n)}
                    </td>
                  );
                })}
                <td>{formatCount(t.pages)}</td>
                <td>{formatCount(t.candidates)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <th scope="row">합계</th>
              {usages.map((u) => (
                <td key={u}>{formatCount(sources.by_usage.find((x) => x.usage === u)?.pages ?? 0)}</td>
              ))}
              <td>{formatCount(sources.by_type.reduce((sum, t) => sum + t.pages, 0))}</td>
              <td>{formatCount(sources.by_type.reduce((sum, t) => sum + t.candidates, 0))}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      <p className="source-sheet__note">
        후보 문장 중 서비스에 쓸 수 있는 출처의 문장 {formatCount(sources.servable_candidates)}건 · 확인 필요(검토만){" "}
        {formatCount(sources.review_candidates)}건. 승인 대기 도메인의 출처 {formatCount(sources.held)}건은 담당자가 도메인을
        승인하기 전까지 수집하지 않아요.
      </p>
    </section>
  );
}

function BoardStrip({
  board,
  sources,
  curation,
}: {
  board: CrawlerDashboard["board"];
  sources: CrawlerSources | null;
  curation?: CrawlerDashboard["curation"];
}) {
  const works = board.works;
  return (
    <dl className="board-strip">
      <div>
        <dt>수집 완료 글</dt>
        <dd>
          {formatCount(board.collected)}
          {(board.empty ?? 0) > 0 && <span className="board-strip__note">문장 0개 {formatCount(board.empty ?? 0)}(본문 없음·전부 제외)</span>}
        </dd>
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
        <dt>확인한 작품·출처</dt>
        <dd>
          {formatCount(Object.values(works).reduce((a, b) => a + b, 0))}
          <span className="board-strip__note">제외 {formatCount(works.rejected ?? 0)}</span>
        </dd>
      </div>
      {sources && (
        <div>
          <dt>승인 대기 도메인</dt>
          <dd>
            {formatCount(sources.domains.pending ?? 0)}
            <span className="board-strip__note">승인 {formatCount(sources.domains.approved ?? 0)}</span>
          </dd>
        </div>
      )}
      {curation && (
        <div>
          <dt>오늘의 문장 추천 후보</dt>
          <dd>
            {formatCount(curation.pool)}
            <span className="board-strip__note">
              사람 검토 대기 {formatCount(curation.stages.promoted ?? 0)} · 답으로 쓰인 글 {formatCount(curation.answered_pages)} · 선별 전 문장{" "}
              {formatCount(curation.pending)}
            </span>
          </dd>
        </div>
      )}
    </dl>
  );
}

function PeriodColumn({ period }: { period: CrawlerPeriod }) {
  const search = period.search;
  const apiRow = (api: string) => search.by_api.find((r) => r.api === api);
  const apiSlices: Slice[] = GROUP_ORDER.map((group) => {
    const members = API_ORDER.filter((api) => API_GROUP[api] === group);
    const value = members.reduce((sum, api) => sum + (apiRow(api)?.total ?? 0), 0);
    return {
      key: group,
      label: GROUP_SHORT[group] ?? group,
      color: API_COLORS[group] ?? "#666",
      value,
      // 묶음 안의 API 별 호출 수(0건 포함) — 14~18 Open API 도 여기서 이름으로 보임
      detail: members.map((api) => `${API_SHORT[api] ?? api} ${formatCount(apiRow(api)?.total ?? 0)}`).join(" · "),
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
      <OutcomeBar label="페이지 수집(httpx·BS4·Selenium·PDF·Open API)" success={period.collect.success} failure={period.collect.failure} />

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
                const row = apiRow(api);
                return (
                  <tr key={api}>
                    <th scope="row">{API_SHORT[api] ?? api}</th>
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
  filtered = false,
}: {
  page: CrawlerPostPage | null;
  busy: boolean;
  openId: number | null;
  onOpen: (post: CrawlerPost, button: HTMLButtonElement) => void;
  /** 검색어·고르기가 있는지(E2E 2차 F-11: 검색 결과 없음과 아직 모은 글 없음을 구분) */
  filtered?: boolean;
}) {
  if (!page) return busy ? <p className="hint">글 목록을 불러오는 중이에요…</p> : null;
  if (!page.items.length) {
    if (filtered) return <p className="empty-note">검색 결과가 없어요. 검색어나 고른 조건을 바꿔 보세요.</p>;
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
            <th scope="col">유형·이용 상태</th>
            <th scope="col">데이터 활용</th>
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
              <td data-label="유형">
                {TYPE_NAMES[post.source_type ?? "literature"] ?? post.source_type}
                <UsageBadge usage={post.usage_status ?? "public_domain"} />
              </td>
              <td data-label="데이터 활용">
                <DataUseCell codes={post.usage_type} labels={post.usage_labels} />
              </td>
              <td data-label="문장" className="num">
                {formatCount(post.candidates)}
                {post.candidates === 0 && (
                  // E2E 2차 F-05: 문장 0개인 글이 '수집 완료'로만 보였음 — 왜 0개인지 함께
                  <span className="board-strip__note">{post.body_chars ? "전부 제외" : "본문 없음"}</span>
                )}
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

/** 이용 확인 상태 표: 글자로 상태를 쓰고(색만으로 구분하지 않음), 확인 필요는 '서비스 금지'를 함께 적어요. */
function UsageBadge({ usage }: { usage: string }) {
  const servable = SERVABLE.has(usage);
  return (
    <span className={servable ? "usage-badge" : "usage-badge usage-badge--review"}>
      {USAGE_NAMES[usage] ?? usage}
      {!servable && " · 서비스 금지"}
    </span>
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
              <dt>출처 유형</dt>
              <dd>
                {post.source_type_label ?? TYPE_NAMES[post.source_type ?? "literature"]}
                {post.organization ? `, ${post.organization}` : ""}
                {post.published_on ? `, ${post.published_on}` : ""}
              </dd>
            </div>
            <div>
              <dt>이용 상태</dt>
              <dd>
                <UsageBadge usage={post.usage_status ?? "public_domain"} />
                {post.servable === false ? " 수집·검토까지만 하고 서비스에는 내보내지 않아요." : " 서비스 후보로 검토할 수 있어요."}
              </dd>
            </div>
            <div>
              <dt>데이터 활용</dt>
              <dd>
                <DataUseCell codes={post.usage_type} labels={post.usage_labels} />
                {post.curation?.quotes?.length ? (
                  <span className="data-use__note">추천 후보로 쓰는 문장 {post.curation.quotes.join(", ")}</span>
                ) : null}
              </dd>
            </div>
            <div>
              <dt>권리</dt>
              <dd>{post.rights || "확인 기록 없음"}</dd>
            </div>
            <div>
              <dt>원출처</dt>
              <dd>
                {post.primary_score != null ? `원출처 점수 ${post.primary_score}점` : "점수 없음"}
                {post.domain ? `, ${post.domain}` : ""}
                {post.translation_label ? `, ${post.translation_label}` : ""}
              </dd>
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
          <h3 className="drawer__subtitle">{post.collect_mode === "minimal" ? "원문 발췌(최소 수집)" : "원문"}</h3>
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
