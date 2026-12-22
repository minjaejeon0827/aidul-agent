import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError,
  describeError,
  type ApiClient,
  type PublicDashboard,
  type PublicItem,
  type PublicItemDetail,
  type PublicItemPage,
  type PublicPeriod,
  type PublicReason,
} from "../api";
import { Donut, Legend, OutcomeBar, TrendChart, formatCount, type Series, type Slice } from "../components/CrawlerCharts";
import { DATA_USE_NAMES, DataUseCell, PUBLIC_DATA_USES } from "../components/DataUseCell";
import { todayIn } from "./CrawlerPage";

/* 「공공 데이터」 탭 — 공공 데이터 수집 조회.
   위: 기준 날짜(필터 한 줄) → 저장 현황 줄 → 하루·이번 달·올해 장부(원그래프) → 최근 12개월 선그래프 → 18종 표
   아래: 저장된 항목 게시판. 항목을 누르면 오른쪽에 원본 쪽지(논모달 사이드 드로어)가 열리고, 대시보드는 그대로 쓸 수 있어요.
   색은 대상(API 묶음·사유 묶음)을 따라갑니다. 18종을 18색으로 칠하면 서로 구분되지 않아(색각 이상 기준) 웹크롤러 탭에서
   검증한 4색으로 '묶음'을 칠하고, 묶음 안 18종의 건수는 범례 아랫줄과 '표로 보기'에 모두(0건 포함) 적습니다. */

export const GROUP_COLORS: Record<string, string> = {
  youth: "#257de0",
  life: "#f47230",
  books: "#00b894",
  speech: "#f2a600",
};
const GROUP_ORDER = ["youth", "life", "books", "speech"];
const GROUP_SHORT: Record<string, string> = {
  youth: "청소년·아동 통계·상담",
  life: "진로·생활법령",
  books: "저작권·도서",
  speech: "국회·외교부 연설",
};
/** 18종 짧은 이름(번호 = 사용자 Open API 목록 번호). 화면 '출처'에는 서버가 주는 정식 서비스 이름을 씁니다. */
export const SOURCE_SHORT: Record<string, string> = {
  kosis_list: "1 KOSIS 통계목록",
  kcps_survey: "2 아동패널 설문",
  kececp_stats: "3 영유아패널 통계",
  youth_mental: "4 청소년 정신건강 상담현황",
  youth_goal: "5 청소년 학업·진로 상담현황",
  youth_center: "6 청소년상담복지센터",
  youth1388: "7 청소년1388 이용현황",
  copyright_expired: "8 공유(만료)저작물",
  careernet: "9 커리어넷 직업정보",
  law_search: "10 국가법령정보",
  easylaw_search: "11 생활법령 검색",
  lifelaw_qna: "12 생활법령 백문백답",
  lifelaw_info: "13 생활법령 분류검색",
  nl_isbn: "14 국립중앙도서관 ISBN",
  assembly_guest: "15 국회 외빈연설 회의록",
  mofa_speech: "16 외교부 연설문",
  assembly_inaugural: "17 국회 대통령취임연설 회의록",
  assembly_policy: "18 국회 대통령시정연설 회의록",
};
const FAMILIES: { key: string; label: string; color: string }[] = [
  { key: "network", label: "연결·서버", color: "#6a4ce2" },
  { key: "access", label: "인증·한도", color: "#ee7fac" },
  { key: "request", label: "요청·응답 형식", color: "#008a17" },
];
const PERIOD_NAMES: Record<PublicPeriod["key"], string> = { day: "하루", month: "이번 달", year: "올해" };
const CALLER_SHORT: Record<string, string> = {
  integration: "연동 점검",
  proxy: "Open API 프록시",
  agent: "AI 에이전트(MCP)",
  reference: "화면 '참고'",
  crawler: "웹크롤러",
  warmup: "예열 명령",
};

function formatWhen(iso: string | null): string {
  if (!iso) return "";
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso);
  if (!match) return iso;
  return `${Number(match[2])}월 ${Number(match[3])}일 ${match[4]}:${match[5]}`;
}

function shortName(source: string): string {
  return SOURCE_SHORT[source] ?? source;
}

function reasonSlices(reasons: PublicReason[]): Slice[] {
  return FAMILIES.map((family) => {
    const members = reasons.filter((r) => r.family === family.key);
    return {
      key: family.key,
      label: family.label,
      color: family.color,
      value: members.reduce((sum, r) => sum + r.count, 0),
      detail: members.map((r) => `${r.label} ${formatCount(r.count)}`).join(", "),
    };
  });
}

type Load<T> = { data: T | null; busy: boolean; error: string | null };

export function PublicDataPage({ api, onUnauthorized }: { api: ApiClient; onUnauthorized: () => void }) {
  const [day, setDay] = useState(() => todayIn());
  const [dash, setDash] = useState<Load<PublicDashboard>>({ data: null, busy: true, error: null });
  const [month, setMonth] = useState<number | null>(null);
  const [query, setQuery] = useState({ page: 1, q: "", group: "", source: "", usage_type: "" });
  const [search, setSearch] = useState("");
  const [items, setItems] = useState<Load<PublicItemPage>>({ data: null, busy: true, error: null });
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
        .publicDataDashboard(date)
        .then((data) => setDash({ data, busy: false, error: null }))
        .catch((err) => setDash((prev) => ({ ...prev, busy: false, error: fail(err) })));
    },
    [api, fail],
  );

  useEffect(() => loadDashboard(day), [day, loadDashboard]);

  useEffect(() => {
    let alive = true;
    setItems((prev) => ({ ...prev, busy: true, error: null }));
    api
      .publicDataItems({
        page: query.page,
        size: 15,
        q: query.q,
        group: query.group,
        source: query.source,
        usage_type: query.usage_type,
      })
      .then((data) => alive && setItems({ data, busy: false, error: null }))
      .catch((err) => alive && setItems((prev) => ({ ...prev, busy: false, error: fail(err) })));
    return () => {
      alive = false;
    };
  }, [api, query, fail]);

  function submitSearch(event: FormEvent) {
    event.preventDefault();
    setQuery((q) => ({ ...q, page: 1, q: search.trim() }));
  }

  function openItem(item: PublicItem, button: HTMLButtonElement) {
    opener.current = button;
    setOpenId(item.id);
  }

  function closeDrawer() {
    setOpenId(null);
    opener.current?.focus();
  }

  const data = dash.data;
  const sourceOptions = Object.keys(SOURCE_SHORT).filter(
    (s) => !query.group || data?.catalog.find((c) => c.source === s)?.group === query.group,
  );
  return (
    <div className={openId !== null ? "crawler-page crawler-page--drawer" : "crawler-page"}>
      <h1 className="page-title">공공 데이터 수집 조회</h1>
      <p className="page-lede">
        공공 Open API 18종을 언제, 어디서(연동 점검·프록시·AI 에이전트·화면 &lsquo;참고&rsquo;·웹크롤러) 몇 번 불렀는지, 무엇이 왜
        실패했는지 봐요. 받은 응답은 항목마다 중복인지 먼저 확인하고 새 항목과 바뀐 항목만 저장해요.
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
            <StorageStrip data={data} />
            <div className="ledger">
              {data.periods.map((period) => (
                <PeriodColumn key={period.key} period={period} />
              ))}
            </div>
            <section className="trends" aria-labelledby="pd-trends-title">
              <h2 id="pd-trends-title" className="section-title">
                최근 12개월 <span className="section-title__note">{data.trend.months[0]} ~ {data.trend.months.at(-1)}</span>
              </h2>
              <div className="trends__grid">
                <TrendChart
                  title="API 묶음별 월 호출 수"
                  labels={data.trend.labels}
                  months={data.trend.months}
                  series={groupSeries(data)}
                  active={month}
                  onActive={setMonth}
                />
                <TrendChart
                  title="호출 결과(성공·실패·건너뜀) 월별 수"
                  labels={data.trend.labels}
                  months={data.trend.months}
                  series={[
                    { key: "ok", label: "성공", color: "#2e8b66", values: data.trend.success },
                    { key: "fail", label: "실패", color: "#b4232c", values: data.trend.failure },
                    { key: "skip", label: "건너뜀", color: "#8a8f98", values: data.trend.skipped },
                  ]}
                  active={month}
                  onActive={setMonth}
                />
              </div>
              <SourceMonthTable data={data} />
            </section>
            <CatalogTable data={data} />
          </>
        ) : (
          !dash.error && <p className="hint">공공 데이터 기록을 불러오는 중이에요…</p>
        )}
      </div>

      <section className="posts" aria-labelledby="pd-items-title">
        <h2 id="pd-items-title" className="section-title">
          저장한 공공 데이터{" "}
          {items.data && <span className="section-title__note">{formatCount(items.data.total)}건(중복 제외)</span>}
        </h2>
        <form className="filter-row" onSubmit={submitSearch} role="search" aria-label="저장한 공공 데이터 찾기">
          <label className="filter-row__field filter-row__field--grow">
            <span>제목·요약</span>
            <input value={search} maxLength={60} onChange={(e) => setSearch(e.target.value)} placeholder="예: 소방관" />
          </label>
          <label className="filter-row__field">
            <span>API 묶음</span>
            <select value={query.group} onChange={(e) => setQuery((q) => ({ ...q, page: 1, group: e.target.value, source: "" }))}>
              <option value="">전체</option>
              {GROUP_ORDER.map((g) => (
                <option key={g} value={g}>
                  {GROUP_SHORT[g]}
                </option>
              ))}
            </select>
          </label>
          <label className="filter-row__field">
            <span>API 종류</span>
            <select value={query.source} onChange={(e) => setQuery((q) => ({ ...q, page: 1, source: e.target.value }))}>
              <option value="">전체</option>
              {sourceOptions.map((s) => (
                <option key={s} value={s}>
                  {shortName(s)}
                </option>
              ))}
            </select>
          </label>
          <label className="filter-row__field">
            <span>데이터 활용</span>
            <select value={query.usage_type} onChange={(e) => setQuery((q) => ({ ...q, page: 1, usage_type: e.target.value }))}>
              <option value="">전체</option>
              {PUBLIC_DATA_USES.map((key) => (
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
        {items.error && (
          <p className="notice notice--error" role="alert">
            {items.error}
          </p>
        )}
        <ItemTable
          page={items.data}
          busy={items.busy}
          openId={openId}
          onOpen={openItem}
          filtered={Boolean(query.q || query.group || query.source || query.usage_type)}
        />
        {items.data && items.data.total > items.data.size && (
          <Pager page={items.data} onPage={(page) => setQuery((q) => ({ ...q, page }))} />
        )}
      </section>

      {openId !== null && <ItemDrawer api={api} id={openId} onClose={closeDrawer} onError={fail} />}
    </div>
  );
}

function groupSeries(data: PublicDashboard): Series[] {
  return GROUP_ORDER.map((group) => ({
    key: group,
    label: GROUP_SHORT[group] ?? group,
    color: GROUP_COLORS[group] ?? "#666",
    values: data.trend.groups.find((s) => s.key === group)?.values ?? data.trend.months.map(() => 0),
  }));
}

function StorageStrip({ data }: { data: PublicDashboard }) {
  const today = data.periods[0];
  return (
    <dl className="board-strip">
      <div>
        <dt>저장한 항목</dt>
        <dd>{formatCount(data.storage.items)}</dd>
      </div>
      <div>
        <dt>중복이라 저장 안 함</dt>
        <dd>{formatCount(data.storage.duplicates_skipped)}</dd>
      </div>
      <div>
        <dt>내용이 바뀐 항목</dt>
        <dd>{formatCount(data.storage.changed)}</dd>
      </div>
      <div>
        <dt>{today?.label ?? "오늘"} 호출</dt>
        <dd>
          {formatCount(today?.total ?? 0)}
          <span className="board-strip__note">새 항목 {formatCount(today?.new_items ?? 0)}</span>
        </dd>
      </div>
      <div>
        <dt>지난 데이터로 대신</dt>
        <dd>
          {formatCount(today?.stale ?? 0)}
          <span className="board-strip__note">기관 장애·상한</span>
        </dd>
      </div>
    </dl>
  );
}

function PeriodColumn({ period }: { period: PublicPeriod }) {
  const apiSlices: Slice[] = GROUP_ORDER.map((group) => {
    const found = period.groups.find((g) => g.group === group);
    return {
      key: group,
      label: GROUP_SHORT[group] ?? group,
      color: GROUP_COLORS[group] ?? "#666",
      value: found?.total ?? 0,
      detail: (found?.sources ?? []).map((s) => `${shortName(s.source)} ${formatCount(s.total)}`).join(" · "),
    };
  });
  const reasonTotal = period.reasons.reduce((sum, r) => sum + r.count, 0);
  const skippedNote = period.skipped_reasons.map((r) => `${r.label} ${formatCount(r.count)}`).join(", ");
  // E2E 2차 F-07: 받은 항목의 행방(연동 점검 시험 응답·상담글 종류는 저장하지 않음 — 호출 경로별로 보여 줌)
  const unstoredNote = period.callers
    .filter((c) => (c.unstored ?? 0) > 0)
    .map((c) => `${c.label} ${formatCount(c.unstored ?? 0)}`)
    .join(", ");
  const headingId = `pd-period-${period.key}`;
  return (
    <section className="period" aria-labelledby={headingId}>
      <h2 id={headingId} className="period__title">
        {PERIOD_NAMES[period.key]} <span className="period__date">{period.label}</span>
      </h2>

      <div className="period__chart">
        <Donut slices={apiSlices} title={`${period.label} Open API 호출`} centerLabel="API 호출" />
        <div className="period__side">
          <p className="period__chart-title">API 유형</p>
          <Legend slices={apiSlices} total={period.total} />
        </div>
      </div>

      <OutcomeBar label="호출 결과" success={period.success} failure={period.failure} skipped={period.skipped} />
      {skippedNote && <p className="period__note">건너뜀: {skippedNote}</p>}
      {period.xml_converted > 0 && <p className="period__note">XML 응답 {formatCount(period.xml_converted)}건은 JSON으로 바꿔 저장했어요.</p>}
      <p className="period__note">
        받은 항목 {formatCount(period.items)} · 새로 저장 {formatCount(period.new_items)} · 바뀜 {formatCount(period.changed_items)} · 중복이라
        저장 안 함 {formatCount(period.dup_items)} · 저장 대상 아님 {formatCount(period.unstored_items ?? 0)}
        {unstoredNote ? ` (${unstoredNote})` : ""}
      </p>

      <div className="period__chart">
        <Donut slices={reasonSlices(period.reasons)} title={`${period.label} 실패 사유`} centerLabel="실패" size={112} />
        <div className="period__side">
          <p className="period__chart-title">실패 사유</p>
          {reasonTotal ? <Legend slices={reasonSlices(period.reasons)} total={reasonTotal} /> : <p className="hint">실패한 호출이 없어요.</p>}
        </div>
      </div>

      <details className="table-view">
        <summary>표로 보기</summary>
        <div className="table-view__scroll">
          <table>
            <caption className="visually-hidden">{period.label} Open API 18종 호출 결과</caption>
            <thead>
              <tr>
                <th scope="col">Open API</th>
                <th scope="col">호출</th>
                <th scope="col">성공</th>
                <th scope="col">실패</th>
                <th scope="col">건너뜀</th>
                <th scope="col">새 항목</th>
              </tr>
            </thead>
            <tbody>
              {period.sources.map((row) => (
                <tr key={row.source}>
                  <th scope="row">{shortName(row.source)}</th>
                  <td>{formatCount(row.total)}</td>
                  <td>{formatCount(row.success)}</td>
                  <td>{formatCount(row.failure)}</td>
                  <td>{formatCount(row.skipped)}</td>
                  <td>{formatCount(row.new_items)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <table>
            <caption className="visually-hidden">{period.label} 호출 경로</caption>
            <thead>
              <tr>
                <th scope="col">호출 경로</th>
                <th scope="col">성공</th>
                <th scope="col">실패</th>
                <th scope="col">건너뜀</th>
              </tr>
            </thead>
            <tbody>
              {period.callers.map((c) => (
                <tr key={c.caller}>
                  <th scope="row">{CALLER_SHORT[c.caller] ?? c.label}</th>
                  <td>{formatCount(c.success)}</td>
                  <td>{formatCount(c.failure)}</td>
                  <td>{formatCount(c.skipped)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {period.reasons.length > 0 && (
            <table>
              <caption className="visually-hidden">{period.label} 실패 사유</caption>
              <thead>
                <tr>
                  <th scope="col">실패 사유</th>
                  <th scope="col">건수</th>
                </tr>
              </thead>
              <tbody>
                {period.reasons.map((r) => (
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

/** 최근 12개월 18종 월별 호출 수 표(선그래프는 묶음 4줄, 표는 18종 모두 — 0건도 0). */
function SourceMonthTable({ data }: { data: PublicDashboard }) {
  const rows = [...data.trend.sources].sort((a, b) => (a.number ?? 99) - (b.number ?? 99));
  return (
    <details className="table-view table-view--wide">
      <summary>Open API 18종 월별 호출 수와 새로 저장한 항목 표로 보기</summary>
      <div className="table-view__scroll">
        <table>
          <caption className="visually-hidden">최근 12개월 Open API 별 월 호출 수</caption>
          <thead>
            <tr>
              <th scope="col">Open API</th>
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
              <tr key={row.key}>
                <th scope="row">{shortName(row.key)}</th>
                {row.values.map((v, i) => (
                  <td key={i}>{formatCount(v)}</td>
                ))}
                <td>{formatCount(row.values.reduce((a, b) => a + b, 0))}</td>
              </tr>
            ))}
            <tr>
              <th scope="row">새로 저장한 항목</th>
              {data.trend.new_items.map((v, i) => (
                <td key={i}>{formatCount(v)}</td>
              ))}
              <td>{formatCount(data.trend.new_items.reduce((a, b) => a + b, 0))}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
  );
}

/** 18종 목록: 정식 서비스 이름·기관·쓰는 곳·키·오늘 호출/하루 상한·저장 항목. */
function CatalogTable({ data }: { data: PublicDashboard }) {
  return (
    <section className="source-sheet" aria-labelledby="pd-catalog-title">
      <h2 id="pd-catalog-title" className="section-title">
        Open API 18종 <span className="section-title__note">쓰는 곳·오늘 호출·저장 항목</span>
      </h2>
      <div className="table-view__scroll">
        <table className="source-table catalog-table">
          <thead>
            <tr>
              <th scope="col">번호</th>
              <th scope="col">서비스 이름</th>
              <th scope="col">쓰는 곳</th>
              <th scope="col">인증키</th>
              <th scope="col" className="num">
                오늘 호출 / 상한
              </th>
              <th scope="col" className="num">
                저장 항목
              </th>
            </tr>
          </thead>
          <tbody>
            {data.catalog.map((row) => {
              const quota = data.quota.find((q) => q.source === row.source);
              const stored = data.storage.sources.find((s) => s.source === row.source);
              return (
                <tr key={row.source}>
                  <td className="num">{row.number}</td>
                  <th scope="row">
                    <span className="legend__key" style={{ background: GROUP_COLORS[row.group] }} aria-hidden="true" />
                    {row.service}
                    <span className="source-table__note">{row.provider}</span>
                  </th>
                  <td>{row.usage}</td>
                  <td className="nowrap">{row.configured === null ? "-" : row.configured ? "설정됨" : "없음"}</td>
                  <td className="num nowrap">
                    {formatCount(quota?.used ?? 0)} / {quota?.limit ? formatCount(quota.limit) : "없음"}
                  </td>
                  <td className="num">{formatCount(stored?.items ?? 0)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function ItemTable({
  page,
  busy,
  openId,
  onOpen,
  filtered = false,
}: {
  page: PublicItemPage | null;
  busy: boolean;
  openId: number | null;
  onOpen: (item: PublicItem, button: HTMLButtonElement) => void;
  /** 검색어·고르기가 있는지(E2E 2차 F-11: 검색 결과 없음과 데이터 없음을 구분) */
  filtered?: boolean;
}) {
  if (!page) return busy ? <p className="hint">항목을 불러오는 중이에요…</p> : null;
  if (!page.items.length) {
    if (filtered) return <p className="empty-note">검색 결과가 없어요. 검색어나 고른 조건을 바꿔 보세요.</p>;
    return <p className="empty-note">아직 저장한 공공 데이터가 없어요. 화면 &lsquo;참고&rsquo;·프록시·웹크롤러가 Open API 를 부르면 여기에 쌓여요.</p>;
  }
  return (
    <div className="post-table" aria-busy={busy}>
      <table>
        <thead>
          <tr>
            {/* 2026-12-20: 「웹크롤러」 게시판과 같은 이름 — 글(title) · 데이터 활용(usage_type) · 수집(collected_at) */}
            <th scope="col">글</th>
            <th scope="col">서비스 이름</th>
            <th scope="col">데이터 활용</th>
            <th scope="col" className="num">
              받은 횟수
            </th>
            <th scope="col">수집</th>
          </tr>
        </thead>
        <tbody>
          {page.items.map((item) => (
            <tr key={item.id} className={item.id === openId ? "is-open" : undefined}>
              <td>
                <button
                  type="button"
                  className="post-link"
                  aria-expanded={item.id === openId}
                  aria-controls="pd-drawer"
                  onClick={(e) => onOpen(item, e.currentTarget)}
                >
                  {item.title}
                </button>
                {item.subtitle && <span className="post-sub">{item.subtitle}</span>}
              </td>
              <td data-label="서비스 이름">
                <span className="legend__key" style={{ background: GROUP_COLORS[item.group ?? ""] ?? "#999" }} aria-hidden="true" />
                {shortName(item.source)}
              </td>
              <td data-label="데이터 활용">
                <DataUseCell
                  codes={item.usage_type}
                  labels={item.usage_labels}
                  empty={CALLER_SHORT[item.first_caller] ?? item.first_caller}
                />
              </td>
              <td data-label="받은 횟수" className="num nowrap">
                {formatCount(item.seen_count)}번{item.change_count ? `, 바뀜 ${formatCount(item.change_count)}` : ""}
              </td>
              <td data-label="수집" className="nowrap">
                {formatWhen(item.collected_at ?? item.first_seen)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Pager({ page, onPage }: { page: PublicItemPage; onPage: (page: number) => void }) {
  const last = Math.max(1, Math.ceil(page.total / page.size));
  return (
    <nav className="pager" aria-label="공공 데이터 게시판 쪽 넘기기">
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

/** 논모달 사이드 드로어: 배경을 막지 않고(포커스 가두기 없음) 오른쪽에 원본을 펼칩니다. Esc·닫기로 닫아요. */
function ItemDrawer({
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
  const [state, setState] = useState<Load<PublicItemDetail>>({ data: null, busy: true, error: null });
  const heading = useRef<HTMLHeadingElement | null>(null);

  useEffect(() => {
    let alive = true;
    setState({ data: null, busy: true, error: null });
    api
      .publicDataItem(id)
      .then((data) => alive && setState({ data, busy: false, error: null }))
      .catch((err) => alive && setState({ data: null, busy: false, error: onError(err) }));
    return () => {
      alive = false;
    };
  }, [api, id, onError]);

  useEffect(() => {
    heading.current?.focus();
  }, [state.data, state.error]);

  const item = state.data;
  return (
    <aside
      id="pd-drawer"
      className="drawer"
      aria-labelledby="pd-drawer-title"
      onKeyDown={(e) => {
        if (e.key === "Escape") onClose();
      }}
    >
      <div className="drawer__head">
        <h2 id="pd-drawer-title" className="drawer__title" tabIndex={-1} ref={heading}>
          {item ? item.title : state.error ? "항목을 열지 못했어요" : "원본을 펼치는 중…"}
        </h2>
        <button type="button" className="drawer__close" onClick={onClose} aria-label="원본 닫기">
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
      {item && (
        <div className="drawer__body">
          <dl className="drawer__facts">
            <div>
              <dt>출처</dt>
              <dd>
                {item.service}, {item.provider} (Open API {item.number}번)
              </dd>
            </div>
            <div>
              <dt>쓰는 곳</dt>
              <dd>{item.usage}</dd>
            </div>
            <div>
              <dt>데이터 활용</dt>
              <dd>
                <DataUseCell codes={item.usage_type} labels={item.usage_labels} />
                {item.usage_detail?.length ? (
                  <span className="data-use__note">
                    {item.usage_detail
                      .map((u) => `${u.label} ${formatCount(u.count)}번(마지막 ${formatWhen(u.last_used)})`)
                      .join(" · ")}
                  </span>
                ) : null}
              </dd>
            </div>
            <div>
              <dt>이용 조건</dt>
              <dd>{item.license_note || "기관 이용 조건 확인 필요"}</dd>
            </div>
            <div>
              <dt>중복 기준</dt>
              <dd>
                {item.dataset} · {item.item_key.startsWith("h:") ? "내용 해시" : `기관 키 ${item.item_key}`}
              </dd>
            </div>
            <div>
              <dt>처음 받음</dt>
              <dd>
                {formatWhen(item.first_seen)}, {item.first_caller_label || item.first_caller}
              </dd>
            </div>
            <div>
              <dt>마지막 확인</dt>
              <dd>
                {formatWhen(item.last_seen)}, 모두 {formatCount(item.seen_count)}번 받음
                {item.change_count ? `, 내용 바뀜 ${formatCount(item.change_count)}번(${formatWhen(item.changed_at)})` : ", 내용 그대로"}
              </dd>
            </div>
          </dl>
          {item.url && (
            <ul className="drawer__links">
              <li>
                <a href={item.url} target="_blank" rel="noopener noreferrer">
                  원문 열기
                </a>
              </li>
            </ul>
          )}
          <h3 className="drawer__subtitle">응답 원본(JSON 항목)</h3>
          <dl className="raw-fields">
            {item.fields.map((f) => (
              <div key={f.key}>
                <dt>{f.key}</dt>
                <dd>{f.value || "(빈 값)"}</dd>
              </div>
            ))}
          </dl>
          {item.truncated && <p className="hint">긴 칸은 앞부분만 저장했어요(항목 하나 최대 60KB).</p>}
        </div>
      )}
    </aside>
  );
}
