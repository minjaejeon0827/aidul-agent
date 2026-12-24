import { describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { App } from "../App";
import { ApiClient, type CrawlerDashboard, type CrawlerPostDetail, type CrawlerPostPage } from "../api";
import { todayIn } from "./CrawlerPage";

const months = ["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"];
const zeros = months.map(() => 0);

function period(key: "day" | "month" | "year", label: string): CrawlerDashboard["periods"][number] {
  return {
    key,
    label,
    start: "2026-12-09",
    end: "2026-12-09",
    search: {
      total: 34,
      success: 29,
      failure: 4,
      skipped: 1,
      xml_converted: 1,
      by_api: [
        { api: "openai", label: "OpenAI(작품 추천)", total: 1, success: 0, failure: 0, skipped: 1 },
        { api: "mediawiki", label: "MediaWiki", total: 20, success: 18, failure: 2, skipped: 0 },
        { api: "wikidata", label: "Wikidata", total: 9, success: 8, failure: 1, skipped: 0 },
        { api: "gutendex", label: "Gutendex", total: 4, success: 3, failure: 1, skipped: 0 },
      ],
      reasons: [
        { reason: "not_found", label: "검색 결과 없음", count: 2 },
        { reason: "timeout", label: "시간 초과", count: 2 },
      ],
      skipped_reasons: [{ reason: "llm_unavailable", label: "LLM 키 없음(기본 목록 사용)", count: 1 }],
    },
    collect: { total: 6, success: 5, failure: 1, reasons: [{ reason: "no_text", label: "본문 없음·너무 짧음", count: 1 }] },
  };
}

const DASHBOARD: CrawlerDashboard = {
  date: "2026-12-09",
  timezone: "Asia/Seoul",
  generated_at: "2026-12-09T14:20:00+09:00",
  periods: [period("day", "12월 9일"), period("month", "2026년 12월"), period("year", "2026년")],
  trend: {
    months,
    labels: months.map((m) => `26.${Number(m.slice(5))}`),
    apis: [
      { api: "mediawiki", label: "MediaWiki", values: [...zeros.slice(0, 11), 20] },
      { api: "gutendex", label: "Gutendex", values: [...zeros.slice(0, 11), 4] },
    ],
    collect_success: [...zeros.slice(0, 11), 5],
    collect_failure: [...zeros.slice(0, 11), 1],
  },
  board: { collected: 5, queued: 0, failed: 1, works: { collected: 4, failed: 1, rejected: 3 } },
  sources: {
    by_type: [
      { type: "literature", label: "문학 작품", pages: 6, collected: 5, queued: 0, candidates: 20 },
      { type: "speech", label: "연설", pages: 3, collected: 3, queued: 0, candidates: 9 },
      { type: "publisher_intro", label: "출판사·작가 공식 소개", pages: 1, collected: 1, queued: 0, candidates: 4 },
    ],
    by_usage: [
      { usage: "public_domain", label: "퍼블릭 도메인", servable: true, pages: 6, collected: 5, queued: 0, candidates: 20 },
      { usage: "political_speech", label: "공개 정치 연설", servable: true, pages: 3, collected: 3, queued: 0, candidates: 9 },
      { usage: "needs_review", label: "확인 필요", servable: false, pages: 1, collected: 1, queued: 0, candidates: 4 },
    ],
    matrix: [
      { type: "literature", usage: "public_domain", pages: 6 },
      { type: "speech", usage: "political_speech", pages: 3 },
      { type: "publisher_intro", usage: "needs_review", pages: 1 },
    ],
    servable_candidates: 29,
    review_candidates: 4,
    held: 2,
    domains: { approved: 6, pending: 2, blocked: 0 },
  },
  labels: { apis: {}, reasons: {} },
};

const POSTS: CrawlerPostPage = {
  items: [
    {
      id: 7, source_id: "auto_kr_4d66814a3b", title: "위키문헌 — 현진건 『운수 좋은 날』", author: "현진건", work: "운수 좋은 날",
      language: "ko", origin: "discovered", api: "mediawiki", url: "https://ko.wikisource.org/wiki/운수_좋은_날", candidates: 3,
      saved: 3, body_chars: 120, collected_at: "2026-12-09T14:09:14+09:00",
    },
  ],
  total: 1,
  page: 1,
  size: 15,
};

const DETAIL: CrawlerPostDetail = {
  ...POSTS.items[0]!,
  api_label: "자동 발견 · MediaWiki Action API(위키문헌)",
  rights: "저작자 1943년 사망 — 국내 보호기간 만료",
  mode: "static",
  body: "새침하게 흐린 품이 눈이 올 듯하더니 눈은 아니 오고 얼다가 만 비가 추적추적 내리는 날이었다.\n\n둘째 문단",
  body_truncated: false,
  attempts: 1,
  queued_at: "2026-12-09T14:08:54+09:00",
  author_death_year: 1943,
  verified_by: "wikidata+mediawiki",
  work_origin: "seed",
  evidence: { wikidata: "Q9000001" },
  links: [{ label: "Wikidata Q9000001", url: "https://www.wikidata.org/wiki/Q9000001" }],
  sentences: [{ text: "이날이야말로 운수 좋은 날이었다.", status: "collected", reason: null }],
};

function opsApi(overrides: Partial<ApiClient> = {}) {
  const api = new ApiClient("", vi.fn() as unknown as typeof fetch);
  api.setToken("t");
  const spies = {
    me: vi.fn().mockResolvedValue({ subject: "ops", kind: "user", scopes: [], can_check_integrations: true }),
    crawlerDashboard: vi.fn().mockResolvedValue(DASHBOARD),
    crawlerPosts: vi.fn().mockResolvedValue(POSTS),
    crawlerPost: vi.fn().mockResolvedValue(DETAIL),
  };
  return { api: Object.assign(api, spies, overrides), spies };
}

async function openCrawlerTab() {
  const tab = await screen.findByRole("tab", { name: /웹크롤러/ });
  fireEvent.click(tab);
  await screen.findByRole("heading", { name: "웹크롤러 수집 조회" });
}

describe("웹크롤러 탭", () => {
  it("is hidden for accounts without ops rights", async () => {
    const { api } = opsApi({
      me: vi.fn().mockResolvedValue({ subject: "t", kind: "user", scopes: [], can_check_integrations: false }),
    });
    render(<App api={api} />);
    await waitFor(() => expect(api.me).toHaveBeenCalled());
    expect(screen.queryByRole("tab", { name: /웹크롤러/ })).toBeNull();
  });

  it("shows day, month and year pie charts with API types, outcomes and failure reasons", async () => {
    const { api, spies } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    expect(spies.crawlerDashboard).toHaveBeenCalledWith(todayIn());
    const day = await screen.findByRole("region", { name: /하루/ });
    // 검색 API 13종 → 4개 묶음 조각(검증된 4색), 묶음 안 API 별 건수는 범례 아랫줄에(14~18 Open API 0건도 보임)
    expect(
      within(day).getByRole("img", { name: /12월 9일 검색 API 호출: OpenAI 1건\(3%\), 위키미디어 29건\(85%\), 도서·저작권 목록 4건\(12%\)/ }),
    ).toBeTruthy();
    expect(within(day).getByText(/14 국립중앙도서관 ISBN 0/)).toBeTruthy();
    expect(within(day).getByText(/15 국회 외빈연설 회의록 0 · 16 외교부 연설문 0 · 17 국회 대통령취임연설 회의록 0 · 18 국회 대통령시정연설 회의록 0/)).toBeTruthy();
    expect(within(day).getByRole("img", { name: /검색 API 결과: 성공 29건, 실패 4건, 건너뜀 1건/ })).toBeTruthy();
    // 실패 사유: 검색 API 실패 + 페이지 수집 실패를 사유 묶음으로
    expect(within(day).getByRole("img", { name: /실패 사유: 연결·서버 문제 2건\(40%\), 찾지 못함·본문 없음 3건\(60%\)/ })).toBeTruthy();
    expect(within(day).getByText(/검색 결과 없음 2, 본문 없음·너무 짧음 1/)).toBeTruthy();
    expect(within(day).getByText(/XML 응답 1건은 JSON으로/)).toBeTruthy();
    expect(screen.getByRole("region", { name: /이번 달/ })).toBeTruthy();
    expect(screen.getByRole("region", { name: /올해/ })).toBeTruthy();
  });

  it("prints the real number of rows in the search API heading (E2E 3차 N-08)", async () => {
    const { container } = render(<App api={opsApi().api} />);
    await openCrawlerTab();
    const summary = await screen.findByText(/검색 API \d+종 월별 호출 수 표로 보기/);
    const rows = summary.closest("details")!.querySelectorAll("tbody tr").length;
    expect(summary.textContent).toContain(`검색 API ${rows}종`);
    expect(container.textContent).not.toContain("검색 API 13종");
  });

  it("re-queries every chart when the date changes", async () => {
    const { api, spies } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    fireEvent.change(screen.getByLabelText("기준 날짜"), { target: { value: "2026-11-30" } });
    await waitFor(() => expect(spies.crawlerDashboard).toHaveBeenLastCalledWith("2026-11-30"));
  });

  it("reads a month on the line graphs with the keyboard", async () => {
    const { api } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    const slider = await screen.findByRole("slider", { name: /검색 API 묶음별 월 호출 수/ });
    fireEvent.keyDown(slider, { key: "ArrowLeft" });
    expect(slider.getAttribute("aria-valuetext")).toContain(
      "2026-12: OpenAI 0, 위키미디어 20, 도서·저작권 목록 4, 공공 연설 Open API·출처 확인 0",
    );
    const collect = screen.getByRole("slider", { name: /페이지 수집 성공·실패 수/ });
    expect(collect.getAttribute("aria-valuetext")).toContain("수집 성공 5, 수집 실패 1"); // 두 그래프가 같은 달을 함께 짚음
  });

  it("opens the original text in a non-modal side drawer while the board stays usable", async () => {
    const { api, spies } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    const link = await screen.findByRole("button", { name: "위키문헌 — 현진건 『운수 좋은 날』" });
    fireEvent.click(link);
    const drawer = await screen.findByRole("complementary", { name: "위키문헌 — 현진건 『운수 좋은 날』" });
    expect(within(drawer).getByText(/새침하게 흐린 품이/)).toBeTruthy();
    expect(within(drawer).getByText("둘째 문단")).toBeTruthy();
    expect(within(drawer).getByRole("link", { name: "Wikidata Q9000001" }).getAttribute("rel")).toBe("noopener noreferrer");
    expect(spies.crawlerPost).toHaveBeenCalledWith(7);
    expect(screen.queryByRole("dialog")).toBeNull(); // 모달이 아님(배경을 막지 않음)

    // 드로어가 열린 채로 대시보드를 계속 쓸 수 있음
    fireEvent.change(screen.getByLabelText("제목·작가·작품"), { target: { value: "운수" } });
    fireEvent.click(screen.getByRole("button", { name: "찾기" }));
    await waitFor(() => expect(spies.crawlerPosts).toHaveBeenLastCalledWith(expect.objectContaining({ q: "운수", page: 1 })));
    expect(screen.getByRole("complementary")).toBeTruthy();

    // Esc 로 닫으면 그 글 제목으로 포커스가 돌아감
    act(() => within(drawer).getByRole("button", { name: "원문 닫기" }).focus());
    fireEvent.keyDown(within(drawer).getByRole("button", { name: "원문 닫기" }), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("complementary")).toBeNull());
    expect(document.activeElement?.textContent).toBe("위키문헌 — 현진건 『운수 좋은 날』");
  });

  it("filters the board by language and origin", async () => {
    const { api, spies } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    fireEvent.change(screen.getByLabelText("언어"), { target: { value: "en" } });
    fireEvent.change(screen.getByLabelText("출처"), { target: { value: "curated" } });
    await waitFor(() =>
      expect(spies.crawlerPosts).toHaveBeenLastCalledWith(expect.objectContaining({ language: "en", origin: "curated", page: 1 })),
    );
    fireEvent.change(screen.getByLabelText("출처 유형"), { target: { value: "speech" } });
    fireEvent.change(screen.getByLabelText("이용 확인 상태"), { target: { value: "needs_review" } });
    await waitFor(() =>
      expect(spies.crawlerPosts).toHaveBeenLastCalledWith(
        expect.objectContaining({ source_type: "speech", usage: "needs_review", page: 1 }),
      ),
    );
  });

  it("says why a collected post has no sentences and separates 'no search result' from 'nothing yet' (E2E 2차 F-05·F-11)", async () => {
    const empty: CrawlerPostPage = {
      ...POSTS,
      items: [
        { ...POSTS.items[0]!, id: 8, title: "위키문헌 — 한용운 『님의 침묵』", candidates: 0, saved: 0, body_chars: null },
        { ...POSTS.items[0]!, id: 9, title: "中國哲學書電子化計劃 — 道德經", candidates: 0, saved: 0, body_chars: 900 },
      ],
      total: 2,
    };
    const crawlerPosts = vi.fn().mockResolvedValueOnce(empty).mockResolvedValue({ ...POSTS, items: [], total: 0 });
    const { api } = opsApi({ crawlerPosts });
    render(<App api={api} />);
    await openCrawlerTab();
    expect(await screen.findByText("본문 없음")).toBeTruthy();
    expect(screen.getByText("전부 제외")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("언어"), { target: { value: "en" } });
    expect(await screen.findByText(/검색 결과가 없어요/)).toBeTruthy();
    expect(screen.queryByText(/아직 모은 글이 없어요/)).toBeNull();
  });

  it("counts sources by type and usage, and marks review-only sources as not for service", async () => {
    const { api } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    const sheet = await screen.findByRole("region", { name: /출처 유형·이용 확인 상태/ });
    const row = within(sheet).getByRole("row", { name: /출판사·작가 공식 소개/ });
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["0", "0", "0", "1", "1", "4"]);
    expect(within(sheet).getByText(/서비스에 쓸 수 있는 출처의 문장 29건 · 확인 필요\(검토만\) 4건/)).toBeTruthy();
    expect(screen.getByText("승인 대기 도메인").nextElementSibling?.textContent).toContain("2");
    const link = await screen.findByRole("button", { name: "위키문헌 — 현진건 『운수 좋은 날』" });
    expect(within(link.closest("tr")!).getByText("퍼블릭 도메인")).toBeTruthy(); // 게시판 줄의 이용 상태(글자 표시)
  });
});

describe("게시판 칸 통일(2026-12-20)", () => {
  it("shows a 데이터 활용 column with the same names as the public data board and filters by it", async () => {
    const used: CrawlerPostPage = {
      ...POSTS,
      items: [{ ...POSTS.items[0]!, usage_type: ["quote_answer", "quote_pool"], usage_labels: ["오늘의 문장 - AI 답변", "오늘의 문장 - 추천 후보"] }],
    };
    const { api } = opsApi({ crawlerPosts: vi.fn().mockResolvedValue(used) } as Partial<ApiClient>);
    render(<App api={api} />);
    await openCrawlerTab();
    const link = await screen.findByRole("button", { name: "위키문헌 — 현진건 『운수 좋은 날』" });
    const table = link.closest("table")!;
    const headers = within(table).getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).toEqual(["글", "작가", "언어", "출처", "유형·이용 상태", "데이터 활용", "문장", "수집"]);
    const row = link.closest("tr")!;
    expect(within(row).getByText("오늘의 문장 - AI 답변")).toBeTruthy();
    expect(within(row).getByText("오늘의 문장 - 추천 후보")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("데이터 활용"), { target: { value: "quote_answer" } });
    await waitFor(() => expect(api.crawlerPosts).toHaveBeenLastCalledWith(expect.objectContaining({ usage_type: "quote_answer", page: 1 })));
  });

  it("says a post has not been used yet instead of leaving the cell blank", async () => {
    const { api } = opsApi();
    render(<App api={api} />);
    await openCrawlerTab();
    const link = await screen.findByRole("button", { name: "위키문헌 — 현진건 『운수 좋은 날』" });
    expect(within(link.closest("tr")!).getByText("아직 안 씀")).toBeTruthy();
  });
});

describe("ApiClient crawler endpoints", () => {
  it("builds the query strings", async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ items: [], total: 0, page: 1, size: 15 }), { status: 200 }));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    api.setToken("t");
    await api.crawlerPosts({ page: 2, q: "운수 좋은", language: "", origin: "discovered" });
    expect(fetcher.mock.calls[0]![0]).toBe("/api/v1/crawler/posts?page=2&q=%EC%9A%B4%EC%88%98+%EC%A2%8B%EC%9D%80&origin=discovered");
    fetcher.mockResolvedValue(new Response("{}", { status: 200 }));
    await api.crawlerDashboard("2026-12-09");
    expect(fetcher.mock.calls[1]![0]).toBe("/api/v1/crawler/dashboard?date=2026-12-09");
  });
});
