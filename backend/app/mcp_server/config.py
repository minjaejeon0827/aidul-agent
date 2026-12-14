"""MCP 서버 설정.

아이들 에이전트 MCP 서버는 백엔드 REST API 앞에 놓이는 얇은 프록시(Facade)입니다.
LLM·DB 에 직접 접근하지 않고, 서비스 API 키(X-API-Key)로 백엔드를 호출하므로
가드·속도 제한·감사 로그가 웹 화면과 똑같이 적용됩니다.

환경 변수 접두사: ``AIDUL_MCP_`` (프로젝트 이름을 'aidul' 로 바꾼 경우를 위해 ``AIDUL_MCP_`` 도 읽습니다.
둘 다 있으면 ``AIDUL_MCP_`` 가 우선입니다.)
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILES = (".env", str(BACKEND_DIR / ".env"))
ALT_PREFIX = "AIDUL_MCP_"  # 프로젝트 이름을 'aidul' 로 바꾼 .env 도 읽습니다(우선순위는 AIDUL_MCP_ 다음)


class MCPSettings(BaseSettings):
    """MCP 서버 실행 설정."""

    # .env 는 backend 폴더 것을 씁니다(어느 폴더에서 실행해도 같은 설정).
    model_config = SettingsConfigDict(env_prefix="AIDUL_MCP_", env_file=ENV_FILES, extra="ignore")

    api_base_url: str = Field(default="http://127.0.0.1:8000")
    api_key: SecretStr = SecretStr("")
    timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    max_retries: int = Field(default=2, ge=0, le=5)

    transport: Literal["stdio", "streamable-http"] = Field(default="stdio")
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8765, ge=1024, le=65535)
    # streamable-http 로 외부에 열 때 필요한 Bearer 토큰(콤마 구분). 비어 있으면 로컬(127.0.0.1)에서만 허용.
    access_tokens: SecretStr = SecretStr("")
    public_url: str = Field(default="http://127.0.0.1:8765")

    # 그림 파일을 경로로 받을 때 허용하는 디렉터리(그 밖의 경로는 거부 — 임의 파일 읽기 방지)
    image_dir: Path | None = Field(default=None)
    max_image_bytes: int = Field(default=12 * 1024 * 1024, ge=1024)  # 휴대폰 원본 사진(백엔드 DRAWING_MAX_BYTES 와 같게)

    @classmethod
    def settings_customise_sources(cls, settings_cls: type[BaseSettings], init_settings: PydanticBaseSettingsSource,
                                   env_settings: PydanticBaseSettingsSource, dotenv_settings: PydanticBaseSettingsSource,
                                   file_secret_settings: PydanticBaseSettingsSource
                                   ) -> tuple[PydanticBaseSettingsSource, ...]:
        """우선순위: 생성자 인자 > AIDUL_MCP_(환경변수 > .env) > AIDUL_MCP_(환경변수 > .env)."""
        return (init_settings, env_settings, dotenv_settings,
                EnvSettingsSource(settings_cls, env_prefix=ALT_PREFIX),
                DotEnvSettingsSource(settings_cls, env_file=getattr(dotenv_settings, "env_file", ENV_FILES),
                                     env_prefix=ALT_PREFIX),
                file_secret_settings)

    @property
    def http_url(self) -> str:
        """streamable-http 접속 주소(로컬 점검용)."""
        host = "127.0.0.1" if self.host in {"0.0.0.0", "::", ""} else self.host  # nosec B104 — 바인드 주소를 접속 주소로 바꿀 뿐
        return f"http://{host}:{self.port}/mcp"

    @field_validator("api_base_url")
    @classmethod
    def _strip_slash(cls, value: str) -> str:
        """끝의 슬래시를 제거하고 http(s) 스킴만 허용합니다."""
        try:
            if not value.startswith(("http://", "https://")):
                raise ValueError("api_base_url 은 http:// 또는 https:// 로 시작해야 합니다.")
            return value.rstrip("/")
        finally:
            logger.debug("MCP api_base_url 검증 완료")

    def token_list(self) -> list[str]:
        """허용 Bearer 토큰 목록을 반환합니다."""
        try:
            return [t.strip() for t in self.access_tokens.get_secret_value().split(",") if t.strip()]
        except Exception:
            logger.exception("MCP 토큰 파싱 실패")
            return []


def env_source(field: str) -> str | None:
    """설정값을 준 환경변수 이름(AIDUL_MCP_… 또는 AIDUL_MCP_…). 값이 아니라 '이름'만 돌려줍니다."""
    try:
        import os

        from dotenv import dotenv_values

        names = [f"AIDUL_MCP_{field.upper()}", f"{ALT_PREFIX}{field.upper()}"]
        file_values: dict[str, str | None] = {}
        for path in ENV_FILES:
            if Path(path).is_file():
                file_values.update({k.upper(): v for k, v in dotenv_values(path).items()})
        for name in names:  # 우선순위와 같은 순서
            if os.environ.get(name) or file_values.get(name):
                return name
        return None
    except Exception:
        logger.debug("MCP 설정 출처 확인 실패", exc_info=True)
        return None


@lru_cache
def get_mcp_settings() -> MCPSettings:
    """설정 싱글턴을 반환합니다."""
    return MCPSettings()
