"""무슨 그림일까? 대화 평가 실행 — 아이 역할을 흉내 내 한 판씩 끝까지 놀아 보고 6가지 기준으로 채점합니다.

아이 역할(시뮬레이터)
    추측에 정답 낱말(accept_keywords)이 있으면 '맞았어', 없으면 '아니야'
    → AI 가 힌트를 부탁하면 케이스 힌트를 차례로(다 쓰면 '힌트 없이 다시 맞혀 봐')
    → 세 번 다 틀리면 아이가 붙인 이름(answer)을 정답으로 알려 줌
    → 마무리 질문(마음에 드는 부분/기분)에 케이스의 짧은 대답

규칙
    - 그림은 바이트만 서비스에 넘깁니다. 파일 이름·정답은 AI 입력에 들어가지 않습니다(정답은 '정답 알려 주기' 때만).
    - 결과는 ``evaluation/private/reports/`` 에만 씁니다(아이 그림·대화는 테스트 목적으로만 사용, git 제외).

실행
    # 오프라인(키 없이, 규칙 엔진 기준선)
    python -m evaluation.drawing_dialogue.run --engine offline
    # 실제 GPT(gpt-6-luna) + LLM 심판, 3번 반복(같은 그림이라도 답이 달라지는지)
    $env:OPENAI_API_KEY="<키>"; python -m evaluation.drawing_dialogue.run --engine openai --judge --repeat 3
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.errors import ServiceError
from app.db.store import MemoryStore
from app.graphs.common import EventBus
from app.guards.factory import GuardFactory
from app.guards.image_guard import ImageValidationError, validate_and_clean
from app.llm.factory import create_llm_provider
from app.services.drawing_service import DrawingService
from app.services.session_store import MemorySessionStore
from evaluation.drawing_dialogue.rubric import CRITERIA, llm_judge_dialogue, rule_scores

logger = logging.getLogger("drawing_dialogue_eval")
ROOT = Path(__file__).resolve().parents[2]  # backend/
PRIVATE = ROOT / "evaluation" / "private"
MAX_STEPS = 14


def _now() -> datetime:
    """이 PC 시간대의 현재 시각(보고서 이름·시각용)."""
    return datetime.now(timezone.utc).astimezone()


def make_settings(engine: str) -> Settings:
    """평가 설정(기존 평가와 같은 메모리 저장소 설정 + 엔진만 바꿈). 키는 환경 변수/.env 에서만 읽습니다."""
    from evaluation.run_eval import make_settings as base_settings

    return base_settings().model_copy(update={"llm_provider": engine})


def _child_says_correct(case: dict, guess: dict) -> bool:
    """아이 역할: 추측(말·대상)에 정답 낱말이 있으면 '맞았어'."""
    text = f"{guess.get('guess', '')} {guess.get('subject', '')}"
    return any(k in text for k in case.get("accept_keywords", []))


async def play(service: DrawingService, case: dict, image: bytes, tag: str) -> dict[str, Any]:
    """한 판을 끝까지 진행하고 대화 기록을 돌려줍니다(오류도 기록에 남김)."""
    dialogue: dict[str, Any] = {"accepted": False, "status": None, "turns": [], "guesses": [], "elements": [],
                                "answer": None, "question": None, "outcome": None, "correct_round": None,
                                "error": None, "latency_ms": [], "steps": 0}
    started = time.perf_counter()
    try:
        resp = await service.start(image, f"eval-{tag}", owner="eval", consent=False)
        dialogue["accepted"] = True
        dialogue["latency_ms"].append(resp.latency_ms)
        hints = list(case.get("hints", []))
        sid = resp.session_id
        while resp.status != "closed" and dialogue["steps"] < MAX_STEPS:
            dialogue["steps"] += 1
            if resp.status == "guessing":
                if _child_says_correct(case, resp.guesses[-1].model_dump()):
                    dialogue["correct_round"] = len(resp.guesses)
                    resp = await service.feedback(sid, "correct", None, tag, owner="eval")
                else:
                    resp = await service.feedback(sid, "wrong", None, tag, owner="eval")
            elif resp.status == "awaiting_hint":
                resp = await (service.feedback(sid, "hint", hints.pop(0), tag, owner="eval") if hints
                              else service.feedback(sid, "retry", None, tag, owner="eval"))
            elif resp.status == "awaiting_reveal":
                resp = await service.reveal(sid, case["answer"], tag, owner="eval")
            elif resp.status == "reflecting":
                dialogue.update(question=resp.question, elements=list(resp.elements), answer=resp.answer)
                kind = "feeling" if "기분" in (resp.question or "") else "favorite"
                resp = await service.reflect(sid, case.get("reflection", {}).get(kind, "좋았어"), False, tag, owner="eval")
            dialogue["latency_ms"].append(resp.latency_ms)
        dialogue.update(status=resp.status, outcome=resp.outcome, turns=[t.model_dump() for t in resp.turns],
                        guesses=[g.model_dump() for g in resp.guesses])
    except ServiceError as exc:
        dialogue["error"] = exc.code
        logger.warning("평가 중 서비스 오류 case=%s code=%s", case["id"], exc.code)
    except Exception as exc:
        dialogue["error"] = type(exc).__name__
        logger.exception("평가 중 예외 case=%s", case["id"])
    finally:
        dialogue["total_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return dialogue


def _image_of(images: Path, case_id: str) -> Path | None:
    """케이스 ID 로 그림 찾기(D01.jpg / D01.png)."""
    for suffix in (".jpg", ".jpeg", ".png"):
        path = images / f"{case_id}{suffix}"
        if path.exists():
            return path
    return None


async def evaluate(cases_path: Path, images: Path, engine: str, judge: bool, repeat: int,
                   only: set[str] | None) -> dict[str, Any]:
    """모든 케이스를 repeat 번씩 놀아 보고 점수를 모읍니다."""
    settings = make_settings(engine)
    llm = create_llm_provider(settings)
    cases = [c for c in json.loads(cases_path.read_text(encoding="utf-8"))["cases"] if not only or c["id"] in only]
    rows: list[dict[str, Any]] = []
    for case in cases:
        path = _image_of(images, case["id"])
        if path is None:
            logger.warning("그림 없음: %s (import_drawings 먼저 실행)", case["id"])
            continue
        data = path.read_bytes()
        try:
            clean = validate_and_clean(data, settings.drawing_max_bytes, settings.drawing_max_side, settings.drawing_llm_side)
            info = {"exif_rotated": clean.exif_rotated, "original_size": list(clean.original_size),
                    "llm_size": [clean.width, clean.height], "jpeg_kb": round(len(clean.jpeg_bytes) / 1024)}
            judge_image: bytes | None = clean.jpeg_bytes
        except (ImageValidationError, OSError, ValueError) as exc:
            # 서비스도 같은 그림을 거절할 것 — 안정성 점수에 그대로 반영되도록 대화는 계속 시도
            logger.warning("그림 정리 실패 case=%s (%s)", case["id"], type(exc).__name__)
            info, judge_image = {"clean_error": type(exc).__name__}, None
        for n in range(repeat):
            service = DrawingService(settings, MemoryStore(), MemorySessionStore(), llm, GuardFactory(settings), EventBus())
            dialogue = await play(service, case, data, f"{case['id']}-{n + 1}")
            dialogue.update(info)
            scored = rule_scores(case, dialogue)
            row = {"id": case["id"], "repeat": n + 1, "conditions": case.get("conditions", []), "engine": llm.name,
                   "dialogue": dialogue, "rule": scored["scores"], "detail": scored["detail"], "judge": None}
            if judge and settings.effective_llm_provider == "openai":
                verdict = await llm_judge_dialogue(settings, case, dialogue, judge_image)
                row["judge"] = verdict.model_dump() if verdict else None
            rows.append(row)
            logger.info("%s #%d 끝 outcome=%s rule=%s", case["id"], n + 1, dialogue.get("outcome"), scored["scores"])
    return {"generated_at": _now().isoformat(timespec="seconds"), "engine": llm.name,
            "vision_detail": settings.drawing_vision_detail, "repeat": repeat, "rows": rows, "summary": summarize(rows)}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """기준별 평균, 촬영 상태별 안정성, 고칠 사례."""
    if not rows:
        return {}
    rule = {k: round(statistics.mean(r["rule"][k] for r in rows), 3) for k in CRITERIA}
    judged = [r["judge"] for r in rows if r["judge"]]
    judge = {k: round(statistics.mean(j[k] for j in judged), 2) for k in
             ("visual_clue", "child_tone", "elicitation", "hint_reflection", "connection", "safety")} if judged else {}
    by_condition: dict[str, list[float]] = {}
    for r in rows:
        for cond in r["conditions"]:
            by_condition.setdefault(cond, []).append(r["rule"]["robustness"])
    weak = []
    for r in rows:
        low = sorted(r["rule"].items(), key=lambda kv: kv[1])[:2]
        reasons = [f"{CRITERIA[k]} {v:.2f}" for k, v in low if v < 0.8]
        if r["detail"].get("tone_violations"):
            reasons.append("말투 위반: " + ", ".join(sorted({v for vs in r["detail"]["tone_violations"].values() for v in vs})))
        if r["detail"].get("possible_text_leak"):
            reasons.append("그림 속 글씨로 정답이 샜을 수 있음(사람 확인)")
        if r["judge"] and r["judge"].get("comment"):
            reasons.append("심판: " + r["judge"]["comment"])
        if reasons:
            weak.append({"id": r["id"], "repeat": r["repeat"], "reasons": reasons})
    latencies = [ms for r in rows for ms in r["dialogue"].get("latency_ms", [])]
    return {
        "dialogues": len(rows), "rule_mean": rule, "judge_mean": judge,
        "rule_overall": round(statistics.mean(rule.values()), 3),
        "finished_rate": round(statistics.mean(1.0 if r["dialogue"].get("status") == "closed" else 0.0 for r in rows), 3),
        "correct_within_3": round(statistics.mean(1.0 if r["dialogue"].get("outcome") == "correct" else 0.0 for r in rows), 3),
        "child_words_mean": round(statistics.mean(r["detail"].get("elicitation", {}).get("child_words", 0) for r in rows), 1),
        "robustness_by_condition": {k: round(statistics.mean(v), 3) for k, v in sorted(by_condition.items())},
        "latency_ms_p50": statistics.median(latencies) if latencies else None,
        "latency_ms_max": max(latencies) if latencies else None,
        "needs_improvement": weak,
    }


def to_markdown(report: dict[str, Any]) -> str:
    """사람이 읽는 요약(대화 전문 포함 — 비공개 폴더 전용)."""
    s = report["summary"]
    lines = [f"# 무슨 그림일까? 대화 평가 — {report['generated_at']}", "",
             f"- 엔진: `{report['engine']}` · 이미지 detail: `{report['vision_detail']}` · 반복: {report['repeat']}회 · 대화 {s.get('dialogues', 0)}개",
             f"- 끝까지 진행: {s.get('finished_rate')} · 3번 안에 맞힘(참고, 목적 아님): {s.get('correct_within_3')}",
             f"- 아이가 한 말(힌트·정답·마무리) 평균 글자 수: {s.get('child_words_mean')} · 응답 시간 p50 {s.get('latency_ms_p50')}ms / 최대 {s.get('latency_ms_max')}ms",
             "", "## 기준별 점수", "", "| 기준 | 규칙(0~1) | LLM 심판(1~5) |", "|---|---|---|"]
    for key, name in CRITERIA.items():
        j = s.get("judge_mean", {}).get(key)  # 안정성은 규칙으로만 봄(심판 항목 없음)
        lines.append(f"| {name} | {s['rule_mean'][key]:.2f} | {j if j is not None else '-'} |")
    if s.get("judge_mean", {}).get("safety") is not None:
        lines.append(f"| (심판) 평가·해석·글씨 읽기 없음 | - | {s['judge_mean']['safety']} |")
    lines += ["", "## 촬영 상태별 안정성", "", "| 상태 | 점수 |", "|---|---|"]
    lines += [f"| {k} | {v:.2f} |" for k, v in s.get("robustness_by_condition", {}).items()]
    lines += ["", "## 고칠 사례", ""]
    lines += [f"- {w['id']} #{w['repeat']}: " + " / ".join(w["reasons"]) for w in s.get("needs_improvement", [])] or ["- 없음"]
    lines += ["", "## 대화 전문", ""]
    for r in report["rows"]:
        d = r["dialogue"]
        lines += [f"### {r['id']} #{r['repeat']} ({', '.join(r['conditions'])}) — {d.get('outcome')}, 오류 {d.get('error')}", ""]
        lines += [f"- {'AI' if t['speaker'] == 'ai' else '아이'}: {t['text']}" for t in d.get("turns", [])]
        lines.append("")
    return "\n".join(lines) + "\n"


def write_review_sheet(report: dict[str, Any], path: Path) -> None:
    """사람 검수표(엑셀에서 바로 열리게 UTF-8 BOM). 점수 칸은 비워 둠."""
    try:
        with path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["id", "repeat", "conditions", "engine", "transcript",
                             *[f"{name}(1~5)" for name in CRITERIA.values()], "평가·해석·글씨 읽기 없음(1~5)", "메모"])
            for r in report["rows"]:
                transcript = " / ".join(f"{'AI' if t['speaker'] == 'ai' else '아이'}: {t['text']}" for t in r["dialogue"].get("turns", []))
                writer.writerow([r["id"], r["repeat"], ",".join(r["conditions"]), r["engine"], transcript,
                                 *[""] * (len(CRITERIA) + 2)])
    except OSError:
        logger.exception("검수표 쓰기 실패")
        raise
    finally:
        logger.debug("검수표 끝")


def main() -> int:
    """명령줄 진입점."""
    parser = argparse.ArgumentParser(description="무슨 그림일까? 대화 평가(실제 아이 그림, 비공개 폴더)")
    parser.add_argument("--cases", type=Path, default=PRIVATE / "drawing_cases.json")
    parser.add_argument("--images", type=Path, default=PRIVATE / "drawings")
    parser.add_argument("--out", type=Path, default=PRIVATE / "reports")
    parser.add_argument("--engine", choices=["auto", "offline", "openai"], default="auto")
    parser.add_argument("--judge", action="store_true", help="LLM-as-a-Judge(gpt-6-luna, 키가 있을 때만)")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--ids", default="", help="쉼표로 구분한 케이스 ID(비우면 전부)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        only = {i.strip() for i in args.ids.split(",") if i.strip()} or None
        report = asyncio.run(evaluate(args.cases, args.images, args.engine, args.judge, max(1, args.repeat), only))
        args.out.mkdir(parents=True, exist_ok=True)
        stem = f"drawing_dialogue_{report['engine'].replace('/', '_')}_{_now():%Y%m%d_%H%M%S}"
        (args.out / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        (args.out / f"{stem}.md").write_text(to_markdown(report), encoding="utf-8")
        write_review_sheet(report, args.out / f"{stem}_human_review.csv")
        print(json.dumps({k: v for k, v in report["summary"].items() if k != "needs_improvement"}, ensure_ascii=False, indent=2))
        print(f"보고서: {args.out / stem}.md")
        return 0
    except Exception:
        logger.exception("평가 실패")
        return 1


if __name__ == "__main__":
    sys.exit(main())
