"""수집 이미지 자기 점검 — 수집기가 부르는 모든 모듈·라이브러리가 이미지 안에 있는지 '빌드할 때' 확인합니다(2026-12-18 오후).

왜 필요한가요?
    운영 12-18 12:12 「연동 상태」 '최근 자동 작품 찾기 — 수집기 종료 코드 1'. 작업 환경에서 수집 이미지와 같은 파일 구성
    (Dockerfile.crawler 의 COPY 목록)·같은 최소 의존성(requirements-crawler.txt)으로 실행하니 0.5초 만에
    ``ModuleNotFoundError: No module named 'fastapi'`` 로 끝났습니다. 작품 찾기(crawler.discover)가 공식 연설 Open API 를
    부르려고 ``app.core.errors`` 를 가져오는데, 그 파일이 FastAPI·SlowAPI 를 가져오고 수집 이미지에는 둘 다 없었습니다.
    12-10 부터 있던 문제지만 작품 찾기가 운영에서 한 번도 돌지 않아(12-18 오전 '기아 상태') 오늘 처음 드러났습니다.
    시험(pytest)은 웹·개발 의존성을 모두 깐 환경에서 돌아 이 차이를 볼 수 없었습니다.

어떻게 막나요?
    1. 이 점검을 Dockerfile.crawler 의 마지막 RUN 으로 실행 → 빠진 것이 있으면 **빌드가 실패**(00:00 운영이 아니라 배포 때 발견)
    2. 시험(tests/test_crawler_image.py)이 Dockerfile 의 COPY 목록으로 같은 폴더 구성을 만들고, 필요한 라이브러리가
       requirements-crawler.txt 에 모두 있는지 정적으로 확인

점검 방법:
    진입점(crawler.auto_run·run_crawl·verify_sources·discover·domains·curate)에서 시작해 ``import`` 문(파일 맨 위 + 함수 안 지연 import)을
    AST 로 따라가며 app·crawler 모듈 파일이 있는지 보고, 나머지(표준 라이브러리 제외) 라이브러리를 실제로 import 합니다.
    try/except ImportError 로 감싼 '있으면 쓰는' 라이브러리는 선택(없어도 통과)으로 봅니다.

사용:
    python -m crawler.image_check            # 이미지 안(빌드 때) — 실패하면 종료 코드 1
    python -m crawler.image_check --no-import --root <폴더>   # 파일 구성만(시험용)
"""

from __future__ import annotations

import argparse
import ast
import importlib
import logging
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# 수집 이미지에서 실행하는 진입점(auto_run 이 스케줄러를 통해 나머지를 별도 프로세스로 띄움)
ENTRY_MODULES: tuple[str, ...] = ("crawler.auto_run", "crawler.run_crawl", "crawler.verify_sources",
                                  "crawler.discover", "crawler.domains", "crawler.curate")  # curate: 2026-12-20
LOCAL_ROOTS: frozenset[str] = frozenset({"app", "crawler"})
# 이 예외를 잡는 try 안의 import 는 '있으면 쓰는' 선택 라이브러리
_OPTIONAL_GUARDS: frozenset[str] = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})


@dataclass(frozen=True)
class ImportSite:
    """import 문 하나: 가져오는 모듈 이름, 가져오는 파일·줄, try/except 로 감싸졌는지."""

    module: str
    source: str
    lineno: int
    optional: bool = False

    @property
    def top(self) -> str:
        """최상위 이름(fastapi.responses → fastapi)."""
        return self.module.split(".", 1)[0]

    def where(self) -> str:
        """사람이 읽는 위치(app/core/errors.py:12)."""
        return f"{self.source}:{self.lineno}"


@dataclass
class ImageReport:
    """점검 결과: 따라간 로컬 모듈, 필요한 라이브러리, 빠진 파일·라이브러리."""

    modules: dict[str, Path] = field(default_factory=dict)
    third_party: list[ImportSite] = field(default_factory=list)
    missing_local: list[ImportSite] = field(default_factory=list)
    missing_libraries: list[ImportSite] = field(default_factory=list)
    broken_modules: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """빠진 것이 하나도 없으면 True."""
        return not (self.missing_local or self.missing_libraries or self.broken_modules)

    def required_tops(self) -> set[str]:
        """꼭 있어야 하는 라이브러리 최상위 이름(선택 제외)."""
        return {site.top for site in self.third_party if not site.optional}


def module_file(root: Path, name: str) -> Path | None:
    """모듈 이름 → 파일(app.core.errors → root/app/core/errors.py, 패키지면 __init__.py). 없으면 None."""
    try:
        base = root.joinpath(*name.split("."))
        for candidate in (base.with_suffix(".py"), base / "__init__.py"):
            if candidate.is_file():
                return candidate
        return None
    except (OSError, ValueError):  # 이름이 경로로 쓸 수 없는 모양 — '없음'으로 봄
        logger.debug("모듈 파일 찾기 실패: %s", name)
        return None
    finally:
        pass  # 찾기만 하고 아무것도 열지 않음(정리할 자원 없음)


def _is_optional(handlers: list[ast.ExceptHandler]) -> bool:
    """except 절이 ImportError 류(또는 넓은 예외·맨 except)를 잡으면 True."""
    for handler in handlers:
        if handler.type is None:
            return True
        names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
        for node in names:
            if isinstance(node, ast.Name) and node.id in _OPTIONAL_GUARDS:
                return True
    return False


def _resolve_relative(package: str, level: int, module: str) -> str:
    """상대 import(from .x import y)를 절대 이름으로: 패키지에서 (level-1) 단계 올라간 뒤 module 을 붙임."""
    parts = package.split(".") if package else []
    base = parts[: max(len(parts) - (level - 1), 0)]
    return ".".join([*base, *([module] if module else [])])


def imports_in(path: Path, module_name: str, root: Path) -> list[ImportSite]:
    """파일 하나의 import 문을 모두 찾습니다(함수 안 지연 import 포함).

    Args:
        path: 파이썬 파일.
        module_name: 그 파일의 모듈 이름(상대 import 계산용).
        root: 이미지의 /app 에 해당하는 폴더(위치 표시용).

    Returns:
        ImportSite 목록. ``from 패키지 import 하위모듈`` 은 하위 모듈 파일이 있으면 그것도 넣습니다.
    """
    sites: list[ImportSite] = []
    rel = path.relative_to(root).as_posix()
    package = module_name if path.name == "__init__.py" else module_name.rpartition(".")[0]
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except (OSError, SyntaxError, UnicodeDecodeError) as exc:
        logger.warning("파일을 읽지 못했어요: %s (%s)", rel, type(exc).__name__)
        return sites

    def visit(node: ast.AST, optional: bool) -> None:
        if isinstance(node, ast.Try):
            guarded = optional or _is_optional(node.handlers)
            for child in node.body:
                visit(child, guarded)
            for child in [*node.orelse, *node.finalbody, *[h for h in node.handlers]]:
                visit(child, optional)
            return
        if isinstance(node, ast.Import):
            for alias in node.names:
                sites.append(ImportSite(alias.name, rel, node.lineno, optional))
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_relative(package, node.level, node.module or "") if node.level else (node.module or "")
            if base == "__future__":
                return
            sites.append(ImportSite(base, rel, node.lineno, optional))
            if base.split(".", 1)[0] in LOCAL_ROOTS:
                for alias in node.names:  # from app.public_data import catalog → app.public_data.catalog 도 파일
                    sub = f"{base}.{alias.name}"
                    if module_file(root, sub) is not None:
                        sites.append(ImportSite(sub, rel, node.lineno, optional))
        for child in ast.iter_child_nodes(node):
            visit(child, optional)

    try:
        visit(tree, False)
    finally:
        logger.debug("import 찾기: %s → %d개", rel, len(sites))
    return sites


def scan(root: Path, entries: tuple[str, ...] = ENTRY_MODULES) -> ImageReport:
    """진입점에서 시작해 로컬 모듈을 따라가며 필요한 파일·라이브러리를 모읍니다(import 는 하지 않음).

    Args:
        root: 이미지의 /app 에 해당하는 폴더(app·crawler 가 바로 아래).
        entries: 시작 모듈.

    Returns:
        ImageReport(modules·third_party·missing_local 채움).
    """
    report = ImageReport()
    queue: deque[str] = deque(entries)
    seen: set[str] = set()
    stdlib = set(sys.stdlib_module_names)
    try:
        while queue:
            name = queue.popleft()
            if name in seen:
                continue
            seen.add(name)
            path = module_file(root, name)
            if path is None:
                report.missing_local.append(ImportSite(name, "(진입점)", 0))
                continue
            report.modules[name] = path
            parts = name.split(".")
            for i in range(1, len(parts)):  # 상위 패키지 __init__.py 도 import 때 실행됨
                queue.append(".".join(parts[:i]))
            for site in imports_in(path, name, root):
                if site.top in LOCAL_ROOTS:
                    if module_file(root, site.module) is None:
                        report.missing_local.append(site)  # 예: app.public_data.repository — COPY 에서 빠진 파일
                    else:
                        queue.append(site.module)
                elif site.top not in stdlib and site.top != "__future__":
                    report.third_party.append(site)
        return report
    finally:
        logger.debug("수집 이미지 점검: 모듈 %d개 · 라이브러리 import %d곳", len(report.modules), len(report.third_party))


def try_imports(report: ImageReport, root: Path) -> ImageReport:
    """필요한 라이브러리와 로컬 모듈을 실제로 import 해 봅니다(이미지 안에서 — 빠진 패키지·전이 의존성까지 발견).

    Args:
        report: scan() 결과.
        root: sys.path 맨 앞에 넣을 폴더.

    Returns:
        같은 report(missing_libraries·broken_modules 채움).
    """
    added = str(root) not in sys.path
    if added:
        sys.path.insert(0, str(root))
    try:
        failed_tops: set[str] = set()
        for site in sorted(report.third_party, key=lambda s: (s.optional, s.top)):
            if site.top in failed_tops:
                continue
            try:
                importlib.import_module(site.top)
            except ImportError:
                failed_tops.add(site.top)
                if not site.optional:
                    report.missing_libraries.append(site)
        for name in sorted(report.modules):
            try:
                importlib.import_module(name)
            except ImportError as exc:
                report.broken_modules.append(f"{name}: {type(exc).__name__}: {exc}")
            except Exception as exc:  # noqa: BLE001 — import 때 다른 오류(설정 등)도 빌드에서 알려야 함
                report.broken_modules.append(f"{name}: {type(exc).__name__}: {str(exc)[:120]}")
        return report
    finally:
        if added:
            sys.path.remove(str(root))


def render(report: ImageReport) -> list[str]:
    """결과를 사람이 읽는 줄로(값·비밀 없음)."""
    lines: list[str] = []
    try:
        tops = sorted(report.required_tops())
        if report.ok:
            lines.append(f"○ 수집 이미지 점검 통과: 모듈 {len(report.modules)}개 · 라이브러리 {len(tops)}개({', '.join(tops)})")
            return lines
        lines.append("× 수집 이미지에 빠진 것이 있어요 — 이대로 배포하면 Job 이 'ModuleNotFoundError' 로 끝나요")
        for site in report.missing_local:
            lines.append(f"  - 파일 없음: {site.module} ({site.where()}) → deploy/gcp/Dockerfile.crawler 에 COPY 추가")
        for site in report.missing_libraries:
            lines.append(f"  - 라이브러리 없음: {site.top} ({site.where()}) → backend/requirements-crawler.txt 에 추가")
        for item in report.broken_modules:
            lines.append(f"  - 불러오기 실패: {item}")
        return lines
    except (TypeError, ValueError):  # 보고서 모양이 깨졌을 때도 '실패'는 알림
        logger.exception("점검 결과를 글로 바꾸지 못했어요")
        return ["× 수집 이미지 점검 결과를 만들지 못했어요"]
    finally:
        logger.debug("점검 결과 %d줄", len(lines))


def main(argv: list[str] | None = None) -> int:
    """명령줄 진입점. 통과 0, 빠진 것이 있으면 1, 실행 오류 2."""
    parser = argparse.ArgumentParser(description="수집 이미지 자기 점검(빠진 모듈·라이브러리)")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                        help="app·crawler 가 바로 아래에 있는 폴더(기본: 이 파일의 상위 — 이미지에서는 /app)")
    parser.add_argument("--no-import", action="store_true", help="파일 구성만 보고 라이브러리 import 는 하지 않음")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    try:
        report = scan(args.root.resolve())
        if not args.no_import:
            try_imports(report, args.root.resolve())
        for line in render(report):
            print(line)
        return 0 if report.ok else 1
    except Exception:  # 점검 도구 자체 오류 — 빌드를 멈추고 원인을 남김
        logger.exception("수집 이미지 점검 실패")
        return 2
    finally:
        logger.debug("수집 이미지 점검 끝")


if __name__ == "__main__":
    raise SystemExit(main())
