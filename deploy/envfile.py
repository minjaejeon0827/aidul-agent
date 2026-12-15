"""`.env` 파일을 **Docker Compose·python-dotenv 와 같은 규칙**으로 읽고, 배포를 깨뜨리는 줄을 찾습니다(표준 라이브러리만).

왜 따로 두나(2026-12-15 Compose 기동 실패):
    ``MYSQL_UNIX_SOCKET=              # Cloud SQL: …`` 처럼 **값이 비어 있고 같은 줄 뒤에 주석**이 있으면
    Docker Compose(compose-go dotenv)와 python-dotenv 둘 다 ``=`` 뒤 공백을 먼저 지운 다음 ``" #"``(공백+#)만
    주석으로 보므로, 주석 글자 ``# Cloud SQL: …`` 가 그대로 **값**이 됩니다. 앱은 그 글자를 유닉스 소켓 경로로 써서
    ``Can't connect to MySQL server on 'localhost' ([Errno 2] …)`` 로 멈췄습니다.
    배포 도구(사전 점검·로그인 확인)가 앱·Compose 와 **똑같이** 읽어야 '점검은 통과했는데 실제로는 실패'가 없습니다.

규칙(compose-go ``dotenv/parser.go`` 와 python-dotenv 1.x 에서 확인):
    - 빈 줄·``#`` 로 시작하는 줄은 무시, ``export KEY=`` 허용.
    - ``=`` 뒤 공백·탭은 지움 → 따옴표로 시작하면 따옴표 안이 값.
    - 따옴표가 없으면 그 줄 끝까지가 값이고, ``" #"``(공백 다음 #) 부터는 주석으로 잘라 냄.
      그래서 ``KEY=   # 설명`` 은 값이 ``# 설명`` 입니다(공백이 이미 지워져 ``" #"`` 가 없음).
    - Compose 는 따옴표 없는 값과 큰따옴표 값의 ``$VAR``·``${VAR}`` 를 셸 변수로 바꿉니다(python-dotenv 는 ``${VAR}`` 만).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger("aidul.deploy.envfile")

# compose-go isSpace 와 같은 공백 문자
_SPACE = "\t\v\f\r \x85\xa0"
_KEY_RE = re.compile(r"([A-Za-z0-9_.\-\[\]]+)[" + re.escape(_SPACE) + r"]*=")


@dataclass(frozen=True)
class EnvLine:
    """`.env` 의 값 있는 한 줄.

    Attributes:
        lineno: 1부터 세는 줄 번호.
        key: 변수 이름.
        value: Compose·python-dotenv 가 읽는 값.
        quote: 값을 둘러싼 따옴표(``'``·``"``), 없으면 빈 문자열.
        comment_as_value: ``KEY=   # 설명`` 처럼 주석이 값이 되어 버린 줄인지.
        raw: 원래 줄(줄바꿈 제외).
    """

    lineno: int
    key: str
    value: str
    quote: str
    comment_as_value: bool
    raw: str


@dataclass
class EnvFile:
    """읽은 `.env` 전체.

    Attributes:
        lines: 값 있는 줄 목록(파일 순서).
        crlf: 윈도 줄바꿈(CRLF)이 섞여 있는지.
        bom: 파일 앞에 UTF-8 BOM 이 있는지.
    """

    lines: list[EnvLine] = field(default_factory=list)
    crlf: bool = False
    bom: bool = False

    def as_dict(self) -> dict[str, str]:
        """같은 키가 여러 번이면 마지막 값(Compose·python-dotenv 와 같음)."""
        return {line.key: line.value for line in self.lines}

    def duplicates(self) -> list[str]:
        """두 번 이상 나온 키 이름."""
        seen: dict[str, int] = {}
        for line in self.lines:
            seen[line.key] = seen.get(line.key, 0) + 1
        return sorted(k for k, n in seen.items() if n > 1)


def _parse_line(lineno: int, raw: str) -> EnvLine | None:
    """한 줄을 읽습니다. 값이 없는 줄(주석·빈 줄·형식 밖)은 ``None``."""
    line = raw.lstrip(_SPACE)
    if not line or line.startswith("#"):
        return None
    if line.startswith("export") and line[6:7] in tuple(_SPACE):
        line = line[6:].lstrip(_SPACE)
    match = _KEY_RE.match(line)
    if not match:
        return None
    key = match.group(1)
    rest = line[match.end():].lstrip(_SPACE)
    if rest[:1] in ("'", '"'):
        quote = rest[0]
        end = rest.find(quote, 1)
        value = rest[1:end] if end > 0 else rest[1:]
        return EnvLine(lineno, key, value, quote, False, raw)
    value = rest.split(" #", 1)[0].rstrip(_SPACE)
    return EnvLine(lineno, key, value, "", value.startswith("#"), raw)


def parse_env_text(text: str) -> EnvFile:
    """`.env` 내용 전체를 읽습니다.

    Args:
        text: 파일 내용.

    Returns:
        읽은 결과(값 있는 줄·CRLF·BOM 여부).
    """
    result = EnvFile()
    try:
        if text.startswith("﻿"):
            result.bom = True
            text = text[1:]
        result.crlf = "\r\n" in text
        for lineno, raw in enumerate(text.splitlines(), start=1):
            parsed = _parse_line(lineno, raw)
            if parsed is not None:
                result.lines.append(parsed)
        return result
    except Exception:
        logger.exception(".env 읽기 실패")
        raise
    finally:
        logger.debug(".env 읽기 끝: %d줄", len(result.lines))


def read_env_values(text: str) -> dict[str, str]:
    """`.env` 내용 → {키: 값}. 앱·Compose 가 보는 값과 같습니다."""
    return parse_env_text(text).as_dict()


def compose_interpolates(line: EnvLine) -> bool:
    """Compose 가 ``$`` 를 셸 변수로 바꿔 값이 달라지는 줄인지(작은따옴표 값은 그대로)."""
    return "$" in line.value and line.quote != "'"


def fix_comment_lines(text: str) -> tuple[str, list[str]]:
    """``KEY=   # 설명`` 줄을 ``# 설명`` + ``KEY=`` 두 줄로 고칩니다(값은 원래 뜻대로 빈 값).

    Args:
        text: `.env` 내용.

    Returns:
        (고친 내용, 고친 키 이름 목록). 나머지 줄은 한 글자도 바꾸지 않습니다.
    """
    fixed_keys: list[str] = []
    try:
        newline = "\r\n" if "\r\n" in text else "\n"
        out: list[str] = []
        for lineno, raw in enumerate(text.splitlines(), start=1):
            parsed = _parse_line(lineno, raw)
            if parsed is None or not parsed.comment_as_value:
                out.append(raw)
                continue
            indent = raw[: len(raw) - len(raw.lstrip(_SPACE))]
            comment = raw.split("=", 1)[1].lstrip(_SPACE)
            out.append(f"{indent}{comment}")
            out.append(f"{indent}{parsed.key}=")
            fixed_keys.append(parsed.key)
        result = newline.join(out)
        if text.endswith(("\n", "\r\n")):
            result += newline
        return result, fixed_keys
    except Exception:
        logger.exception("주석 줄 고치기 실패")
        raise
    finally:
        logger.debug("주석 줄 고침: %s", fixed_keys)


def set_value(text: str, key: str, value: str) -> str:
    """키의 값을 바꾸거나(마지막 줄) 없으면 끝에 더합니다. 다른 줄은 그대로 둡니다.

    공백·``#``·``$``·따옴표·역슬래시가 없으면 그대로, 있으면 작은따옴표로 감싸 씁니다(Compose·python-dotenv 모두
    작은따옴표 안은 글자 그대로 — 변수 치환·주석 해석 없음). 작은따옴표가 들어 있으면 안전하게 쓸 수 없어 거부합니다.

    Args:
        text: `.env` 내용.
        key: 변수 이름.
        value: 새 값.
    """
    if "\n" in value or "\r" in value:
        raise ValueError("값에 줄바꿈을 넣을 수 없어요")
    if re.fullmatch(r"[^\s#'\"$\\]*", value):
        line_value = value
    elif "'" not in value:
        line_value = f"'{value}'"
    else:
        raise ValueError(f"{key} 값에 작은따옴표가 있어 자동으로 쓸 수 없어요 — 직접 고쳐 주세요")
    newline = "\r\n" if "\r\n" in text else "\n"
    rows = text.splitlines()
    target = None
    for idx, raw in enumerate(rows):
        parsed = _parse_line(idx + 1, raw)
        if parsed is not None and parsed.key == key:
            target = idx
    if target is None:
        rows.append(f"{key}={line_value}")
    else:
        rows[target] = f"{key}={line_value}"
    return newline.join(rows) + newline
