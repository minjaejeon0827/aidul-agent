"""수집 이미지(deploy/gcp/Dockerfile.crawler) 계약 시험 — 2026-12-18 오후.

운영 12:12: Cloud Run Job 의 작품 찾기가 ``ModuleNotFoundError: No module named 'fastapi'`` 로 0.5초 만에 끝남.
이 시험 모음은 웹·개발 의존성을 모두 깐 환경에서 돌아 그 차이를 볼 수 없었습니다. 그래서 여기서는
Dockerfile 의 COPY 목록으로 이미지와 같은 폴더 구성을 만들고, 수집기가 부르는 모든 모듈(함수 안 지연 import 포함)이
그 안에 있는지, 필요한 라이브러리가 requirements-crawler.txt 에 모두 있는지 '정적으로' 확인합니다.
(이미지 안에서의 실제 import 확인은 빌드 마지막 단계 ``python -m crawler.image_check`` 가 합니다.)
"""

from __future__ import annotations

import logging
import re
import shlex
import shutil
import subprocess
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

import pytest

from crawler import image_check

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "deploy" / "gcp" / "Dockerfile.crawler"
REQUIREMENTS = ROOT / "backend" / "requirements-crawler.txt"


def _normalize(name: str) -> str:
    """배포 이름 정규화(PEP 503: 대소문자·-_. 무시)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def dockerfile_instructions(text: str) -> list[str]:
    """줄 이음(\\)을 합친 Dockerfile 명령 목록(주석 제외)."""
    out: list[str] = []
    buf = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        buf += line.rstrip("\\").strip() + " "
        if not line.endswith("\\"):
            out.append(buf.strip())
            buf = ""
    return out


def build_layout(dockerfile: Path, out: Path, skip: tuple[str, ...] = ()) -> Path:
    """Dockerfile 의 COPY 줄대로 /app 폴더 구성을 out 에 만듭니다(skip 에 든 원본은 빼고 — 예전 이미지 흉내).

    Args:
        dockerfile: Dockerfile.crawler.
        out: 만들 폴더(이미지의 /app).
        skip: 빼고 복사할 원본 경로 앞부분.

    Returns:
        out.
    """
    try:
        for inst in dockerfile_instructions(dockerfile.read_text(encoding="utf-8")):
            if not inst.startswith("COPY "):
                continue
            parts = shlex.split(inst)[1:]
            *sources, dest = parts
            target = out / dest.removeprefix("./")
            for src in sources:
                if src.startswith("--") or src.endswith(".txt") or any(src.startswith(s) for s in skip):
                    continue
                path = ROOT / src
                if path.is_dir():
                    shutil.copytree(path, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    dst = target / path.name if dest.endswith("/") else target
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, dst)
        return out
    finally:
        logger.debug("수집 이미지 폴더 구성: %s", out)


def requirement_names(path: Path) -> set[str]:
    """requirements 파일의 배포 이름(정규화)."""
    names: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            names.add(_normalize(re.split(r"[=<>!~\[ ;]", line, maxsplit=1)[0]))
    return names


def missing_requirements(report: image_check.ImageReport, names: set[str]) -> dict[str, str]:
    """필요한 라이브러리(최상위 이름) 중 requirements 에 없는 것 → {이름: 처음 부르는 위치}."""
    dists = packages_distributions()
    missing: dict[str, str] = {}
    for site in report.third_party:
        if site.optional or site.top in missing:
            continue
        candidates = {_normalize(d) for d in dists.get(site.top, [site.top])}
        if not candidates & names:
            missing[site.top] = site.where()
    return missing


@pytest.fixture(scope="module")
def layout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """지금 Dockerfile.crawler 로 만든 이미지 폴더 구성."""
    return build_layout(DOCKERFILE, tmp_path_factory.mktemp("crawler_image"))


def test_every_module_the_crawler_imports_is_copied_into_the_image(layout: Path) -> None:
    """진입점(auto_run·run_crawl·verify_sources·discover·domains)에서 따라간 app·crawler 모듈이 모두 이미지에 있음."""
    report = image_check.scan(layout)
    assert not report.missing_local, [f"{s.module} ({s.where()})" for s in report.missing_local]
    assert "crawler.discover" in report.modules and "app.public_data.repository" in report.modules


def test_every_library_the_crawler_imports_is_in_requirements_crawler(layout: Path) -> None:
    """수집 이미지에 설치되는 것은 requirements-crawler.txt 뿐 — 운영에서 빠졌던 fastapi·slowapi 포함 모두 있어야 함."""
    report = image_check.scan(layout)
    assert {"fastapi", "slowapi", "openai", "selenium", "bs4", "pymysql"} <= report.required_tops()
    assert missing_requirements(report, requirement_names(REQUIREMENTS)) == {}


def test_the_check_catches_todays_production_failure(tmp_path: Path) -> None:
    """회귀: 12:12 이미지(fastapi·slowapi 없음 + app/public_data 미복사)면 이 시험·이미지 점검이 둘 다 잡아냄."""
    old_layout = build_layout(DOCKERFILE, tmp_path / "old", skip=("backend/app/public_data",))
    report = image_check.scan(old_layout)
    assert {s.module for s in report.missing_local} >= {"app.public_data.repository", "app.public_data.gateway"}
    old_requirements = requirement_names(REQUIREMENTS) - {"fastapi", "slowapi", "starlette", "limits"}
    missing = missing_requirements(report, old_requirements)
    assert set(missing) == {"fastapi", "slowapi"} and missing["fastapi"].startswith("app/core/errors.py")
    lines = image_check.render(report)
    assert lines[0].startswith("×") and any("Dockerfile.crawler 에 COPY 추가" in line for line in lines)


def test_image_build_runs_the_self_check_as_the_runtime_user() -> None:
    """빌드 마지막 단계가 자기 점검(빠지면 빌드 실패) — 실행 사용자(USER aidul)로, ENTRYPOINT 보다 앞에서."""
    steps = dockerfile_instructions(DOCKERFILE.read_text(encoding="utf-8"))
    check = steps.index("RUN python -m crawler.image_check")
    assert steps.index("USER aidul") < check < next(i for i, s in enumerate(steps) if s.startswith("ENTRYPOINT"))


def test_self_check_command_passes_on_the_layout(layout: Path) -> None:
    """이미지 안에서처럼 실행(폴더를 작업 폴더로) — 파일 구성 + 이 환경에서의 실제 import 모두 통과."""
    res = subprocess.run([sys.executable, "-m", "crawler.image_check", "--root", str(layout)], cwd=layout,
                         capture_output=True, text=True, timeout=120, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.startswith("○ 수집 이미지 점검 통과") and "fastapi" in res.stdout


def test_requirements_crawler_versions_match_the_web_requirements() -> None:
    """두 파일의 같은 라이브러리는 같은 버전(한쪽만 올리면 수집 Job 과 웹이 다르게 동작)."""
    def pins(path: Path) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]+\])?==([^\s#;]+)", line.strip())
            if m:
                out[_normalize(m.group(1))] = m.group(2)
        return out

    web, crawler = pins(ROOT / "backend" / "requirements.txt"), pins(REQUIREMENTS)
    differ = {k: (crawler[k], web[k]) for k in crawler.keys() & web.keys() if crawler[k] != web[k]}
    assert differ == {}


def test_optional_imports_in_try_blocks_are_not_required(tmp_path: Path) -> None:
    """try/except ImportError 로 감싼 '있으면 쓰는' 라이브러리는 선택 — 로컬 모듈은 감싸도 필수."""
    pkg = tmp_path / "crawler"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "auto_run.py").write_text(
        "import json\ntry:\n    import chromedriver_py  # 선택\nexcept ImportError:\n    chromedriver_py = None\n"
        "def f():\n    try:\n        from app.public_data import repository\n    except Exception:\n        return None\n",
        encoding="utf-8")
    report = image_check.scan(tmp_path, entries=("crawler.auto_run",))
    assert [s.top for s in report.third_party] == ["chromedriver_py"] and report.third_party[0].optional
    assert "chromedriver_py" not in report.required_tops()
    assert [s.module for s in report.missing_local] == ["app.public_data"]
