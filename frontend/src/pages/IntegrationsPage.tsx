import { useState } from "react";
import {
  ApiError,
  describeError,
  type ApiClient,
  type CheckStatus,
  type ComponentCheck,
  type IntegrationReport,
  type KeyCheck,
  type SourceCheck,
  type SubCheck,
} from "../api";

// 점검 전에도 무엇을 점검하는지 보이도록 이름을 미리 적어 둡니다(서버 응답의 name 과 같은 문구).
const COMPONENTS: { id: ComponentCheck["id"]; name: string }[] = [
  { id: "fastapi", name: "FastAPI 웹서버" },
  { id: "database", name: "MySQL 데이터베이스" },
  { id: "redis", name: "Redis 세션 저장소" },
  { id: "celery", name: "Celery 작업 워커" },
  { id: "mcp", name: "MCP 서버" },
  { id: "crawler", name: "웹크롤러(Selenium·BS4)" },
];
const KEYS: { env: string; name: string }[] = [
  { env: "DATA_GO_KR_SERVICE_KEY", name: "공공데이터포털 인증키" },
  { env: "KOSIS_API_KEY", name: "KOSIS 국가통계포털 인증키" },
  { env: "CAREERNET_API_KEY", name: "커리어넷 인증키" },
  { env: "EASYLAW_API_KEY", name: "생활법령 공동활용 인증키" },
  { env: "NL_CERT_KEY", name: "국립중앙도서관 인증키" },
  { env: "ASSEMBLY_API_KEY", name: "열린국회정보 인증키" },
];

export const STATUS_LABEL: Record<CheckStatus, string> = {
  ok: "정상",
  warn: "확인 필요",
  error: "문제 있음",
  off: "사용 안 함",
};
const SOURCE_LABEL: Record<CheckStatus, string> = { ok: "응답함", warn: "확인 필요", error: "실패", off: "호출 안 함" };

type Phase = { kind: "idle" } | { kind: "running" } | { kind: "done"; report: IntegrationReport } | { kind: "failed"; message: string };

export function IntegrationsPage({ api, onUnauthorized }: { api: ApiClient; onUnauthorized: () => void }) {
  const [phase, setPhase] = useState<Phase>({ kind: "idle" });
  const [last, setLast] = useState<IntegrationReport | null>(null);
  const running = phase.kind === "running";

  async function runCheck() {
    setPhase({ kind: "running" });
    try {
      const report = await api.integrationStatus(true);
      setLast(report);
      setPhase({ kind: "done", report });
    } catch (err) {
      if (err instanceof ApiError && err.statusCode === 401) onUnauthorized();
      setPhase({ kind: "failed", message: describeError(err) });
    }
  }

  const report = last;
  return (
    <div className="status-page">
      <div className="status-head">
        <div>
          <h1 className="page-title">연동 상태</h1>
          <p className="page-lede">
            버튼을 한 번 누르면 FastAPI, MySQL, Redis, Celery, MCP 서버, 웹크롤러와 공공 Open API 인증키가 제대로 이어져 있는지
            확인해요. Open API는 기관 서버에 1건씩 실제로 물어보고, MCP 서버는 잠깐 실행해서 도구 목록을 받아 봐요.
          </p>
          <div className="status-run">
            <button type="button" className="button button--ink" onClick={() => void runCheck()} disabled={running}>
              {running ? "점검하는 중…" : report ? "다시 점검하기" : "연동 점검하기"}
            </button>
            {report && !running && (
              <p className="status-meta">
                {formatTime(report.checked_at)}에 점검, {(report.duration_ms / 1000).toFixed(1)}초 걸렸어요.
              </p>
            )}
          </div>
        </div>
        <Stamp report={running ? null : report} />
      </div>

      <p className="visually-hidden" role="status">
        {running ? "점검하는 중이에요." : phase.kind === "done" ? `점검을 마쳤어요. ${stampText(phase.report).join(" ")}` : ""}
      </p>
      {running && (
        <p className="hint status-wait">기관 서버 응답과 MCP 서버 실행을 기다리느라 최대 20초쯤 걸려요.</p>
      )}
      {phase.kind === "failed" && (
        <p className="notice notice--error" role="alert">
          {phase.message}
        </p>
      )}

      <section className="checksheet" aria-labelledby="sheet-servers" aria-busy={running}>
        <h2 id="sheet-servers" className="checksheet__heading">
          서버 구성 요소
        </h2>
        <ul className="checks">
          {COMPONENTS.map(({ id, name }) => {
            const item = report?.components.find((c) => c.id === id);
            return item ? <ComponentRow key={id} item={item} /> : <PendingRow key={id} name={name} />;
          })}
        </ul>

        <h2 id="sheet-keys" className="checksheet__heading">
          공공 Open API 인증키
        </h2>
        <ul className="checks">
          {KEYS.map(({ env, name }) => {
            const item = report?.openapi.find((k) => k.env === env);
            return item ? <KeyRow key={env} item={item} /> : <PendingRow key={env} name={name} env={env} />;
          })}
        </ul>
      </section>
      <p className="privacy">인증키와 비밀번호는 화면에 보여 주지 않아요. 키는 설정됐는지만 알려 줘요.</p>
    </div>
  );
}

function ComponentRow({ item }: { item: ComponentCheck }) {
  return (
    <li className="check">
      <Mark status={item.status} />
      <h3 className="check__title">
        {item.name}
        <span className={`check__label check__label--${item.status}`}>{STATUS_LABEL[item.status]}</span>
        {item.latency_ms !== null && <span className="check__meta">응답 {formatMs(item.latency_ms)}</span>}
      </h3>
      <p className="check__summary">{item.summary}</p>
      {item.hint && <Hint text={item.hint} />}
      {item.checks && item.checks.length > 0 && (
        <ul className="subchecks" aria-label={`${item.name} 세부 점검`}>
          {item.checks.map((c) => (
            <SubCheckRow key={c.label} item={c} />
          ))}
        </ul>
      )}
    </li>
  );
}

function SubCheckRow({ item }: { item: SubCheck }) {
  return (
    <li className={`source source--${item.status}`}>
      <Mark status={item.status} small />
      <div>
        <p className="source__title">
          {item.label}
          <span className="visually-hidden">: {STATUS_LABEL[item.status]}</span>
        </p>
        <p className="source__summary">{item.summary}</p>
      </div>
    </li>
  );
}

function KeyRow({ item }: { item: KeyCheck }) {
  const keyState = item.configured ? "키 설정됨" : "키 비어 있음";
  return (
    <li className="check">
      <Mark status={item.status} />
      <h3 className="check__title">
        {item.name}
        <span className={`check__label check__label--${item.status}`}>{STATUS_LABEL[item.status]}</span>
      </h3>
      <p className="check__env">
        <code>{item.env}</code> {keyState}
      </p>
      <p className="check__summary">{item.summary}</p>
      {item.hint && <Hint text={item.hint} />}
      {item.sources.length > 0 && (
        <details className="sources" open={item.status === "warn" || item.status === "error"}>
          <summary>이 키로 부르는 Open API {item.sources.length}개</summary>
          <ul>
            {item.sources.map((s) => (
              <SourceRow key={s.source} item={s} />
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

function SourceRow({ item }: { item: SourceCheck }) {
  return (
    <li className={`source source--${item.status}`}>
      <Mark status={item.status} small />
      <div>
        <p className="source__title">
          {item.title} <code>{item.source}</code>
          <span className="visually-hidden">: {SOURCE_LABEL[item.status]}</span>
        </p>
        <p className="source__summary">
          {item.status !== "ok" && <span className="source__state">{SOURCE_LABEL[item.status]}.</span>} {item.summary}
          {item.latency_ms !== null && item.status !== "off" && <span className="check__meta"> {formatMs(item.latency_ms)}</span>}
        </p>
      </div>
    </li>
  );
}

function PendingRow({ name, env }: { name: string; env?: string }) {
  return (
    <li className="check check--pending">
      <Mark status="pending" />
      <h3 className="check__title">{name}</h3>
      {env && (
        <p className="check__env">
          <code>{env}</code>
        </p>
      )}
      <p className="check__summary">아직 점검하지 않았어요.</p>
    </li>
  );
}

/** 고치는 방법. 끝에 붙은 실행 명령(celery …)은 복사하기 쉽게 따로 보여 줍니다. */
function Hint({ text }: { text: string }) {
  const match = /^(.*?):\s((?:celery|docker|python|uvicorn|pip) .+)$/.exec(text);
  return (
    <p className="check__hint">
      <strong>고치는 방법</strong>
      {match ? match[1] : text}
      {match && <code className="check__command">{match[2]}</code>}
    </p>
  );
}

/** 공책 여백에 적는 채점 표시: ○ 정상, △ 확인 필요, × 문제 있음, – 사용 안 함. 색만으로 뜻을 전하지 않도록 글자 라벨과 함께 씁니다. */
function Mark({ status, small = false }: { status: CheckStatus | "pending"; small?: boolean }) {
  const path = {
    ok: "M16.4 4.2c6.6.1 11.7 5.2 11.4 12-.3 6.5-5.6 11.6-12.1 11.4C9.3 27.4 4.1 22.3 4.3 15.7 4.5 9.2 9.6 4.1 16.4 4.2Z",
    warn: "M16 4.8 27.6 26.4H4.6L16 4.8Z",
    error: "M7.5 7.2 24.8 24.6M24.6 7.4 7.4 24.8",
    off: "M8.5 16.2h15",
    pending: "M8.5 16.2h15",
  }[status];
  return (
    <svg className={`mark mark--${status}${small ? " mark--small" : ""}`} viewBox="0 0 32 32" aria-hidden="true" focusable="false">
      <path d={path} />
    </svg>
  );
}

/** 전체 결과 도장 — 이 화면의 주인공. 새 결과마다 key 가 바뀌어 한 번 찍히는 움직임이 다시 나옵니다. */
function Stamp({ report }: { report: IntegrationReport | null }) {
  if (!report) {
    return (
      <div className="stamp stamp--pending" aria-hidden="true">
        <span className="stamp__word">점검 전</span>
      </div>
    );
  }
  const [word, count] = stampText(report);
  return (
    <div key={report.checked_at} className={`stamp stamp--${report.overall}`}>
      <span className="stamp__word">{word}</span>
      {count && <span className="stamp__count">{count}</span>}
    </div>
  );
}

function stampText(report: IntegrationReport): [string, string | null] {
  if (report.overall === "ok") return ["모두 정상", null];
  if (report.overall === "warn") return ["확인 필요", `${report.counts.warn}곳`];
  return ["문제 있음", `${report.counts.error}곳`];
}

function formatTime(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

function formatMs(ms: number): string {
  if (ms < 1) return "1ms 미만";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}초` : `${Math.round(ms)}ms`;
}
