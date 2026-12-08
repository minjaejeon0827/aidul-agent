"""수집기 실행 기록 — 「연동 상태」 탭이 읽는 파일.

``python -m crawler.run_crawl`` 과 ``python -m crawler.verify_sources`` 가 끝날 때마다
``reports/crawler_status.json`` 의 자기 구역(run_crawl / verify_sources)만 갱신합니다.
FastAPI 는 이 파일과 MySQL quote_candidates 테이블을 읽어 수집기 연동 여부를 보여 줍니다.

원칙:
    - 비밀값·수집 본문은 기록하지 않습니다(건수·시각·오류 종류만).
    - 쓰기는 임시 파일 → 이름 바꾸기로 해서, 읽는 쪽이 반쯤 쓴 파일을 보지 않게 합니다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


def status_path() -> Path:
    """기록 파일 위치(CRAWLER_STATUS_PATH 로 바꿀 수 있음)."""
    return Path(os.environ.get("CRAWLER_STATUS_PATH") or ROOT / "reports" / "crawler_status.json")


def now_iso() -> str:
    """UTC ISO 시각."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def short_error(exc: BaseException) -> str:
    """오류를 '종류: 첫 줄' 로 짧게(경로·긴 스택은 빼고 120자)."""
    first = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    first = re.sub(r"[A-Za-z]:\\[^\s]+|/[^\s]+/", "…/", first)  # 로컬 경로는 가림
    return f"{type(exc).__name__}: {first}"[:120] if first else type(exc).__name__


def read_status(path: Path | None = None) -> dict[str, Any]:
    """기록을 읽습니다. 없거나 깨졌으면 빈 dict."""
    target = path or status_path()
    try:
        if not target.is_file():
            return {}
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        logger.warning("수집기 기록을 읽지 못했어요: %s", target.name)
        return {}


def write_result(path: Path, payload: dict[str, Any]) -> bool:
    """자동 수집 스케줄러에 넘길 실행 결과를 JSON 으로 씁니다(임시 파일 → 이름 바꾸기).

    Returns:
        저장했으면 True. 실패해도 수집 결과(DB·CSV)에는 영향이 없습니다.
    """
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".result.", suffix=".json", dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        os.replace(tmp_name, path)
        tmp_name = None
        return True
    except OSError:
        logger.exception("실행 결과 파일 저장 실패: %s", path.name)
        return False
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.remove(tmp_name)


def record(section: str, payload: dict[str, Any], path: Path | None = None) -> None:
    """한 구역(run_crawl / verify_sources)을 갱신합니다. 실패해도 수집 결과에는 영향이 없습니다."""
    target = path or status_path()
    tmp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        data = read_status(target)
        data[section] = {**payload, "recorded_at": now_iso()}
        fd, tmp_name = tempfile.mkstemp(prefix=".crawler_status.", suffix=".json", dir=target.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp_name, target)
        tmp_name = None
        logger.info("수집기 실행 기록 저장: %s → %s", section, target)
    except OSError:
        logger.exception("수집기 실행 기록 저장 실패")
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.remove(tmp_name)
