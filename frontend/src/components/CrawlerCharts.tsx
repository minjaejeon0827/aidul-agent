import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent, type RefObject } from "react";

/* 웹크롤러 탭 차트 — 라이브러리 없이 SVG 로 그립니다(새 의존성·CSP 예외 없음).
   규칙: 조각·선의 색은 '그 대상'을 따라갑니다(순위가 아니라 API·사유 이름). 글자는 잉크색만 쓰고,
   색은 옆의 표식(점·짧은 선)이 맡습니다. 모든 값은 범례·표로도 읽을 수 있어 툴팁은 거들기만 합니다. */

export type Slice = { key: string; label: string; value: number; color: string; detail?: string };

const TAU = Math.PI * 2;

function arcPath(cx: number, cy: number, r: number, inner: number, start: number, end: number): string {
  const large = end - start > Math.PI ? 1 : 0;
  const p = (radius: number, angle: number) => `${cx + radius * Math.sin(angle)} ${cy - radius * Math.cos(angle)}`;
  return [
    `M ${p(r, start)}`,
    `A ${r} ${r} 0 ${large} 1 ${p(r, end)}`,
    `L ${p(inner, end)}`,
    `A ${inner} ${inner} 0 ${large} 0 ${p(inner, start)}`,
    "Z",
  ].join(" ");
}

export function formatCount(value: number): string {
  return value.toLocaleString("ko-KR");
}

function percent(value: number, total: number): string {
  if (!total) return "0%";
  const p = (value / total) * 100;
  return `${p < 1 && p > 0 ? "<1" : Math.round(p)}%`;
}

/** 도넛(파이) 차트: 부분이 전체에서 차지하는 몫. 조각 사이 2px 종이색 틈, 가운데에 합계. */
export function Donut({
  slices,
  title,
  centerLabel,
  size = 132,
}: {
  slices: Slice[];
  title: string;
  centerLabel: string;
  size?: number;
}) {
  const [hover, setHover] = useState<string | null>(null);
  const shown = slices.filter((s) => s.value > 0);
  const total = shown.reduce((sum, s) => sum + s.value, 0);
  const cx = size / 2;
  const r = size / 2 - 2;
  const inner = r - 18;
  const gap = shown.length > 1 ? 2 / r : 0; // 2px 틈(호의 길이 → 각도)
  let angle = 0;
  const active = shown.find((s) => s.key === hover);
  const summary = shown.length
    ? `${title}: ${shown.map((s) => `${s.label} ${formatCount(s.value)}건(${percent(s.value, total)})`).join(", ")}`
    : `${title}: 기록 없음`;
  return (
    <figure className="donut" style={{ width: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} width={size} height={size} role="img" aria-label={summary}>
        {!total && <circle cx={cx} cy={cx} r={r - 9} className="donut__empty" strokeWidth={18} fill="none" />}
        {total > 0 && shown.length === 1 && (
          <circle
            cx={cx}
            cy={cx}
            r={r - 9}
            fill="none"
            stroke={shown[0]!.color}
            strokeWidth={18}
            onPointerEnter={() => setHover(shown[0]!.key)}
            onPointerLeave={() => setHover(null)}
          />
        )}
        {total > 0 &&
          shown.length > 1 &&
          shown.map((s) => {
            const start = angle;
            angle += (s.value / total) * TAU;
            const a0 = start + gap / 2;
            const a1 = Math.max(angle - gap / 2, a0 + 0.001);
            return (
              <path
                key={s.key}
                d={arcPath(cx, cx, r, inner, a0, a1)}
                fill={s.color}
                className={hover && hover !== s.key ? "donut__slice donut__slice--dim" : "donut__slice"}
                onPointerEnter={() => setHover(s.key)}
                onPointerLeave={() => setHover(null)}
              />
            );
          })}
        <text x={cx} y={cx - 2} textAnchor="middle" className="donut__total">
          {formatCount(active ? active.value : total)}
        </text>
        <text x={cx} y={cx + 16} textAnchor="middle" className="donut__caption">
          {active ? percent(active.value, total) : centerLabel}
        </text>
      </svg>
      {active && (
        <figcaption className="chart-tip chart-tip--inline" aria-hidden="true">
          <strong>{formatCount(active.value)}건</strong> {active.label}
        </figcaption>
      )}
    </figure>
  );
}

/** 범례(표식 + 이름 + 값). 색은 표식이, 글자는 잉크색이 맡습니다. */
export function Legend({ slices, total }: { slices: Slice[]; total: number }) {
  return (
    <ul className="legend">
      {slices.map((s) => (
        <li key={s.key} className={s.value ? "legend__row" : "legend__row legend__row--zero"}>
          <span className="legend__key" style={{ background: s.color }} aria-hidden="true" />
          <span className="legend__name">
            {s.label}
            {s.detail && <span className="legend__detail">{s.detail}</span>}
          </span>
          <span className="legend__value">
            {formatCount(s.value)}
            <span className="legend__share">{s.value ? percent(s.value, total) : ""}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** 결과 막대(성공·실패·건너뜀): 한 전체를 나눈 얇은 막대 + ○ × – 표식과 숫자. */
export function OutcomeBar({
  label,
  success,
  failure,
  skipped,
}: {
  label: string;
  success: number;
  failure: number;
  skipped?: number;
}) {
  const parts = [
    { key: "ok", value: success, text: "성공" },
    { key: "fail", value: failure, text: "실패" },
    ...(skipped !== undefined ? [{ key: "skip", value: skipped, text: "건너뜀" }] : []),
  ];
  const total = parts.reduce((sum, p) => sum + p.value, 0);
  return (
    <div className="outcome">
      <p className="outcome__label">{label}</p>
      <div
        className="outcome__bar"
        role="img"
        aria-label={`${label}: ${parts.map((p) => `${p.text} ${formatCount(p.value)}건`).join(", ")}`}
      >
        {total === 0 && <span className="outcome__part outcome__part--none" style={{ flexGrow: 1 }} />}
        {parts
          .filter((p) => p.value > 0)
          .map((p) => (
            <span key={p.key} className={`outcome__part outcome__part--${p.key}`} style={{ flexGrow: p.value }} />
          ))}
      </div>
      <ul className="outcome__counts">
        {parts.map((p) => (
          <li key={p.key} className={`outcome__count outcome__count--${p.key}`}>
            <OutcomeMark kind={p.key} />
            {p.text} <strong>{formatCount(p.value)}</strong>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** 공책 채점 표식: 성공 ○, 실패 ×, 건너뜀 – (색에 기대지 않도록 모양으로도 구분). */
export function OutcomeMark({ kind }: { kind: string }) {
  return (
    <svg viewBox="0 0 16 16" className={`omark omark--${kind}`} aria-hidden="true">
      {kind === "ok" && <circle cx="8" cy="8" r="5.5" />}
      {kind === "fail" && <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" />}
      {kind === "skip" && <path d="M3.5 8h9" />}
    </svg>
  );
}

// ── 선 그래프 ────────────────────────────────────────────────
export type Series = { key: string; label: string; color: string; values: number[] };

/** 눈금 4칸이 모두 정수가 되는 최댓값(건수 그래프라 2.5 같은 눈금은 쓰지 않음). */
export function niceMax(value: number): number {
  const raw = Math.max(value, 1) / 4;
  const pow = 10 ** Math.floor(Math.log10(raw));
  for (const mult of [1, 2, 2.5, 3, 5, 10]) {
    const step = Math.max(1, mult * pow);
    if (step >= raw && Number.isInteger(step)) return step * 4;
  }
  return Math.ceil(raw) * 4;
}

function useWidth<T extends HTMLElement>(fallback: number): [RefObject<T | null>, number] {
  const ref = useRef<T | null>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const next = Math.round(entries[0]?.contentRect.width ?? fallback);
      if (next > 0) setWidth(next);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [fallback]);
  return [ref, width];
}

/** 월별 선 그래프(한 축). 마우스·키보드(←→)로 달을 고르면 세로선과 함께 그달의 모든 값을 보여 줍니다. */
export function TrendChart({
  title,
  labels,
  months,
  series,
  active,
  onActive,
}: {
  title: string;
  labels: string[];
  months: string[];
  series: Series[];
  active: number | null;
  onActive: (index: number | null) => void;
}) {
  const [wrapRef, width] = useWidth<HTMLDivElement>(520);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const titleId = useId();
  const height = 200;
  const pad = { top: 12, right: 16, bottom: 26, left: 40 };
  const plotW = Math.max(width - pad.left - pad.right, 120);
  const plotH = height - pad.top - pad.bottom;
  const visible = series.filter((s) => !hidden.has(s.key));
  const max = niceMax(Math.max(0, ...visible.flatMap((s) => s.values)));
  const ticks = [0, max / 4, max / 2, (max * 3) / 4, max];
  const n = labels.length;
  const labelStep = Math.max(1, Math.ceil((n * 40) / plotW)); // 글자가 겹치지 않게 마지막 달부터 거꾸로 건너뜀
  const x = (i: number) => pad.left + (n <= 1 ? plotW / 2 : (i / (n - 1)) * plotW);
  const y = (v: number) => pad.top + plotH - (v / max) * plotH;

  function pick(event: PointerEvent<SVGRectElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const ratio = box.width ? (event.clientX - box.left) / box.width : 0;
    onActive(Math.min(n - 1, Math.max(0, Math.round(ratio * (n - 1)))));
  }

  function keys(event: KeyboardEvent<SVGRectElement>) {
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      event.preventDefault();
      const step = event.key === "ArrowRight" ? 1 : -1;
      onActive(Math.min(n - 1, Math.max(0, (active ?? (step > 0 ? -1 : n)) + step)));
    } else if (event.key === "Escape") {
      onActive(null);
    }
  }

  function toggle(key: string) {
    setHidden((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else if (series.length - next.size > 1) next.add(key); // 마지막 한 줄은 끌 수 없음
      return next;
    });
  }

  // 툴팁은 세로선 옆(오른쪽 절반이면 왼쪽)에 두어 그달의 점을 가리지 않게
  const tipLeft =
    active === null ? 0 : x(active) > width / 2 ? Math.max(x(active) - 162, 0) : Math.min(x(active) + 12, Math.max(width - 150, 0));
  return (
    <figure className="trend" aria-labelledby={titleId}>
      <figcaption id={titleId} className="trend__title">
        {title}
      </figcaption>
      <div className="trend__legend" role="group" aria-label={`${title} 범례(누르면 선 숨기기·보이기)`}>
        {series.map((s) => (
          <button
            key={s.key}
            type="button"
            className="trend__key"
            aria-pressed={!hidden.has(s.key)}
            onClick={() => toggle(s.key)}
          >
            <span className="trend__swatch" style={{ background: s.color }} aria-hidden="true" />
            {s.label}
          </button>
        ))}
      </div>
      <div className="trend__plot" ref={wrapRef}>
        <svg width={width} height={height} aria-hidden="true">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={pad.left} x2={pad.left + plotW} y1={y(t)} y2={y(t)} className={t ? "trend__grid" : "trend__base"} />
              <text x={pad.left - 8} y={y(t) + 4} textAnchor="end" className="trend__tick">
                {formatCount(t)}
              </text>
            </g>
          ))}
          {labels.map((label, i) =>
            (n - 1 - i) % labelStep === 0 ? (
              <text key={label} x={x(i)} y={height - 6} textAnchor="middle" className="trend__tick">
                {label}
              </text>
            ) : null,
          )}
          {active !== null && <line x1={x(active)} x2={x(active)} y1={pad.top} y2={pad.top + plotH} className="trend__cross" />}
          {visible.map((s) => (
            <g key={s.key}>
              <polyline
                points={s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")}
                fill="none"
                stroke={s.color}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
              <circle cx={x(n - 1)} cy={y(s.values[n - 1] ?? 0)} r={4} fill={s.color} className="trend__dot" />
              {active !== null && <circle cx={x(active)} cy={y(s.values[active] ?? 0)} r={4} fill={s.color} className="trend__dot" />}
            </g>
          ))}
        </svg>
        <svg width={width} height={height} className="trend__hit">
          <rect
            x={pad.left - 12}
            y={0}
            width={plotW + 24}
            height={height}
            fill="transparent"
            tabIndex={0}
            role="slider"
            aria-label={`${title} — 달 고르기(←→)`}
            aria-valuemin={0}
            aria-valuemax={n - 1}
            aria-valuenow={active ?? n - 1}
            aria-valuetext={
              active !== null
                ? `${months[active]}: ${visible.map((s) => `${s.label} ${formatCount(s.values[active] ?? 0)}`).join(", ")}`
                : "달을 고르지 않음"
            }
            onPointerMove={pick}
            onPointerLeave={() => onActive(null)}
            onKeyDown={keys}
            onBlur={() => onActive(null)}
          />
        </svg>
        {active !== null && (
          <div className="chart-tip" style={{ left: tipLeft }} aria-hidden="true">
            <p className="chart-tip__head">{months[active]}</p>
            {visible.map((s) => (
              <p key={s.key} className="chart-tip__row">
                <span className="chart-tip__line" style={{ background: s.color }} />
                <strong>{formatCount(s.values[active] ?? 0)}</strong>
                <span>{s.label}</span>
              </p>
            ))}
          </div>
        )}
      </div>
      <details className="table-view">
        <summary>표로 보기</summary>
        <div className="table-view__scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">달</th>
                {series.map((s) => (
                  <th key={s.key} scope="col">
                    {s.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {months.map((m, i) => (
                <tr key={m}>
                  <th scope="row">{m}</th>
                  {series.map((s) => (
                    <td key={s.key}>{formatCount(s.values[i] ?? 0)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
