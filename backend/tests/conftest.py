"""pytest 공통 설정.

- 앱을 import 하기 전에 ENV=test 로 고정합니다(속도 제한 저장소·세션 저장소가 메모리를 쓰게).
- 기본은 MySQL·Redis·OpenAI 없이 도는 '격리 모드'입니다. MySQL 통합 테스트는 tests/test_mysql_integration.py 에서
  AIDUL_TEST_MYSQL=1 일 때만 실제 DB(aidul_test)에 붙습니다.
"""

from __future__ import annotations

import io
import os

os.environ.update({
    "ENV": "test",
    "USE_MYSQL": "false",
    "REDIS_URL": "",
    "LLM_PROVIDER": "offline",
    "API_KEYS": "test-service-key",
    "JWT_SECRET": "test-jwt-secret-0123456789abcdef0123456789",
    "DEMO_USERNAME": "demo",
    "DEMO_PASSWORD": "demo-pass-1234",
    # 개발자 .env 의 데모 계정 설정(DEMO_ACCOUNTS·약한 비밀번호 허용 등)이 테스트에 섞이지 않게 고정
    "DEMO_ACCOUNTS": "",
    "DEMO_ALLOW_WEAK_PASSWORD": "",
    "DEMO_ACCOUNTS_EXPIRE_AT": "",
    "DEMO_ACCOUNTS_VERSION": "0",
    "TRUSTED_PROXY_HOPS": "0",
    "LOG_JSON": "false",
    "OPENAI_API_KEY": "",
    "TOPIC_CLASSIFIER_PATH": "",
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.core.rate_limit import limiter  # noqa: E402
from app.main import create_app  # noqa: E402

API_KEY = "test-service-key"


def make_settings(**overrides) -> Settings:
    """테스트 설정(메모리 저장소, 오프라인 LLM)."""
    base = dict(env="test", use_mysql=False, redis_url=None, llm_provider="offline", api_keys=API_KEY,
                jwt_secret="test-jwt-secret-0123456789abcdef0123456789", demo_username="demo",
                demo_password="demo-pass-1234", topic_classifier_path=None,
                allowed_hosts="testserver,localhost,127.0.0.1", cors_origins="http://localhost:5173")
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(scope="session")
def settings() -> Settings:
    """세션 공용 설정."""
    return make_settings()


@pytest.fixture(scope="session")
def app(settings):
    """앱 인스턴스(세션 공용 — 인덱스 로딩 비용을 한 번만)."""
    return create_app(settings)


@pytest.fixture()
def client(app):
    """lifespan 을 포함한 TestClient. 테스트마다 속도 제한 카운터를 비웁니다."""
    limiter.reset()
    with TestClient(app) as c:
        yield c
    limiter.reset()


@pytest.fixture()
def api_headers() -> dict[str, str]:
    """서비스 API 키 헤더."""
    return {"X-API-Key": API_KEY}


def png_bytes(color=(80, 140, 230), size=(320, 240)) -> bytes:
    """테스트용 PNG 바이트."""
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def sample_png() -> bytes:
    """예시 그림(집) PNG."""
    from pathlib import Path

    return (Path(__file__).resolve().parents[1] / "data" / "drawings" / "house.png").read_bytes()
