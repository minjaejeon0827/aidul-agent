// 말소리 감지와 '한마디' 나누기.
// gpt-live-transcribe 는 말이 끝난 것을 서버가 알아채지 않으므로(공식 문서: 화면 쪽 VAD 필요) 화면이 끝을 정합니다.

export type TurnEvent = "start" | "end" | null;
const WINDOW = 40; // 최근 4초로 주변 소음을 가늠

/**
 * 소리 크기로 말의 시작·끝을 찾습니다. 최근 4초 중 조용한 쪽(하위 20%)을 주변 소음으로 보고 기준을 바꿉니다(교실·집).
 * endMs: 이만큼 조용하면 한마디가 끝난 것으로 봄. 아이는 말하다 오래 쉬어서 그림 놀이는 더 길게 둡니다.
 */
export class TurnDetector {
  private levels: number[] = [0.003];
  private loud = 0;
  private quietMs = 0;
  speaking = false;

  constructor(private readonly endMs: number) {}

  get threshold(): number {
    const sorted = [...this.levels].sort((a, b) => a - b);
    const noise = sorted[Math.floor(sorted.length * 0.2)] ?? 0;
    return Math.min(0.04, Math.max(0.008, noise * 3));
  }

  push(level: number, ms: number): TurnEvent {
    this.levels = [...this.levels, level].slice(-WINDOW);
    const threshold = this.threshold;
    if (!this.speaking) {
      this.loud = level >= threshold ? this.loud + 1 : 0;
      if (this.loud < 2) return null; // 딱 소리·기침 한 번은 말이 아님
      this.speaking = true;
      this.quietMs = 0;
      return "start";
    }
    this.quietMs = level >= threshold * 0.6 ? 0 : this.quietMs + ms; // 말끝이 작아져도 끊지 않게 기준을 낮춤
    if (this.quietMs < this.endMs) return null;
    this.reset();
    return "end";
  }

  reset(): void {
    this.speaking = false;
    this.loud = 0;
    this.quietMs = 0;
  }
}

/** 받아쓴 글을 넣을 칸. */
export type VoiceSink = { id: string; read: () => string; write: (value: string) => void; max: number };
type Draft = { sink: VoiceSink; base: string; turns: { key: string; text: string }[]; last: string };

const glue = (left: string, right: string) => (left && right && !/\s$/.test(left) ? `${left} ${right}` : left + right);

/**
 * 받아쓴 글을 입력 칸에 넣습니다. 말하는 동안 글이 계속 바뀌므로 '말로 넣은 부분'만 바꿔 쓰고 앞의 글은 그대로 둡니다.
 * - 한마디가 시작될 때 고른 칸에 끝까지 넣습니다(중간에 다른 칸을 눌러도 섞이지 않음).
 * - 사용자가 칸을 직접 고치거나 비우면(보내기) 그때까지의 한마디는 더 건드리지 않습니다 — 손으로 고친 글이 우선.
 */
export class TurnWriter {
  private drafts = new Map<string, Draft>();
  private owner = new Map<string, string>(); // 한마디 → 칸
  private closed = new Set<string>();

  constructor(private readonly target: () => VoiceSink | null) {}

  write(key: string, text: string): void {
    if (this.closed.has(key)) return;
    const known = this.owner.get(key);
    let draft = known ? this.drafts.get(known) : undefined;
    if (!draft) {
      const sink = this.target();
      if (!sink) return;
      draft = this.drafts.get(sink.id);
      if (draft && draft.sink.read() !== draft.last) {
        this.close(draft);
        draft = undefined;
      }
      if (!draft) {
        const base = sink.read();
        draft = { sink, base, turns: [], last: base };
        this.drafts.set(sink.id, draft);
      }
      this.owner.set(key, sink.id);
      draft.turns.push({ key, text: "" });
    }
    if (draft.sink.read() !== draft.last) {
      this.close(draft);
      return;
    }
    for (const turn of draft.turns) if (turn.key === key) turn.text = text;
    draft.last = draft.turns.reduce((all, turn) => glue(all, turn.text), draft.base).slice(0, draft.sink.max);
    draft.sink.write(draft.last);
  }

  /** 지금까지의 한마디를 모두 닫습니다(보낸 뒤 늦게 온 글이 새 칸에 들어가지 않게). */
  seal(): void {
    [...this.drafts.values()].forEach((draft) => this.close(draft));
  }

  private close(draft: Draft): void {
    draft.turns.forEach((turn) => this.closed.add(turn.key));
    this.drafts.delete(draft.sink.id);
  }
}

/** 그림 놀이에서 "맞았어"·"아니야"만 말한 경우. 정답 칸에 적지 않고 누를 버튼을 알려 줍니다(잘못 들으면 놀이가 끝나 버리므로 대신 누르지 않음). */
export function quickReplyOf(text: string): "correct" | "wrong" | null {
  const said = text.replace(/[\s.,!?~…]/g, "");
  if (/^(응|어|네|예|우와|와)?(맞아|맞았어|맞아요|맞았어요|맞췄어|맞췄어요|맞혔어|정답|정답이야|딩동댕)+$/.test(said)) return "correct";
  if (/^(아니|땡)?(아니야|아니|아냐|아니에요|틀렸어|틀렸어요|땡)+$/.test(said)) return "wrong";
  return null;
}
