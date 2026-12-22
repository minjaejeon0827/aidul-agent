"""문구 후보 수집 실행기(CLI).

사용 예:
    # 실제 수집(인터넷 가능 환경, robots.txt 준수, 요청 간격 3초)
    python -m crawler.run_crawl --out data/candidates --mysql

    # 오프라인 재현(테스트 고정 HTML 을 로컬 서버로 띄워 같은 파이프라인 실행)
    python -m crawler.run_crawl --fixtures tests/fixtures/crawler --out data/candidates_fixture

실행이 끝나면 reports/crawler_status.json 에 결과(건수·Selenium·BS4·MySQL 저장 여부)를 남깁니다.
React 화면 「연동 상태」 탭의 '웹크롤러' 줄이 이 기록을 읽습니다.

자동 수집(웹 서버가 켜져 있으면 개발자가 명령을 치지 않아도 실행):
    FastAPI 의 자동 수집 스케줄러(app/services/crawl_scheduler.py)가 이 모듈을 **별도 프로세스**로 띄웁니다.
    그때 아래 옵션을 함께 넘깁니다. 직접 실행할 때는 쓰지 않아도 됩니다.

    --only <소스 ID…>   이번 실행에서 수집할 소스(한 번에 1~2곳씩 나눠 수집)
    --trigger schedule  실행 기록에 '자동 수집'으로 표시(cli | schedule | startup | manual)
    --result-file PATH  소스별 결과를 JSON 으로 남김(스케줄러가 읽어 DB 의 crawl_runs·crawl_source_state 갱신)

    스케줄러가 멈춤 신호(SIGTERM / Windows CTRL_BREAK)를 보내면, 그때까지 모은 후보를 저장하고
    브라우저를 닫은 뒤 종료 코드 143 으로 끝납니다(crawler/signals.py).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import logging
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import yaml
from bs4 import BeautifulSoup

from crawler.discovery.pii import scrub
from crawler.discovery.rights import parse_rights
from crawler.extractors import (
    extract_html,
    minimal_body,
    pdf_paragraphs,
    text_paragraphs,
)
from crawler.fetchers import FetchBlocked, FetchPolicy, HttpxFetcher, SeleniumFetcher
from crawler.pipeline import (
    Candidate,
    CandidatePipeline,
    save_to_mysql,
    write_outputs,
)
from crawler.signals import STOP_EXIT_CODE, CrawlStopped, install_stop_handlers
from crawler.status import now_iso, record, short_error, write_result

logger = logging.getLogger("crawler")
ROOT = Path(__file__).resolve().parents[1]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    """로그를 조용히 남기는 정적 파일 핸들러."""

    def log_message(self, fmt: str, *args) -> None:  # noqa: D401
        """표준 출력 대신 logger 로 보냅니다."""
        logger.debug("fixture-server " + fmt, *args)


@contextmanager
def fixture_server(directory: Path) -> Iterator[str]:
    """고정 HTML 디렉터리를 127.0.0.1 임의 포트로 서비스합니다."""
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        logger.info("fixture 서버 종료")


def subpage_links(html: str, index_url: str, limit: int) -> list[str]:
    """시집 목차 쪽(위키문헌) → 같은 작품의 하위 문서 주소(최대 ``limit`` 개, 목차 순서).

    E2E 2차 F-05(2026-12-22): 『님의 침묵』·『진달래꽃』·『하늘과 바람과 별과 시』가 '수집 완료'인데 문장 0개 —
    설정한 주소가 시집 목차(판본 목록) 쪽이라 본문 문단이 없었음. 위키문헌은 시 한 편을 '<시집 제목>/<시 제목>'
    하위 문서로 두므로, 같은 호스트·같은 시집 제목 아래 하위 문서만 따라갑니다(다른 문서·외부 링크·질의 주소는 무시).

    Args:
        html: 목차 쪽 HTML.
        index_url: 목차 쪽 주소(설정 파일 값).
        limit: 따라갈 최대 쪽 수(요청 간격 3초 × 쪽 수만큼 걸리므로 수집 시간대 안에서 작게).

    Returns:
        하위 문서 주소 목록(조각·질의 문자열 제거).
    """
    base = urlsplit(index_url)
    prefix = unquote(base.path).rstrip("/") + "/"
    out: list[str] = []
    try:
        soup = BeautifulSoup(html, "lxml")
        root = soup.select_one("div.mw-parser-output") or soup
        for anchor in root.select("a[href]"):
            target = urlsplit(urljoin(index_url, str(anchor.get("href") or "")))
            if target.netloc != base.netloc or target.query or not unquote(target.path).startswith(prefix):
                continue
            url = urlunsplit((target.scheme, target.netloc, target.path, "", ""))
            if url not in out:
                out.append(url)
            if len(out) >= limit:
                break
        return out
    except Exception:  # 목차 해석 실패 — 목차 쪽 문단만으로 계속
        logger.warning("하위 문서 목록 해석 실패: %s", index_url, exc_info=True)
        return out
    finally:
        logger.info("하위 문서 %d쪽 찾음(최대 %d): %s", len(out), limit, index_url)


def load_config(path: Path) -> dict:
    """sources.yaml 을 안전하게 읽습니다(yaml.safe_load)."""
    try:
        with path.open(encoding="utf-8") as fh:
            return yaml.safe_load(fh)
    except Exception:
        logger.exception("수집 설정 읽기 실패: %s", path)
        raise


def _new_report() -> dict:
    """소스·수집기별 결과 집계 틀(by_source: 소스 ID 별 ok | blocked | failed | stopped 와 후보 수)."""
    return {"sources": {"attempted": 0, "ok": 0, "blocked": 0, "failed": 0},
            "fetchers": {"static": {"pages": 0, "failed": 0, "error": None},
                         "selenium": {"pages": 0, "failed": 0, "error": None},
                         "pdf": {"pages": 0, "failed": 0, "error": None},
                         "openapi": {"pages": 0, "failed": 0, "error": None}},
            "by_source": {}, "stopped": False}


MODES = ("static", "selenium", "pdf", "openapi")
PDF_MAX_BYTES = 20_000_000  # 국회 회의록 PDF 는 HTML 보다 큼(그래도 상한은 둠)


def crawl(config: dict, base_override: str | None = None, only: set[str] | None = None,
          report: dict | None = None, bodies: dict[str, str] | None = None,
          by_source: dict[str, list[Candidate]] | None = None, api_texts: Path | None = None,
          minimal_context: int = 1) -> list[Candidate]:
    """설정의 각 소스를 수집해 후보 목록을 반환합니다.

    Args:
        report: 넘기면 소스·수집기(static=httpx+BS4, selenium=헤드리스 크롬)별 성공·실패 건수를 채웁니다.
        bodies: 넘기면 소스 ID 별 본문(BS4 로 뽑은 문단을 빈 줄로 이은 글)을 채웁니다(대시보드 게시글 '원문').
                rights 머리말이 '최소 수집'이면 후보 문장과 앞뒤 minimal_context 문장만 남깁니다.
        by_source: 넘기면 소스 ID 별 후보 목록을 채웁니다(소스마다 DB 에 새로 저장된 수를 세기 위해).
        api_texts: mode=openapi(외교부 연설문) 본문 파일 폴더(2단계가 남긴 <id>.txt).

    mode: static(httpx+BS4) · selenium(헤드리스 크롬) · pdf(국회 회의록, pypdf) · openapi(Open API 본문).
    모든 문단은 개인정보 패턴을 가린 뒤(crawler/discovery/pii.py) 후보 파이프라인으로 갑니다.

    멈춤 신호(CrawlStopped)를 받으면 지금까지 모은 후보를 돌려주고 report["stopped"] 를 True 로 둡니다.
    """
    report = report if report is not None else _new_report()
    report.setdefault("by_source", {})
    allowed = set(config.get("allowed_hosts", []))
    interval = float(config.get("request_interval_seconds", 3.0))
    if base_override:
        allowed = {"127.0.0.1"}
        interval = 0.0
    policy = FetchPolicy(user_agent=config["user_agent"], allowed_hosts=allowed, interval_seconds=interval,
                         max_bytes=int(config.get("max_bytes", 3_000_000)))
    pipeline = CandidatePipeline()
    static = HttpxFetcher(policy)
    dynamic: SeleniumFetcher | None = None
    results: list[Candidate] = []
    try:
        for src in config["sources"]:
            if only and src["id"] not in only:
                continue
            source = dict(src)
            usage, minimal, _ = parse_rights(source.get("rights"))
            mode = source.get("mode") if source.get("mode") in MODES else "static"
            if base_override:
                source["url"] = f"{base_override}/{src['id']}.{'pdf' if mode == 'pdf' else 'html'}"
            report["sources"]["attempted"] += 1
            try:
                selector = str(source.get("selector") or "p")
                if mode == "selenium":
                    dynamic = dynamic or SeleniumFetcher(policy, wait_selector=None if selector == "auto" else selector)
                    paragraphs = extract_html(dynamic.fetch(source["url"]), selector, src["url"])
                elif mode == "pdf":
                    data, _ctype = static.fetch_bytes(source["url"], max(policy.max_bytes, PDF_MAX_BYTES))
                    paragraphs = pdf_paragraphs(data, selector)
                elif mode == "openapi":
                    if api_texts is None or not (api_texts / f"{src['id']}.txt").exists():
                        raise FileNotFoundError(f"Open API 본문 파일 없음: {src['id']}.txt")
                    paragraphs = text_paragraphs((api_texts / f"{src['id']}.txt").read_text(encoding="utf-8"))
                else:
                    html = static.fetch(source["url"])
                    paragraphs = extract_html(html, selector, src["url"])
                    follow = int(source.get("follow_subpages") or 0)
                    if follow > 0 and not base_override:
                        paragraphs = _with_subpages(static, html, source, selector, follow, paragraphs, report, mode)
                report["fetchers"][mode]["pages"] += 1
                paragraphs = [scrub(p) for p in paragraphs]  # 개인정보 패턴 가림(전화·이메일·주민번호·학교학급)
                built = pipeline.build_from_paragraphs(paragraphs, source)
                if usage == "needs_review":
                    for cand in built:
                        cand.review_flags.append("이용 확인 필요(서비스 사용 금지)")
                results.extend(built)
                if bodies is not None:
                    bodies[src["id"]] = (minimal_body(paragraphs, [c.raw_text for c in built if c.status == "collected"],
                                                      minimal_context) if minimal else "\n\n".join(paragraphs))
                if by_source is not None:
                    by_source[src["id"]] = built
                report["sources"]["ok"] += 1
                # empty: 받은 쪽에서 문장 후보가 하나도 안 나옴(본문 없음·전부 제외) — 상태는 ok 그대로(실패 재시도 대상 아님)
                report["by_source"][src["id"]] = {"status": "ok", "fetcher": mode, "candidates": len(built),
                                                  "usage": usage, "minimal": minimal, "empty": not built,
                                                  "subpages": int(source.get("_subpages") or 0)}
                if not built:
                    logger.warning("수집은 됐지만 문장 후보 0개: %s(본문 없음 또는 전부 제외)", src["id"])
            except FetchBlocked as exc:
                report["sources"]["blocked"] += 1
                report["by_source"][src["id"]] = {"status": "blocked", "fetcher": mode, "candidates": 0,
                                                  "error": short_error(exc)}
                logger.warning("수집 건너뜀(정책): %s", exc)
            except CrawlStopped:
                # 이 소스는 끝내지 못했어요. 앞 소스까지의 후보는 main() 이 저장합니다.
                report["by_source"][src["id"]] = {"status": "stopped", "fetcher": mode, "candidates": 0}
                report["stopped"] = True
                logger.warning("멈춤 신호로 수집 중단: %s", src["id"])
                break
            except Exception as exc:
                report["sources"]["failed"] += 1
                report["fetchers"][mode]["failed"] += 1
                report["fetchers"][mode]["error"] = short_error(exc)
                report["by_source"][src["id"]] = {"status": "failed", "fetcher": mode, "candidates": 0,
                                                  "error": short_error(exc)}
                logger.exception("소스 수집 실패: %s", src["id"])
        return results
    finally:
        static.close()
        if dynamic:
            dynamic.close()
        logger.info("수집 종료 — 후보 %s건", len(results))


def _with_subpages(static: HttpxFetcher, html: str, source: dict, selector: str, follow: int,
                   paragraphs: list[str], report: dict, mode: str) -> list[str]:
    """목차 쪽이면 하위 문서 문단을 모아 돌려줍니다(하위 문서가 없거나 다 실패하면 목차 쪽 문단 그대로).

    멈춤 신호(CrawlStopped)는 그대로 올려 보내고, 한 쪽의 정책 차단·네트워크 오류는 그 쪽만 건너뜁니다.
    """
    links = subpage_links(html, source["url"], follow)
    if not links:
        return paragraphs
    collected: list[str] = []
    fetched = 0
    for link in links:
        try:
            collected.extend(extract_html(static.fetch(link), selector, link))
            fetched += 1
        except CrawlStopped:
            raise
        except FetchBlocked as exc:
            logger.warning("하위 문서 건너뜀(정책): %s", exc)
        except Exception as exc:  # noqa: BLE001 — 한 쪽 실패가 시집 전체 수집을 막지 않게
            logger.warning("하위 문서 수집 실패 %s: %s", link, short_error(exc))
    report["fetchers"][mode]["pages"] += fetched
    source["_subpages"] = fetched
    return collected or paragraphs


def main(argv: list[str] | None = None) -> int:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description="오늘의 문장 후보 수집기")
    parser.add_argument("--config", type=Path, default=ROOT / "crawler" / "sources.yaml")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "candidates")
    parser.add_argument("--fixtures", type=Path, default=None, help="오프라인 고정 HTML 디렉터리")
    parser.add_argument("--only", nargs="*", default=None, help="일부 소스 ID 만 수집")
    parser.add_argument("--mysql", action="store_true", help="quote_candidates 테이블에도 저장")
    parser.add_argument("--trigger", choices=["cli", "schedule", "startup", "manual"], default="cli",
                        help="누가 실행했는지(자동 수집 스케줄러는 schedule·startup·manual 로 넘김)")
    parser.add_argument("--result-file", type=Path, default=None,
                        help="소스별 결과를 JSON 으로 저장할 경로(자동 수집 스케줄러가 읽음)")
    parser.add_argument("--texts-dir", type=Path, default=None,
                        help="소스별 본문(<id>.txt)·글자 수(<id>.json)를 남길 폴더(대시보드 게시글 원문용)")
    parser.add_argument("--texts-max-chars", type=int, default=200_000, help="본문 파일에 남길 최대 글자 수")
    parser.add_argument("--api-texts-dir", type=Path, default=ROOT / "data" / "crawler" / "api_texts",
                        help="mode=openapi 소스의 본문 파일 폴더(자동 발견 2단계가 남김)")
    parser.add_argument("--minimal-context", type=int, default=1, help="최소 수집 때 후보 문장 앞뒤로 남길 문장 수")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    install_stop_handlers()
    report = _new_report()
    run: dict = {"started_at": now_iso(), "ok": False, "mode": "fixtures" if args.fixtures else "live",
                 "trigger": args.trigger, "out": _relative(args.out), "candidates": 0, "by_status": {},
                 "error": None, "mysql": {"requested": bool(args.mysql), "saved": None, "error": None}}
    try:
        config = load_config(args.config)
        only = set(args.only) if args.only else None
        bodies: dict[str, str] | None = {} if args.texts_dir else None
        per_source: dict[str, list[Candidate]] = {}
        if args.fixtures:
            available = {p.stem for p in args.fixtures.glob("*.html")} | {p.stem for p in args.fixtures.glob("*.pdf")}
            available |= {s["id"] for s in config.get("sources", []) if s.get("mode") == "openapi"}  # 본문은 파일에서
            only = (only or available) & available  # 고정본이 있는 소스만
            with fixture_server(args.fixtures.resolve()) as base:
                cands = crawl(config, base_override=base, only=only, report=report, bodies=bodies,
                              by_source=per_source, api_texts=args.api_texts_dir, minimal_context=args.minimal_context)
        else:
            cands = crawl(config, only=only, report=report, bodies=bodies, by_source=per_source,
                          api_texts=args.api_texts_dir, minimal_context=args.minimal_context)
        stats = write_outputs(cands, args.out)
        run.update(candidates=len(cands), by_status=stats)
        if bodies is not None and args.texts_dir:
            write_bodies(args.texts_dir, bodies, args.texts_max_chars)
        if args.mysql:
            try:
                total = 0
                for sid, group in per_source.items():  # 소스마다 저장해 '이 페이지에서 새로 저장된 문장 수'를 셈
                    saved = save_to_mysql(group) if group else 0
                    total += saved
                    if sid in report["by_source"]:
                        report["by_source"][sid]["saved"] = saved
                run["mysql"]["saved"] = total
            except Exception as exc:
                run["mysql"]["error"] = short_error(exc)
                raise
        run["ok"] = True
        logger.info("결과: %s", stats)
        if report.get("stopped"):
            run["error"] = "멈춤 신호로 일부 소스만 수집했어요(모은 후보는 저장함)."
            return STOP_EXIT_CODE
        return 0
    except CrawlStopped:
        report["stopped"] = True
        run["error"] = "멈춤 신호로 저장 전에 중단됐어요."
        logger.warning("수집 실행 중단(멈춤 신호)")
        return STOP_EXIT_CODE
    except Exception as exc:
        run["error"] = run["error"] or short_error(exc)
        logger.exception("수집 실행 실패")
        return 1
    finally:
        final = {**run, **report, "finished_at": now_iso()}
        record("run_crawl", final)
        if args.result_file:
            write_result(args.result_file, final)
        logger.info("run_crawl 종료")


def write_bodies(directory: Path, bodies: dict[str, str], max_chars: int) -> None:
    """소스별 본문을 <id>.txt(최대 max_chars 자)와 <id>.json(전체 글자 수)으로 남깁니다.

    책 전문을 오래 보관하지 않도록 글자 수를 자르고, 이 폴더는 실행 폴더 정리(최근 N개)와 함께 지워집니다.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for sid, text in bodies.items():
            safe = re.sub(r"[^0-9A-Za-z_.-]", "_", sid)[:80]
            (directory / f"{safe}.txt").write_text(text[: max(max_chars, 0)], encoding="utf-8")
            (directory / f"{safe}.json").write_text(json.dumps({"chars": len(text)}), encoding="utf-8")
    except OSError:
        logger.exception("본문 파일 저장 실패: %s", directory)


def _relative(path: Path) -> str:
    """기록에는 backend 기준 상대 경로만 남깁니다(사용자 폴더 경로 노출 방지)."""
    try:
        return str(path.resolve().relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return path.name


if __name__ == "__main__":
    raise SystemExit(main())
