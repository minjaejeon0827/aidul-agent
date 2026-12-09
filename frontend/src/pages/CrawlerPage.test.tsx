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
    expect(within(day).getByRole("img", { name: /12월 9일 검색 API 호출: OpenAI 1건\(3%\), MediaWiki 20건\(59%\)/ })).toBeTruthy();
    expect(within(day).getByRole("img", { name: /검색 API 결과: 성공 29건, 실패 4건, 건너뜀 1건/ })).toBeTruthy();
    // 실패 사유: 검색 API 실패 + 페이지 수집 실패를 사유 묶음으로
    expect(within(day).getByRole("img", { name: /실패 사유: 연결·서버 문제 2건\(40%\), 찾지 못함·본문 없음 3건\(60%\)/ })).toBeTruthy();
    expect(within(day).getByText(/검색 결과 없음 2, 본문 없음·너무 짧음 1/)).toBeTruthy();
    expect(within(day).getByText(/XML 응답 1건은 JSON으로/)).toBeTruthy();
    expect(screen.getByRole("region", { name: /이번 달/ })).toBeTruthy();
    expect(screen.getByRole("region", { name: /올해/ })).toBeTruthy();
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
    const slider = await screen.findByRole("slider", { name: /검색 API 월별 호출 수/ });
    fireEvent.keyDown(slider, { key: "ArrowLeft" });
    expect(slider.getAttribute("aria-valuetext")).toContain("2026-12: OpenAI 0, MediaWiki 20, Wikidata 0, Gutendex 4");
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
