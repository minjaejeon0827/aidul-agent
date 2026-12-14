"""아이 그림 가져오기 — 파일 이름(아이가 붙인 설명)을 떼고 중립 번호(D01…)로 복사합니다.

왜 필요한가
    받은 그림 파일 이름이 곧 아이의 설명(정답)입니다. 파일 이름이 AI 입력이나 로그로 새어 나가면 평가가 무의미해지므로,
    그림은 ``D01.jpg`` 처럼 번호만 붙여 복사하고, 이름(정답)은 케이스 파일의 ``answer`` 에만 둡니다.
    그림 내용(픽셀·EXIF)은 바꾸지 않고 그대로 복사합니다(별도 전처리 없음 — 방향·크기 정리는 서비스의 보안 재인코딩이 함).

사용
    python -m evaluation.drawing_dialogue.import_drawings --src "D:\\minjae\\유치원그림" \\
        --cases evaluation/private/drawing_cases.json --dest evaluation/private/drawings
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
import unicodedata
from pathlib import Path

logger = logging.getLogger("drawing_import")
ALLOWED = {".jpg", ".jpeg", ".png"}


def _norm(text: str) -> str:
    """비교용 정규화(NFC, 공백·마침표 정리). macOS(NFD)·Windows(NFC) 파일 이름 차이를 없앱니다."""
    return " ".join(unicodedata.normalize("NFC", text).replace(".", " ").split())


def import_drawings(src: Path, cases_path: Path, dest: Path) -> dict[str, str]:
    """케이스의 answer 와 파일 이름(확장자 뺀 것)이 같은 그림을 ``<id><확장자>`` 로 복사합니다.

    Args:
        src: 아이 그림 폴더(파일 이름 = 아이 설명).
        cases_path: 케이스 JSON(``cases[].id``·``cases[].answer``).
        dest: 복사할 비공개 폴더(``evaluation/private/drawings``).

    Returns:
        dict[str, str]: {케이스 ID: 복사한 파일 이름}. 못 찾은 케이스는 빠집니다(로그에 ID 만 남김).
    """
    copied: dict[str, str] = {}
    try:
        cases = json.loads(cases_path.read_text(encoding="utf-8"))["cases"]
        files = {_norm(p.stem): p for p in src.iterdir() if p.is_file() and p.suffix.lower() in ALLOWED}
        dest.mkdir(parents=True, exist_ok=True)
        for case in cases:
            found = files.get(_norm(case["answer"]))
            if found is None:
                logger.warning("그림을 찾지 못함: %s (파일 이름이 케이스 answer 와 같은지 확인)", case["id"])
                continue
            target = dest / f"{case['id']}{found.suffix.lower()}"
            shutil.copyfile(found, target)  # 바이트 그대로(EXIF 포함) — 전처리 없음
            copied[case["id"]] = target.name
        logger.info("복사 %d/%d → %s", len(copied), len(cases), dest)
        return copied
    except (OSError, KeyError, json.JSONDecodeError):
        logger.exception("그림 가져오기 실패")
        raise
    finally:
        logger.debug("가져오기 종료")


def main() -> int:
    """명령줄 진입점."""
    parser = argparse.ArgumentParser(description="아이 그림을 중립 번호로 복사(파일 이름 = 정답이라 AI 에 보내지 않음)")
    parser.add_argument("--src", required=True, type=Path)
    parser.add_argument("--cases", default=Path("evaluation/private/drawing_cases.json"), type=Path)
    parser.add_argument("--dest", default=Path("evaluation/private/drawings"), type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        copied = import_drawings(args.src, args.cases, args.dest)
        print(json.dumps(sorted(copied), ensure_ascii=False))
        return 0 if copied else 1
    except Exception:  # noqa: BLE001 — 명령줄 최상위(자세한 내용은 import_drawings 가 이미 기록)
        return 2


if __name__ == "__main__":
    sys.exit(main())
