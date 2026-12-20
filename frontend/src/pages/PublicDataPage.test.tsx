import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App } from "../App";
import { PublicReferences } from "../components/PublicReferences";
import {
  ApiClient,
  type PublicDashboard,
  type PublicItemDetail,
  type PublicItemPage,
  type PublicPeriod,
  type ReferenceList,
} from "../api";
import { SOURCE_SHORT } from "./PublicDataPage";
import { todayIn } from "./CrawlerPage";

const months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"];
const zeros = months.map(() => 0);
const SOURCES = Object.keys(SOURCE_SHORT);
const GROUP_OF: Record<string, string> = Object.fromEntries(
  SOURCES.map((s, i) => [s, i < 7 ? "youth" : i === 7 || i === 13 ? "books" : i < 13 ? "life" : "speech"]),
);

function sourceRow(source: string, total = 0, extra: Partial<PublicPeriod["sources"][number]> = {}) {
  return {
    source,
    number: SOURCES.indexOf(source) + 1,
    label: source,
    group: GROUP_OF[source]!,
    total,
    success: total,
    failure: 0,
    skipped: 0,
    items: 0,
    new_items: 0,
    changed_items: 0,
    dup_items: 0,
    ...extra,
  };
}

function period(key: "day" | "month" | "year", label: string): PublicPeriod {
  const sources = SOURCES.map((s) =>
    s === "careernet"
      ? sourceRow(s, 6, { success: 5, failure: 1, items: 12, new_items: 8, dup_items: 4 })
      : s === "assembly_guest"
        ? sourceRow(s, 3, { success: 2, failure: 1 })
        : s === "nl_isbn"
          ? sourceRow(s, 1, { success: 0, skipped: 1 })
          : sourceRow(s),
  );
  const groups = ["youth", "life", "books", "speech"].map((g) => {
    const members = sources.filter((s) => s.group === g);
    const sum = (k: "total" | "success" | "failure" | "skipped") => members.reduce((a, m) => a + m[k], 0);
    return { group: g, label: g, total: sum("total"), success: sum("success"), failure: sum("failure"), skipped: sum("skipped"), sources: members };
  });
  return {
    key,
    label,
    start: "2026-12-11",
    end: "2026-12-11",
    total: 10,
    success: 7,
    failure: 2,
    skipped: 1,
    xml_converted: 2,
    stale: 1,
    items: 12,
    new_items: 8,
    changed_items: 0,
    dup_items: 4,
    sources,
    groups,
    reasons: [
      { reason: "timeout", label: "시간 초과", family: "network", count: 1 },
      { reason: "auth_failed", label: "인증키 오류", family: "access", count: 1 },
    ],
    reason_families: [],
    skipped_reasons: [{ reason: "key_missing", label: "인증키 없음", family: "access", count: 1 }],
    callers: [
      { caller: "reference", label: "화면 '참고'", success: 5, failure: 1, skipped: 1 },
      { caller: "crawler", label: "웹크롤러", success: 2, failure: 1, skipped: 0 },
    ],
  };
}

const DASHBOARD: PublicDashboard = {
  date: "2026-12-11",
  timezone: "Asia/Seoul",
  generated_at: "2026-12-11T17:00:00+09:00",
  periods: [period("day", "12월 11일"), period("month", "2026년 12월"), period("year", "2026년")],
  trend: {
    months,
    labels: months.map((m) => `26.${Number(m.slice(5))}`),
    groups: [
      { key: "youth", label: "youth", values: zeros },
      { key: "life", label: "life", values: [...zeros.slice(0, 11), 6] },
      { key: "books", label: "books", values: [...zeros.slice(0, 11), 1] },
      { key: "speech", label: "speech", values: [...zeros.slice(0, 11), 3] },
    ],
    sources: SOURCES.map((s, i) => ({ key: s, label: s, number: i + 1, group: GROUP_OF[s], values: s === "careernet" ? [...zeros.slice(0, 11), 6] : zeros })),
    success: [...zeros.slice(0, 11), 7],
    failure: [...zeros.slice(0, 11), 2],
    skipped: [...zeros.slice(0, 11), 1],
    new_items: [...zeros.slice(0, 11), 8],
  },
  storage: {
    items: 8,
    seen: 12,
    duplicates_skipped: 4,
    changed: 0,
    sources: SOURCES.map((s, i) => ({ source: s, number: i + 1, label: s, group: GROUP_OF[s]!, items: s === "careernet" ? 8 : 0, changed: 0, changes: 0, seen: 0, last_seen: null })),
  },
  quota: SOURCES.map((s, i) => ({ source: s, number: i + 1, label: s, used: s === "careernet" ? 6 : 0, limit: 1000 })),
  catalog: SOURCES.map((s, i) => ({
    source: s,
    number: i + 1,
    service: s === "careernet" ? "한국직업능력연구원_커리어넷 직업정보" : `서비스 ${i + 1}`,
    provider: s === "careernet" ? "한국직업능력연구원" : "기관",
    group: GROUP_OF[s]!,
    group_label: GROUP_OF[s]!,
    usage: s === "careernet" ? "무슨 그림일까? — 직업 그림이면 '참고: 주니어 직업정보'" : "「공공 데이터」 탭에서만 봄",
    daily_limit: 1000,
    configured: s === "careernet",
  })),
  labels: { groups: {}, reasons: {}, families: {}, callers: {}, statuses: {} },
};

const ITEMS: PublicItemPage = {
  items: [
    {
      id: 3,
      source: "careernet",
      number: 9,
      service: "한국직업능력연구원_커리어넷 직업정보",
      group: "life",
      dataset: "careernet:junior_jobs",
      title: "소방관",
      subtitle: "체력",
      url: null,
      first_caller: "reference",
      first_seen: "2026-12-11T16:58:00+09:00",
      last_seen: "2026-12-11T17:00:00+09:00",
      seen_count: 3,
      change_count: 0,
    },
  ],
  total: 1,
  page: 1,
  size: 15,
};

const DETAIL: PublicItemDetail = {
  ...ITEMS.items[0]!,
  provider: "한국직업능력연구원",
  usage: "무슨 그림일까? — 직업 그림이면 '참고: 주니어 직업정보'",
  item_key: "11",
  license_note: "공공누리 제1유형",
  first_caller_label: "화면 '참고'(오늘의 문장·그림 놀이)",
  changed_at: null,
  truncated: false,
  fields: [
    { key: "seq", value: "11" },
    { key: "job", value: "소방관" },
  ],
};

function opsApi(overrides: Partial<ApiClient> = {}) {
  const api = new ApiClient("", vi.fn() as unknown as typeof fetch);
  api.setToken("t");
  const spies = {
    me: vi.fn().mockResolvedValue({ subject: "ops", kind: "user", scopes: [], can_check_integrations: true }),
    publicDataDashboard: vi.fn().mockResolvedValue(DASHBOARD),
    publicDataItems: vi.fn().mockResolvedValue(ITEMS),
    publicDataItem: vi.fn().mockResolvedValue(DETAIL),
  };
  return { api: Object.assign(api, spies, overrides), spies };
}

async function openTab() {
  fireEvent.click(await screen.findByRole("tab", { name: /공공 데이터/ }));
  await screen.findByRole("heading", { name: "공공 데이터 수집 조회" });
}

describe("공공 데이터 탭", () => {
  it("is an ops-only tab with the requested label and caption", async () => {
    const { api } = opsApi({
      me: vi.fn().mockResolvedValue({ subject: "t", kind: "user", scopes: [], can_check_integrations: false }),
    });
    render(<App api={api} />);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    expect(screen.queryByRole("tab", { name: /공공 데이터/ })).toBeNull();
  });

  it("shows day, month and year pie charts for API types, outcomes and failure reasons", async () => {
    const { api, spies } = opsApi();
    render(<App api={api} />);
    const tab = await screen.findByRole("tab", { name: /공공 데이터/ });
    expect(tab.textContent).toContain("공공 데이터 수집 조회");
    await openTab();
    expect(spies.publicDataDashboard).toHaveBeenCalledWith(todayIn());
    const day = await screen.findByRole("region", { name: /하루/ });
    expect(
      within(day).getByRole("img", { name: /12월 11일 Open API 호출: 진로·생활법령 6건\(60%\), 저작권·도서 1건\(10%\), 국회·외교부 연설 3건\(30%\)/ }),
    ).toBeTruthy();
    expect(within(day).getByText(/9 커리어넷 직업정보 6/)).toBeTruthy();
    expect(within(day).getByText(/1 KOSIS 통계목록 0/)).toBeTruthy(); // 0건 API 도 이름으로 보임
    expect(within(day).getByRole("img", { name: /호출 결과: 성공 7건, 실패 2건, 건너뜀 1건/ })).toBeTruthy();
    expect(within(day).getByRole("img", { name: /실패 사유: 연결·서버 1건\(50%\), 인증·한도 1건\(50%\)/ })).toBeTruthy();
    expect(within(day).getByText(/새로 저장 8 · 바뀜 0 · 중복이라 저장 안 함 4/)).toBeTruthy();
    expect(screen.getByRole("region", { name: /이번 달/ })).toBeTruthy();
    expect(screen.getByRole("region", { name: /올해/ })).toBeTruthy();
    expect(screen.getByText("중복이라 저장 안 함").nextElementSibling?.textContent).toBe("4");
  });

  it("draws the yearly line graphs and the 18-service table", async () => {
    const { api } = opsApi();
    render(<App api={api} />);
    await openTab();
    const slider = await screen.findByRole("slider", { name: /API 묶음별 월 호출 수/ });
    fireEvent.keyDown(slider, { key: "ArrowLeft" });
    expect(slider.getAttribute("aria-valuetext")).toContain("2026-12: 청소년·아동 통계·상담 0, 진로·생활법령 6, 저작권·도서 1, 국회·외교부 연설 3");
    expect(screen.getByRole("slider", { name: /호출 결과/ }).getAttribute("aria-valuetext")).toContain("성공 7, 실패 2, 건너뜀 1");
    const catalog = screen.getByRole("region", { name: /Open API 18종/ });
    const row = within(catalog).getByRole("row", { name: /한국직업능력연구원_커리어넷 직업정보/ });
    expect(row.textContent).toContain("6 / 1,000");
    expect(within(catalog).getAllByRole("row")).toHaveLength(19);
  });

  it("opens an item original in a non-modal drawer while the board stays usable", async () => {
    const { api, spies } = opsApi();
    render(<App api={api} />);
    await openTab();
    fireEvent.click(await screen.findByRole("button", { name: "소방관" }));
    const drawer = await screen.findByRole("complementary", { name: "소방관" });
    expect(within(drawer).getByText(/한국직업능력연구원_커리어넷 직업정보, 한국직업능력연구원 \(Open API 9번\)/)).toBeTruthy();
    expect(within(drawer).getByText("job")).toBeTruthy();
    expect(within(drawer).getByText(/기관 키 11/)).toBeTruthy();
    expect(spies.publicDataItem).toHaveBeenCalledWith(3);
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.change(screen.getByLabelText("API 묶음"), { target: { value: "life" } });
    await waitFor(() => expect(spies.publicDataItems).toHaveBeenLastCalledWith(expect.objectContaining({ group: "life", page: 1 })));
    expect(screen.getByRole("complementary")).toBeTruthy();

    act(() => within(drawer).getByRole("button", { name: "원본 닫기" }).focus());
    fireEvent.keyDown(within(drawer).getByRole("button", { name: "원본 닫기" }), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("complementary")).toBeNull());
    expect(document.activeElement?.textContent).toBe("소방관");
  });

  it("uses the same column names as the crawler board and shows real data use", async () => {
    const used: PublicItemPage = {
      ...ITEMS,
      items: [
        {
          ...ITEMS.items[0]!,
          collected_at: "2026-12-11T16:58:00+09:00",
          source_type: "life",
          usage_type: ["drawing_reference"],
          usage_labels: ["무슨 그림일까? - '참고'"],
        },
      ],
    };
    const { api } = opsApi({ publicDataItems: vi.fn().mockResolvedValue(used) } as Partial<ApiClient>);
    render(<App api={api} />);
    await openTab();
    const link = await screen.findByRole("button", { name: "소방관" });
    const table = link.closest("table")!;
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "글",
      "서비스 이름",
      "데이터 활용",
      "받은 횟수",
      "수집",
    ]);
    const row = link.closest("tr")!;
    expect(within(row).getByText("무슨 그림일까? - '참고'")).toBeTruthy();
    expect(within(row).queryByText("화면 '참고'")).toBeNull(); // 예전 '처음 받은 곳' 대신 실제 쓰인 곳
    fireEvent.change(screen.getByLabelText("데이터 활용"), { target: { value: "quote_answer" } });
    await waitFor(() => expect(api.publicDataItems).toHaveBeenLastCalledWith(expect.objectContaining({ usage_type: "quote_answer", page: 1 })));
  });
});

const REFS: ReferenceList = {
  enabled: true,
  cards: [
    {
      key: "career_tests",
      title: "직접 해 볼 수 있는 진로심리검사",
      description: "커리어넷에서 무료로 해 볼 수 있는 검사예요.",
      source: "careernet",
      number: 9,
      service: "한국직업능력연구원_커리어넷 직업정보",
      provider: "한국직업능력연구원",
      license_note: "공공누리 제1유형",
      as_of: "2026-12-11T08:00:00+00:00",
      stale: true,
      items: [{ title: "직업흥미검사(H)", subtitle: "", url: "https://www.career.go.kr/" }],
      finder: null,
    },
    {
      key: "youth_center",
      title: "가까운 청소년상담복지센터",
      description: "지역을 고르면 보여 드려요.",
      source: "youth_center",
      number: 6,
      service: "성평등가족부_청소년상담복지센터",
      provider: "성평등가족부",
      license_note: "",
      as_of: null,
      stale: false,
      items: [],
      finder: { regions: [{ code: "서울", label: "서울특별시" }] },
    },
  ],
};

describe("'참고' 공공 데이터", () => {
  it("always prints 참고 and the Open API service name", async () => {
    const api = new ApiClient("", vi.fn() as unknown as typeof fetch);
    const youthCenters = vi.fn().mockResolvedValue({
      region: "서울",
      region_label: "서울특별시",
      service: "성평등가족부_청소년상담복지센터",
      card: { ...REFS.cards[1]!, title: "서울특별시 청소년상담복지센터", items: [{ title: "서울시립 청소년상담복지센터", subtitle: "02-2285-1318", url: null }], finder: null },
    });
    Object.assign(api, { youthCenters });
    render(<PublicReferences api={api} load={() => Promise.resolve(REFS)} />);
    expect(await screen.findByRole("heading", { name: "참고" })).toBeTruthy();
    expect(screen.getByText("한국직업능력연구원_커리어넷 직업정보")).toBeTruthy();
    expect(screen.getByText(/한국직업능력연구원, 공공데이터 Open API 9번, 2026년 12월 11일 기준/)).toBeTruthy();
    expect(screen.getByText(/전에 저장해 둔 정보/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "직업흥미검사(H)" }).getAttribute("rel")).toBe("noopener noreferrer");

    fireEvent.change(screen.getByLabelText("지역"), { target: { value: "서울" } });
    fireEvent.click(screen.getByRole("button", { name: "센터 찾기" }));
    expect(await screen.findByText("서울시립 청소년상담복지센터")).toBeTruthy();
    expect(youthCenters).toHaveBeenCalledWith("서울");
    expect(screen.getByText("성평등가족부_청소년상담복지센터")).toBeTruthy();
  });

  it("hides itself when nothing came back or the call failed", async () => {
    const api = new ApiClient("", vi.fn() as unknown as typeof fetch);
    const { container } = render(<PublicReferences api={api} load={() => Promise.reject(new Error("x"))} />);
    await waitFor(() => expect(container.querySelector(".references")).toBeNull());
  });

  it("builds the reference endpoints", async () => {
    const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ cards: [], enabled: true }), { status: 200 })));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    api.setToken("t");
    await api.recommendationReferences("rec_0123456789abcdef");
    expect(fetcher.mock.calls[0]![0]).toBe("/api/v1/public-data/references/recommendation/rec_0123456789abcdef");
    await api.drawingReferences(["소방관"]);
    expect(fetcher.mock.calls[1]![1].body).toBe(JSON.stringify({ words: ["소방관"] }));
    await api.publicDataItems({ page: 2, group: "life", q: "" });
    expect(fetcher.mock.calls[2]![0]).toBe("/api/v1/public-data/items?page=2&group=life");
    await api.youthCenters("서울");
    expect(fetcher.mock.calls[3]![0]).toBe("/api/v1/public-data/youth-centers?region=%EC%84%9C%EC%9A%B8");
  });
});
