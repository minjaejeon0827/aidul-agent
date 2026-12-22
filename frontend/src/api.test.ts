import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError, describeError } from "./api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("ApiClient", () => {
  it("logs in with an OAuth2 form body and keeps the token only in memory", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({ access_token: "t1", token_type: "bearer", expires_in: 3600 }));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    await api.login("demo", "pw");
    const [url, init] = fetcher.mock.calls[0]!;
    expect(url).toBe("/api/v1/auth/token");
    expect(init.body).toBeInstanceOf(URLSearchParams);
    expect(String(init.body)).toContain("username=demo");
    expect(api.isAuthenticated).toBe(true);
    expect(globalThis.localStorage?.getItem?.("token") ?? null).toBeNull();
  });

  it("sends the bearer token and JSON body when recommending", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({ status: "ok" }));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    api.setToken("abc");
    await api.recommend({ summary: "시험이 걱정돼요", recent_quote_ids: ["Q001"] });
    const [url, init] = fetcher.mock.calls[0]!;
    const headers = new Headers(init.headers);
    expect(url).toBe("/api/v1/quotes/recommend");
    expect(headers.get("Authorization")).toBe("Bearer abc");
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(JSON.parse(init.body)).toEqual({ summary: "시험이 걱정돼요", recent_quote_ids: ["Q001"] });
  });

  it("uploads drawings as multipart without forcing a JSON content type", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({ session_id: "drw_1", status: "guessing" }));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    await api.startDrawing(new Blob(["x"], { type: "image/png" }), "a.png");
    const [, init] = fetcher.mock.calls[0]!;
    expect(init.body).toBeInstanceOf(FormData);
    expect(new Headers(init.headers).get("Content-Type")).toBeNull();
    expect((init.body as FormData).get("consent_dialogue")).toBe("false");
  });

  it("sends the reflection answer or a skip", async () => {
    const fetcher = vi.fn().mockImplementation(async () => jsonResponse({ session_id: "drw_1", status: "closed" }));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    await api.reflect("drw_1", "꼬리가 좋아");
    await api.reflect("drw_1", null, true);
    expect(fetcher.mock.calls[0]![0]).toBe("/api/v1/drawing/sessions/drw_1/reflect");
    expect(JSON.parse(fetcher.mock.calls[0]![1].body)).toEqual({ skip: false, answer_text: "꼬리가 좋아" });
    expect(JSON.parse(fetcher.mock.calls[1]![1].body)).toEqual({ skip: true });
  });

  it("preserves status, detail and code in ApiError", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({ detail: "잘못된 요청", code: "BAD" }, 400));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    await expect(api.getRecommendation("rec_0123456789abcdef")).rejects.toMatchObject({ statusCode: 400, detail: "잘못된 요청", code: "BAD" });
  });

  it("refuses to download from paths outside the jobs API", async () => {
    const fetcher = vi.fn();
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    await expect(api.download("https://evil.example/x.png")).rejects.toBeInstanceOf(ApiError);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("escapes identifiers placed in URL paths", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({}));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    await api.jobStatus("../admin");
    expect(fetcher.mock.calls[0]![0]).toBe("/api/v1/jobs/..%2Fadmin");
  });
});

describe("integration status", () => {
  it("asks /auth/me for visible features and calls the status API with a live Open API probe", async () => {
    const fetcher = vi.fn().mockImplementation(async () => jsonResponse({ overall: "ok" }));
    const api = new ApiClient("", fetcher as unknown as typeof fetch);
    api.setToken("abc");
    await api.me();
    await api.integrationStatus();
    await api.integrationStatus(false);
    expect(fetcher.mock.calls.map((c) => c[0])).toEqual([
      "/api/v1/auth/me",
      "/api/v1/integrations/status?probe_openapi=true",
      "/api/v1/integrations/status?probe_openapi=false",
    ]);
    expect(new Headers(fetcher.mock.calls[1]![1].headers).get("Authorization")).toBe("Bearer abc");
  });
});

describe("describeError", () => {
  it("turns status codes into plain guidance without leaking server internals", () => {
    expect(describeError(new ApiError(429, "x"))).toContain("잠시");
    expect(describeError(new ApiError(413, "x"))).toContain("12MB"); // E2E 2차: 화면 안내(12MB)와 같은 값
    expect(describeError(new ApiError(500, "Traceback ..."))).not.toContain("Traceback");
    expect(describeError(new TypeError("Failed to fetch"))).toContain("연결");
  });
});
