"""Open API 클라이언트 레지스트리(팩토리)."""

from __future__ import annotations

import json
import logging
import os
from urllib.parse import unquote

import httpx

from app.core.config import Settings
from app.core.errors import ServiceError
from app.openapi_clients.base import OpenApiClient, OpenApiResult, TTLCache
from app.openapi_clients.clients import (
    ALL_CLIENTS,
    DEFAULT_OPERATIONS,
    AssemblyClient,
    CareerNetClient,
    EasyLawClient,
    KosisClient,
    NlIsbnClient,
)

logger = logging.getLogger(__name__)

DATA_GO_KR_ENV = "DATA_GO_KR_SERVICE_KEY"
# 전용 키를 쓰는 소스. 나머지는 모두 공공데이터포털(data.go.kr) 키 하나를 함께 씁니다.
# 생활법령 3종(검색·백문백답·분류검색)은 '생활법령 공동활용센터(open.easylaw.go.kr)' 키를 SERVICE-KEY 헤더로 보냅니다.
_DEDICATED_KEY_ENV: dict[type[OpenApiClient], str] = {
    KosisClient: "KOSIS_API_KEY",
    CareerNetClient: "CAREERNET_API_KEY",
    EasyLawClient: "EASYLAW_API_KEY",
    NlIsbnClient: "NL_CERT_KEY",  # 14. 국립중앙도서관 ISBN 서지정보(cert_key)
    AssemblyClient: "ASSEMBLY_API_KEY",  # 15·17·18. 열린국회정보(KEY). 16. 외교부 연설문은 공공데이터포털 키
}


def key_env_for(cls: type[OpenApiClient]) -> str:
    """클라이언트 클래스가 쓰는 인증키 환경변수 이름(상속 관계까지 확인)."""
    for base, env in _DEDICATED_KEY_ENV.items():
        if issubclass(cls, base):
            return env
    return DATA_GO_KR_ENV


class OpenApiRegistry:
    """source 이름 → 클라이언트 인스턴스."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        cache = TTLCache(settings.openapi_cache_ttl_s)
        operations = dict(DEFAULT_OPERATIONS)
        try:
            operations.update(json.loads(os.environ.get("OPENAPI_OPERATIONS", "{}") or "{}"))
        except json.JSONDecodeError:
            logger.error("OPENAPI_OPERATIONS JSON 형식 오류 — 기본값 사용")
        self.clients: dict[str, OpenApiClient] = {}
        self.key_env: dict[str, str] = {}
        for cls in ALL_CLIENTS:
            env = key_env_for(cls)
            key = getattr(settings, env.lower()).get_secret_value().strip().strip('"').strip("'")
            if "%" in key:
                # 'Encoding' 키(%2B·%3D 포함)를 넣어도 동작하도록 한 번 풀어 둡니다.
                # httpx 가 쿼리를 다시 인코딩하므로 원본(Decoding) 키로 보내야 이중 인코딩이 안 됩니다.
                key = unquote(key)
            self.clients[cls.source] = cls(key, settings.openapi_timeout_s, cache, operations, transport)
            self.key_env[cls.source] = env

    def list_sources(self) -> list[dict]:
        """사용 가능한 소스 목록."""
        return [{"source": c.source, "title": c.title, "params": sorted(c.allowed_params), "license": c.license_note,
                 "configured": bool(c.api_key), "key_env": self.key_env[c.source]} for c in self.clients.values()]

    async def fetch(self, source: str, params: dict, use_cache: bool = True) -> OpenApiResult:
        """소스별 호출.

        Args:
            source: 소스 이름.
            params: 쿼리 파라미터(소스별 화이트리스트로 검증).
            use_cache: False 면 캐시를 건너뜁니다(연동 점검용).
        """
        client = self.clients.get(source)
        if client is None:
            raise ServiceError(404, "UNKNOWN_SOURCE", "알 수 없는 Open API 소스입니다.")
        return await client.fetch(params, use_cache=use_cache)
