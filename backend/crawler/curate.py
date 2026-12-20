"""후보 문장 AI 1차 선별·사람 검토 CLI(2026-12-20) — 수집한 문장을 '오늘의 문장' 추천 후보로.

자동 실행: 웹크롤러 자동 수집 스케줄러가 수집 시간대의 빈 칸(작품 찾기·원문 대조 뒤)에
``python -m crawler.curate --mysql --trigger schedule --run-id N --limit 120 --result-file …`` 로 실행합니다.

사용:
    python -m crawler.curate --mysql                      # 선별 1회(AI 판정 최대 CURATION_PER_RUN 문장)
    python -m crawler.curate --mysql --offline            # LLM 없이 규칙 판정(개발·오프라인 재현)
    python -m crawler.curate list --stage promoted        # 사람 검토 대기(추천 후보 등록, 사람 검토 전)
    python -m crawler.curate approve Q10003 --by 검토자    # 사람 승인 → human_reviewed
    python -m crawler.curate reject Q10003 --by 검토자 --reason "맥락 없으면 오해"
    python -m crawler.curate export --out reports/curation_review.csv   # 검토 시트(docs/templates/CURATION_REVIEW_SHEET.md)

종료 코드: 0 성공 · 1 실패 · 143 멈춤 신호(자동 수집 시간 제한·06:00)
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
from pathlib import Path
from typing import Any

from crawler.signals import STOP_EXIT_CODE, CrawlStopped, install_stop_handlers
from crawler.status import now_iso, record, short_error, write_result

logger = logging.getLogger("crawler.curate")
ROOT = Path(__file__).resolve().parents[1]
QUOTE_ID = re.compile(r"^Q1\d{4}$")
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: Any) -> str:
    """CSV 수식 주입 방지(엑셀이 =·+·-·@ 로 시작하는 칸을 수식으로 실행하지 않게 앞에 ' 를 붙임)."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA) else text


def _pool() -> Any:
    """MySQL 풀(설정은 .env·환경 변수 — 비밀번호는 로그에 남기지 않음)."""
    from app.core.config import get_settings
    from app.db.mysql import MySQLPool

    return MySQLPool.instance(get_settings())


def cmd_run(args: argparse.Namespace) -> int:
    """선별 1회."""
    from app.core.config import get_settings
    from crawler.curation.pipeline import run_curation

    run: dict[str, Any] = {"started_at": now_iso(), "ok": False, "trigger": args.trigger, "error": None}
    try:
        if not args.mysql:
            run["skipped"] = "--mysql 없이 실행해 후보 문장을 읽을 곳이 없어요(선별은 MySQL 에서만)."
            run["ok"] = True
            return 0
        run_curation(get_settings(), _pool(), limit=args.limit, offline=args.offline, run_id=args.run_id,
                     max_seconds=args.max_seconds, result=run)
        run["ok"] = True
        return 0
    except CrawlStopped:
        run["error"] = "멈춤 신호로 선별을 멈췄어요(판정한 만큼은 저장함)."
        logger.warning("후보 선별 중단(멈춤 신호)")
        return STOP_EXIT_CODE
    except Exception as exc:
        run["error"] = short_error(exc)
        logger.exception("후보 선별 실패")
        return 1
    finally:
        final = {**run, "finished_at": now_iso()}
        record("curate", final)
        if args.result_file:
            write_result(args.result_file, final)


def cmd_list(args: argparse.Namespace) -> int:
    """검토 목록 출력."""
    from crawler.curation.store import CurationRepository

    try:
        repo = CurationRepository(_pool())
        rows = repo.reviews(args.stage, args.limit)
        print(json.dumps(repo.stage_counts(), ensure_ascii=False))
        for r in rows:
            print(f"{r['quote_id'] or '-':7} {r['stage']:14} {float(r['score'] or 0):.2f} "
                  f"{str(r['raw_text'])[:60]} — {r['author'] or ''}「{r['work_title'] or ''}」")
        return 0
    except Exception:
        logger.exception("검토 목록 조회 실패")
        return 1
    finally:
        logger.info("검토 목록 stage=%s", args.stage)


def cmd_decide(args: argparse.Namespace) -> int:
    """사람 승인·제외."""
    from crawler.curation.store import CurationRepository

    try:
        if not QUOTE_ID.match(args.quote_id):
            print("수집 문장 ID(Q10001~Q19999)만 승인·제외할 수 있어요.")
            return 1
        repo = CurationRepository(_pool())
        ok = (repo.approve(args.quote_id, args.by) if args.command == "approve"
              else repo.reject(args.quote_id, args.by, args.reason or "사람 검토 제외"))
        print(("승인" if args.command == "approve" else "제외") + (" 완료" if ok else " — 그런 문장이 없어요"))
        return 0 if ok else 1
    except Exception:
        logger.exception("검토 결정 저장 실패")
        return 1
    finally:
        logger.info("검토 결정 %s %s by=%s", args.command, args.quote_id, args.by)


def cmd_export(args: argparse.Namespace) -> int:
    """검토 시트(CSV, UTF-8 BOM — 엑셀에서 바로 열림)."""
    from crawler.curation.models import REASON_LABELS, STAGE_LABELS
    from crawler.curation.store import CurationRepository

    try:
        rows = CurationRepository(_pool()).reviews(args.stage, args.limit)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["quote_id", "후보 번호", "단계", "사유", "AI 점수", "문장", "작가", "작품", "출처 주소",
                             "주제", "메시지", "뜻(AI 초안)", "어울리는 상황(AI 초안)", "검토 결과(승인/제외)", "검토 의견"])
            for r in rows:
                labels = r.get("labels")
                labels = json.loads(labels) if isinstance(labels, str | bytes) else (labels or {})
                why = ", ".join(REASON_LABELS.get(c, c) for c in str(r.get("reason") or "").split(",") if c)
                writer.writerow([safe_cell(v) for v in (
                    r.get("quote_id"), r["candidate_id"], STAGE_LABELS.get(r["stage"], r["stage"]), why,
                    f"{float(r['score']):.2f}" if r.get("score") is not None else "", r["raw_text"], r.get("author"),
                    r.get("work_title"), r.get("source_url"), " ".join(labels.get("topics", [])),
                    " ".join(labels.get("messages", [])), labels.get("meaning", ""),
                    " / ".join(labels.get("situations", [])), "", "")])
        print(f"검토 시트 {len(rows)}행 → {args.out}")
        return 0
    except Exception:
        logger.exception("검토 시트 만들기 실패")
        return 1
    finally:
        logger.info("검토 시트 stage=%s", args.stage)


def build_parser() -> argparse.ArgumentParser:
    """명령줄 해석기."""
    parser = argparse.ArgumentParser(description="후보 문장 AI 1차 선별·사람 검토")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "list", "approve", "reject", "export"])
    parser.add_argument("quote_id", nargs="?", default="")
    parser.add_argument("--mysql", action="store_true", help="MySQL 의 후보 문장을 선별(필수)")
    parser.add_argument("--offline", action="store_true", help="LLM 을 부르지 않고 규칙 판정(개발·오프라인 재현)")
    parser.add_argument("--limit", type=int, default=None, help="AI 판정할 문장 수 상한(기본 CURATION_PER_RUN)")
    parser.add_argument("--max-seconds", type=float, default=480.0, help="이 시간이 지나면 새 판정을 시작하지 않음")
    parser.add_argument("--run-id", type=int, default=None, help="자동 수집 실행 번호(crawl_runs.run_id)")
    parser.add_argument("--trigger", choices=["cli", "schedule", "startup", "manual"], default="cli")
    parser.add_argument("--result-file", type=Path, default=None, help="실행 결과 JSON(자동 수집 스케줄러가 읽음)")
    parser.add_argument("--stage", default=None, help="list·export: 단계(promoted·needs_human·passed …)")
    parser.add_argument("--by", default="reviewer", help="approve·reject: 검토자 이름")
    parser.add_argument("--reason", default="", help="reject: 제외 사유")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "curation_review.csv")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    args = build_parser().parse_args(argv)
    if args.limit is None and args.command in {"list", "export"}:
        args.limit = 200
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_stop_handlers()
    if args.command == "run":
        return cmd_run(args)
    if args.command == "list":
        return cmd_list(args)
    if args.command == "export":
        return cmd_export(args)
    return cmd_decide(args)


if __name__ == "__main__":
    raise SystemExit(main())
