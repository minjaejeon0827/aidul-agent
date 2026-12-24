"""등록 문구 원문 대조 검증기.

목적: '실제로 존재하지 않는 문장을 만들어 내지 않는다'는 원칙을 데이터 단계에서 확인합니다.
quotes.json 의 각 문구에 대해 출처 페이지를 받아(robots·허용 호스트 준수) 원문이 실제로 있는지 대조합니다.

판정
- verified  : 원문(original_text 또는 text)이 출처 본문에 있음(유사도 ≥ 90)
- mismatch  : 페이지는 받았지만 원문을 찾지 못함 → 사람이 확인 후 수정·제외
- no_source : 대조할 쪽 없음(속담·보호 중인 원서 등) → 공신력 있는 판본을 사람이 지정
- unreachable : 확인 못 함(네트워크·정책, 또는 본문 대신 '로봇 확인' 화면이 옴) — '불일치'로 세지 않음

2026-12-24(「연동 상태」 웹크롤러 '확인 필요' — no_source 24, mismatch 22, verified 19):
- 불일치 22건 중 21건은 문장이 틀린 게 아니라 한문 고전을 ctext.org 에서 찾으려 한 탓이었습니다. 이 사이트는 자동 접속을
  금지하고 본문 대신 보안 확인 화면을 보냅니다. 막힌 곳을 우회하지 않고, 자동 접속이 허용된 위키문헌 쪽으로 옮겼습니다
  (data/quotes/verify_pages.json — quotes.json·화면 출처·검색 색인은 그대로).
- 나머지 1건(Q044)은 소설에서 말 사이에 "…," she murmured, "…" 가 끼어 있어 한 덩어리로 비교하면 달라 보였습니다.

사용:
    python -m crawler.verify_sources --out reports/source_verification.json
    python -m crawler.verify_sources --fixtures tests/fixtures/crawler   # 오프라인 재현
    python -m crawler.verify_sources --mysql                             # 판정을 MySQL quote_source_checks 에도 저장

실행이 끝나면 reports/crawler_status.json 의 verify_sources 구역에 판정 건수를 남깁니다(「연동 상태」 탭).

자동 실행: 웹 서버의 자동 수집 스케줄러가 수집 시간대(기본 00:00~06:00)에 하루 한 번
``--mysql --trigger schedule --result-file …`` 로 이 모듈을 별도 프로세스로 실행합니다.
판정은 문구(quote_id)마다 최신 1행으로 quote_source_checks 에 남고, quotes 테이블 자체는 바꾸지 않습니다
(서비스 노출 여부 servable 은 사람이 결정 — LABEL_GUIDELINE.md §1 ④~⑥).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from rapidfuzz import fuzz

from crawler.fetchers import FetchBlocked, FetchPolicy, HttpxFetcher
from crawler.run_crawl import _relative, fixture_server, load_config
from crawler.signals import STOP_EXIT_CODE, CrawlStopped, install_stop_handlers
from crawler.status import now_iso, record, short_error, write_result

logger = logging.getLogger("verify_sources")
ROOT = Path(__file__).resolve().parents[1]
THRESHOLD = 90.0
PAGES_PATH = ROOT / "data" / "quotes" / "verify_pages.json"
SPLIT_SCORE = 97.0  # 문장 사이에 말한 사람 설명이 끼어 있을 뿐 나머지는 그대로일 때
SPLIT_GAP = 40  # 끼어 있어도 되는 글자 수(띄어쓰기·부호 제외)
SPLIT_MIN_PART = 8  # 조각이 이보다 짧으면 우연히 맞을 수 있어 나누지 않음
# 본문 대신 오는 '사람인지 확인' 화면 — 문장을 못 찾은 게 아니라 쪽을 못 본 것
BOT_WALL = re.compile(r"checking the security of your connection|verify (?:that )?you are (?:a )?human|just a moment\.\.\.|"
                      r"unusual traffic|enable javascript and cookies|access denied|captcha", re.IGNORECASE)


# 한문 이체자(같은 글자의 다른 모양) — 출처 판본과 데이터의 글자 모양만 달라 '불일치'가 나지 않게 한쪽으로 모읍니다.
# 예: 德不孤 必有隣(데이터) ↔ 德不孤，必有鄰。(ctext), 大器晩成 ↔ 大器晚成
VARIANTS = str.maketrans({"爲": "為", "隣": "鄰", "晩": "晚", "敎": "教", "眞": "真", "卽": "即", "旣": "既", "說": "説", "无": "無"})
GUTENBERG_EBOOK = re.compile(r"^https?://(?:www\.)?gutenberg\.org/ebooks/(\d+)/?$")


def _norm(text: str) -> str:
    """비교용 정규화(따옴표·대시·공백 통일)."""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("—", "-")
    return re.sub(r"\s+", " ", text).strip().lower()


def _letters(text: str) -> str:
    """느슨한 비교용: NFKC·소문자·이체자 통일 후 글자·숫자만(띄어쓰기·문장부호·줄바꿈·'/' 무시).

    E2E 2차 F-02(2026-12-22): 41건이 모두 '불일치' — 데이터는 '學而時習之 不亦說乎'(띄어쓰기),
    출처는 '學而時習之，不亦說乎？'(문장부호)처럼 표기만 달랐음. 글자 순서는 그대로 비교합니다.
    """
    norm = unicodedata.normalize("NFKC", text or "").lower().translate(VARIANTS)
    return "".join(ch for ch in norm if unicodedata.category(ch)[0] in ("L", "N"))


def verification_url(url: str | None) -> str | None:
    """원문 대조에 쓸 주소. 구텐베르크 전자책 소개 쪽(/ebooks/N)은 본문이 없어 같은 책의 본문 텍스트 파일로 바꿉니다.

    E2E 2차 F-02: 구텐베르크 20건이 모두 '불일치' — 소개 쪽에는 원문 문장이 없었음. 화면에 보이는 출처 주소는 그대로 둡니다.
    """
    if not url:
        return url
    m = GUTENBERG_EBOOK.match(url.strip())
    return f"https://www.gutenberg.org/cache/epub/{m.group(1)}/pg{m.group(1)}.txt" if m else url


def load_pages(path: Path = PAGES_PATH) -> dict[str, dict]:
    """대조할 쪽 목록(verify_pages.json)을 읽습니다. 없거나 잘못됐으면 빈 목록(출처 주소로만 대조)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {qid: item for qid, item in raw.items() if isinstance(item, dict) and item.get("pages")}
    except (OSError, ValueError):
        logger.warning("대조할 쪽 목록을 읽지 못했어요 — quotes.json 의 출처 주소로만 대조해요: %s", path.name)
        return {}


def is_bot_wall(html: str) -> bool:
    """본문 대신 '사람인지 확인' 화면이 왔는지(짧은 글에서만 — 본문에 우연히 있는 낱말은 무시)."""
    text = BeautifulSoup(html, "lxml").get_text(" ") if "<" in html[:2000] else html
    return len(text) < 3000 and bool(BOT_WALL.search(text))


def _split_match(needle: str, loose_body: str) -> bool:
    """문장 조각이 모두 순서대로 있고 사이에 낀 글자가 짧으면 True(소설 대화 중간의 '…," she murmured, "…')."""
    parts = [p for p in (_letters(x) for x in re.split(r"[,.;!?…]+", needle)) if p]
    if len(parts) < 2 or any(len(p) < SPLIT_MIN_PART for p in parts):
        return False
    pattern = f".{{0,{SPLIT_GAP}}}?".join(re.escape(p) for p in parts)
    return re.search(pattern, loose_body) is not None


def match_score(needle: str, html: str) -> float:
    """본문에서 원문과 가장 비슷한 구간의 점수(0~100). 엄격 비교 → 느슨한 비교(표기 차이 무시) → 조각 비교 순서."""
    try:
        text = BeautifulSoup(html, "lxml").get_text(" ") if "<" in html[:2000] else html
        body = _norm(text)
        needle_n = _norm(needle)
        if not needle_n:
            return 0.0
        if needle_n in body:
            return 100.0
        loose_needle, loose_body = _letters(needle), _letters(text)
        if loose_needle and loose_needle in loose_body:
            return 99.0  # 띄어쓰기·문장부호·이체자만 다름
        if _split_match(needle, loose_body):
            return SPLIT_SCORE
        return float(max(fuzz.partial_ratio(needle_n, body),
                         fuzz.partial_ratio(loose_needle, loose_body) if loose_needle else 0.0))
    except Exception:
        logger.exception("대조 실패")
        return 0.0


def _targets(quote: dict, url_map: dict[str, str] | None, pages: dict[str, dict] | None) -> tuple[list[str], str]:
    """(열어 볼 쪽 주소들, 찾을 글) — 직접 준 주소 → verify_pages.json → 문구의 출처 주소 순서."""
    needle = quote.get("original_text") or quote["text"]
    mapped = (url_map or {}).get(quote["quote_id"])
    if mapped:
        return [mapped], needle
    page = (pages or {}).get(quote["quote_id"])
    if page:
        return list(page["pages"]), page.get("as_printed") or needle
    url = verification_url(quote.get("source_url"))
    return ([url] if url else []), needle


def verify(quotes: list[dict], fetcher: HttpxFetcher, url_map: dict[str, str] | None = None,
           stop_state: dict | None = None, pages: dict[str, dict] | None = None) -> list[dict]:
    """문구별 검증 결과 목록을 돌려줍니다.

    Args:
        stop_state: 넘기면 멈춤 신호(CrawlStopped)를 받았을 때 예외 대신 지금까지의 결과를 돌려주고
            ``stop_state["stopped"] = True`` 로 표시합니다(자동 실행용). 넘기지 않으면 예외를 그대로 올립니다.
        pages: 문구별로 열어 볼 쪽(load_pages). 앞쪽 주소에서 찾으면 뒤쪽은 열지 않습니다(요청 수 절약).
    """
    cache: dict[str, str | None] = {}
    results: list[dict] = []

    def body_of(url: str) -> str | None:
        """쪽 본문(같은 쪽은 한 번만 받음). 못 받았거나 '사람인지 확인' 화면이면 None."""
        if url not in cache:
            try:
                html = fetcher.fetch(url)
                cache[url] = None if is_bot_wall(html) else html
                if cache[url] is None:
                    logger.warning("본문 대신 확인 화면이 왔어요 — '확인 못 함'으로 둡니다: %s", url)
            except (FetchBlocked, Exception) as exc:  # noqa: BLE001 — 네트워크 오류 포함 모두 '확인 불가'
                logger.warning("출처 확인 불가 %s: %s", url, type(exc).__name__)
                cache[url] = None
        return cache[url]

    try:
        for q in quotes:
            urls, needle = _targets(q, url_map, pages)
            row = {"quote_id": q["quote_id"], "author": q["author"], "work_title": q["work_title"],
                   "url": urls[0] if urls else None}
            if not urls:
                results.append({**row, "status": "no_source", "score": None})
                continue
            best: tuple[float, str] | None = None
            for url in urls:
                html = body_of(url)
                if html is None:
                    continue
                score = match_score(needle, html)
                if best is None or score > best[0]:
                    best = (score, url)
                if score >= THRESHOLD:
                    break
            if best is None:
                results.append({**row, "status": "unreachable", "score": None})
                continue
            results.append({**row, "url": best[1], "status": "verified" if best[0] >= THRESHOLD else "mismatch",
                            "score": round(best[0], 1)})
        return results
    except CrawlStopped:
        if stop_state is None:
            raise
        stop_state["stopped"] = True
        logger.warning("멈춤 신호로 원문 대조 중단 — %s건까지 판정", len(results))
        return results
    finally:
        logger.info("검증 %s건 완료", len(results))


def save_checks_to_mysql(results: list[dict]) -> dict[str, int]:
    """원문 대조 판정을 quote_source_checks 에 문구별 최신 1행으로 저장합니다(파라미터 바인딩).

    quotes 테이블에 아직 없는 문구 ID(서버를 MySQL 로 한 번도 켜지 않아 동기화 전)는 건너뜁니다.

    Returns:
        {"saved": 저장·갱신한 문구 수, "skipped": quotes 에 없어 건너뛴 수}
    """
    from app.core.config import get_settings
    from app.db.mysql import MySQLPool

    out = {"saved": 0, "skipped": 0}
    try:
        if not results:
            return out
        pool = MySQLPool.instance(get_settings())
        ids = sorted({r["quote_id"] for r in results})
        placeholders = ",".join(["%s"] * len(ids))
        known = {row["quote_id"] for row in pool.fetch_all(
            f"SELECT quote_id FROM quotes WHERE quote_id IN ({placeholders})", ids)}  # nosec B608 - 자리표시자만 조립
        checked_at = datetime.now(timezone.utc).replace(tzinfo=None)  # DATETIME 에는 UTC 로 저장
        rows = [(r["quote_id"], r["status"], r.get("score"), (r.get("url") or "")[:500] or None, checked_at)
                for r in results if r["quote_id"] in known]
        pool.execute_many(
            "INSERT INTO quote_source_checks (quote_id, status, score, url, checked_at_utc) VALUES (%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE status=VALUES(status), score=VALUES(score), url=VALUES(url), "
            "checked_at_utc=VALUES(checked_at_utc)", rows)
        out = {"saved": len(rows), "skipped": len(results) - len(rows)}
        return out
    except Exception:
        logger.exception("원문 대조 결과 MySQL 저장 실패")
        raise
    finally:
        logger.info("원문 대조 MySQL 저장 %s", out)


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description="등록 문구 원문 대조")
    parser.add_argument("--quotes", type=Path, default=ROOT / "data" / "quotes" / "quotes.json")
    parser.add_argument("--config", type=Path, default=ROOT / "crawler" / "sources.yaml")
    parser.add_argument("--out", type=Path, default=ROOT / "reports" / "source_verification.json")
    parser.add_argument("--fixtures", type=Path, default=None,
                        help="오프라인 재현: fixture_map.json 의 quote_id→파일 매핑으로 로컬 대조")
    parser.add_argument("--mysql", action="store_true", help="판정을 quote_source_checks 테이블에도 저장")
    parser.add_argument("--trigger", choices=["cli", "schedule", "startup", "manual"], default="cli",
                        help="누가 실행했는지(자동 수집 스케줄러는 schedule·startup·manual 로 넘김)")
    parser.add_argument("--result-file", type=Path, default=None,
                        help="실행 결과를 JSON 으로 저장할 경로(자동 수집 스케줄러가 읽음)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_stop_handlers()
    fetcher: HttpxFetcher | None = None
    stop_state: dict = {"stopped": False}
    run: dict = {"started_at": now_iso(), "ok": False, "mode": "fixtures" if args.fixtures else "live",
                 "trigger": args.trigger, "out": _relative(args.out), "total": 0, "summary": {}, "error": None,
                 "mysql": {"requested": bool(args.mysql), "saved": None, "skipped": None, "error": None}}
    try:
        quotes = [q for q in json.loads(args.quotes.read_text(encoding="utf-8")) if q.get("servable", True)]
        config = load_config(args.config)
        if args.fixtures:
            mapping = json.loads((args.fixtures / "fixture_map.json").read_text(encoding="utf-8"))
            with fixture_server(args.fixtures.resolve()) as base:
                fetcher = HttpxFetcher(FetchPolicy(config["user_agent"], {"127.0.0.1"}, interval_seconds=0))
                url_map = {qid: f"{base}/{name}" for qid, name in mapping.items()}
                targets = [q for q in quotes if q["quote_id"] in url_map]
                results = verify(targets, fetcher, url_map, stop_state=stop_state)
        else:
            fetcher = HttpxFetcher(FetchPolicy(config["user_agent"], set(config["allowed_hosts"]),
                                               interval_seconds=float(config.get("request_interval_seconds", 3))))
            results = verify(quotes, fetcher, stop_state=stop_state, pages=load_pages())
        summary: dict[str, int] = {}
        for r in results:
            summary[r["status"]] = summary.get(r["status"], 0) + 1
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"summary": summary, "threshold": THRESHOLD, "results": results},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
        logger.info("요약 %s → %s", summary, args.out)
        for r in results:  # 사람이 볼 것만 한 줄씩(나머지는 결과 파일)
            if r["status"] in {"mismatch", "unreachable"}:
                logger.warning("확인할 문구 %s %s 점수=%s %s", r["quote_id"], r["status"], r["score"], r["url"])
        run.update(total=len(results), summary=summary)
        if args.mysql:
            try:
                saved = save_checks_to_mysql(results)
                run["mysql"].update(saved=saved["saved"], skipped=saved["skipped"])
            except Exception as exc:
                run["mysql"]["error"] = short_error(exc)
                raise
        run["ok"] = True
        if stop_state["stopped"]:
            run["error"] = "멈춤 신호로 일부 문구만 대조했어요(판정한 만큼은 저장함)."
            return STOP_EXIT_CODE
        return 0
    except CrawlStopped:
        stop_state["stopped"] = True
        run["error"] = "멈춤 신호로 저장 전에 중단됐어요."
        logger.warning("원문 대조 중단(멈춤 신호)")
        return STOP_EXIT_CODE
    except Exception as exc:
        run["error"] = short_error(exc)
        logger.exception("원문 대조 실패")
        return 1
    finally:
        if fetcher:
            fetcher.close()
        final = {**run, "stopped": stop_state["stopped"], "finished_at": now_iso()}
        record("verify_sources", final)
        if args.result_file:
            write_result(args.result_file, final)


if __name__ == "__main__":
    raise SystemExit(main())
