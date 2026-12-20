/**
 * 두 게시판(「웹크롤러」 수집한 글 · 「공공 데이터」 저장한 공공 데이터)이 함께 쓰는 '데이터 활용' 칸(2026-12-20).
 *
 * - 서버가 준 usage_labels(화면 이름)를 그대로 보여 줍니다. 없으면 usage_type(코드)를 아래 이름표로 바꿉니다.
 * - '이용 확인 상태'(권리 — 퍼블릭 도메인·이용허락 등)와는 다른 칸입니다. 여기는 '어디에 쓰였는지'만.
 * - 서비스 화면(오늘의 문장·무슨 그림일까?)에 실제로 쓰인 것은 점(●)으로 구분해 색만으로 뜻을 전하지 않습니다.
 */

/** 코드 → 화면 이름(백엔드 app/db/data_usage.py 의 USAGE_TYPES 와 같은 순서·같은 이름). */
export const DATA_USE_NAMES: Record<string, string> = {
  quote_answer: "오늘의 문장 - AI 답변",
  quote_pool: "오늘의 문장 - 추천 후보",
  quote_reference: "오늘의 문장 - '참고'",
  drawing_answer: "무슨 그림일까? - AI 답변",
  drawing_reference: "무슨 그림일까? - '참고'",
  crawler_discovery: "웹크롤러 - 출처 찾기",
  integration: "연동 상태 - 점검",
  proxy: "Open API 조회",
  agent: "MCP·AI 에이전트",
  warmup: "'참고' 예열",
};

const SERVICE_PREFIXES = ["오늘의 문장", "무슨 그림일까?"];

/** 게시판 필터에 쓰는 '데이터 활용' 선택지(게시판마다 실제로 생길 수 있는 것만). */
export const CRAWLER_DATA_USES = ["quote_answer", "quote_pool"] as const;
export const PUBLIC_DATA_USES = [
  "quote_answer",
  "quote_pool",
  "quote_reference",
  "drawing_reference",
  "crawler_discovery",
  "warmup",
  "proxy",
  "agent",
] as const;

export function dataUseNames(codes?: string[], labels?: string[]): string[] {
  if (labels && labels.length) return labels;
  return (codes ?? []).map((code) => DATA_USE_NAMES[code] ?? code);
}

export function DataUseCell({ codes, labels, empty = "아직 안 씀" }: { codes?: string[]; labels?: string[]; empty?: string }) {
  const names = dataUseNames(codes, labels);
  if (!names.length) return <span className="data-use data-use--none">{empty}</span>;
  return (
    <ul className="data-use">
      {names.map((name) => {
        const service = SERVICE_PREFIXES.some((prefix) => name.startsWith(prefix));
        return (
          <li key={name} className={service ? "data-use__item data-use__item--service" : "data-use__item"}>
            {service && (
              <span className="data-use__dot" aria-hidden="true">
                ●
              </span>
            )}
            {name}
          </li>
        );
      })}
    </ul>
  );
}
