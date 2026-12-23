/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 빌드 결과물은 FastAPI 가 같은 출처(origin)에서 서비스합니다(backend/static) → CORS·쿠키 문제 없음.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../backend/static",
    emptyOutDir: false, // static/samples 는 보존
    sourcemap: false,   // 운영 번들에 소스맵을 싣지 않음
  },
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", ws: true }, // ws: 받아쓰기(WebSocket)
      "/samples": "http://127.0.0.1:8000",
      "/healthz": "http://127.0.0.1:8000",
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
  },
});
