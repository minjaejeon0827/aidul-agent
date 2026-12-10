"""수집기 — 정적 페이지(httpx) / 동적 페이지(Selenium 헤드리스 크롬).

디자인 패턴: Strategy(페이지 성격에 따라 가져오기 방식 교체) + Template Method(공통 안전 검사).

공통 안전 장치
- 허용 호스트 목록 밖 URL 거부(SSRF·의도치 않은 수집 방지)
- robots.txt 준수(금지 경로는 건너뜀), 요청 간격(기본 3초) 유지
- 응답 크기 상한, 타임아웃, 명시적 User-Agent
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

logger = logging.getLogger(__name__)


class FetchBlocked(Exception):
    """정책(허용 호스트·robots.txt)으로 수집이 막혔을 때."""


@dataclass
class FetchPolicy:
    """수집 정책."""

    user_agent: str
    allowed_hosts: set[str]
    interval_seconds: float = 3.0
    max_bytes: int = 3_000_000
    timeout_seconds: float = 20.0
    respect_robots: bool = True


class RobotsGate:
    """호스트별 robots.txt 캐시와 판정."""

    def __init__(self, policy: FetchPolicy, client: httpx.Client) -> None:
        """정책과 HTTP 클라이언트를 받습니다."""
        self.policy = policy
        self.client = client
        self._cache: dict[str, RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        """URL 수집 허용 여부. robots.txt 를 못 읽으면(네트워크 오류) 보수적으로 금지합니다."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        try:
            if not self.policy.respect_robots:
                return True
            if origin not in self._cache:
                parser = RobotFileParser()
                try:
                    resp = self.client.get(origin + "/robots.txt")
                    if resp.status_code >= 400:
                        parser.parse([])  # robots.txt 없음 → 전체 허용(표준 해석)
                    else:
                        parser.parse(resp.text.splitlines())
                    self._cache[origin] = parser
                except httpx.HTTPError:
                    logger.warning("robots.txt 확인 실패 → 보수적으로 수집하지 않음: %s", origin)
                    self._cache[origin] = None
            parser = self._cache[origin]
            return bool(parser and parser.can_fetch(self.policy.user_agent, url))
        finally:
            logger.debug("robots 판정 완료 %s", url)


class Fetcher(ABC):
    """수집기 기본 클래스(Template Method)."""

    def __init__(self, policy: FetchPolicy) -> None:
        """정책을 받습니다."""
        self.policy = policy
        self._last_request = 0.0

    def _gate(self, url: str) -> None:
        """허용 호스트·robots·요청 간격(모든 가져오기 공통)."""
        host = (urlsplit(url).hostname or "").lower()
        if urlsplit(url).scheme not in {"http", "https"} or host not in self.policy.allowed_hosts:
            raise FetchBlocked(f"허용되지 않은 호스트: {host}")
        if not self.robots_allowed(url):
            raise FetchBlocked(f"robots.txt 금지: {url}")
        wait = self.policy.interval_seconds - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)

    def fetch(self, url: str) -> str:
        """허용 호스트·robots·간격을 확인한 뒤 HTML 을 가져옵니다."""
        try:
            self._gate(url)
            html = self._fetch(url)
            if len(html.encode("utf-8", "ignore")) > self.policy.max_bytes:
                raise FetchBlocked(f"응답이 너무 큼: {url}")
            return html
        finally:
            self._last_request = time.monotonic()
            logger.info("fetch 완료 시도 %s (%s)", url, type(self).__name__)

    @abstractmethod
    def robots_allowed(self, url: str) -> bool:
        """robots.txt 허용 여부."""

    @abstractmethod
    def _fetch(self, url: str) -> str:
        """실제 가져오기."""

    def close(self) -> None:
        """자원을 정리합니다."""


class HttpxFetcher(Fetcher):
    """정적 HTML 수집기."""

    def __init__(self, policy: FetchPolicy, transport: httpx.BaseTransport | None = None) -> None:
        """httpx 클라이언트를 준비합니다(테스트용 transport 주입 가능)."""
        super().__init__(policy)
        self.client = httpx.Client(headers={"User-Agent": policy.user_agent}, timeout=policy.timeout_seconds,
                                   follow_redirects=True, transport=transport)
        self.robots = RobotsGate(policy, self.client)

    def robots_allowed(self, url: str) -> bool:
        """robots 판정."""
        return self.robots.allowed(url)

    def fetch_bytes(self, url: str, max_bytes: int | None = None) -> tuple[bytes, str]:
        """PDF(국회 회의록) 같은 바이너리를 같은 안전 장치(허용 호스트·robots·간격·크기)로 받습니다."""
        limit = max_bytes or self.policy.max_bytes
        try:
            self._gate(url)
            with self.client.stream("GET", url) as resp:
                if (resp.url.host or "").lower() not in self.policy.allowed_hosts:
                    raise FetchBlocked(f"리다이렉트로 허용 밖 호스트 이동: {resp.url.host}")
                resp.raise_for_status()
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise FetchBlocked(f"응답이 너무 큼: {url}")
                    chunks.append(chunk)
                return b"".join(chunks), resp.headers.get("Content-Type", "")
        finally:
            self._last_request = time.monotonic()
            logger.info("fetch_bytes 완료 시도 %s", url)

    def _fetch(self, url: str) -> str:
        """GET 후 본문을 반환합니다. 리다이렉트 최종 호스트도 다시 검사합니다."""
        try:
            resp = self.client.get(url)
            final_host = (resp.url.host or "").lower()
            if final_host not in self.policy.allowed_hosts:
                raise FetchBlocked(f"리다이렉트로 허용 밖 호스트 이동: {final_host}")
            resp.raise_for_status()
            return resp.text
        except httpx.HTTPError:
            logger.exception("정적 수집 실패 %s", url)
            raise

    def close(self) -> None:
        """연결을 닫습니다."""
        try:
            self.client.close()
        except Exception:
            logger.warning("httpx 종료 오류", exc_info=True)


class SeleniumFetcher(Fetcher):
    """JS 렌더링이 필요한 페이지용 헤드리스 크롬 수집기."""

    def __init__(self, policy: FetchPolicy, wait_selector: str | None = None, page_load_timeout: int = 30) -> None:
        """크롬 드라이버를 지연 생성합니다."""
        super().__init__(policy)
        self.wait_selector = wait_selector
        self.page_load_timeout = page_load_timeout
        self._driver = None
        self._robots_client = httpx.Client(headers={"User-Agent": policy.user_agent}, timeout=policy.timeout_seconds)
        self.robots = RobotsGate(policy, self._robots_client)

    def robots_allowed(self, url: str) -> bool:
        """robots 판정."""
        return self.robots.allowed(url)

    @staticmethod
    def _service():
        """크롬 버전과 맞는 chromedriver 를 고릅니다.

        우선순위: CHROMEDRIVER_PATH 환경 변수 → chromedriver-py 패키지(크롬 버전과 같은 번호로 고정) → Selenium Manager.
        """
        import os

        from selenium.webdriver.chrome.service import Service

        path = os.getenv("CHROMEDRIVER_PATH")
        if not path:
            try:
                from chromedriver_py import binary_path

                path = binary_path
            except ImportError:
                path = None
        logger.info("chromedriver 경로: %s", path or "Selenium Manager 자동 탐색")
        return Service(executable_path=path) if path else Service()

    def _driver_or_create(self):
        """헤드리스 크롬 드라이버를 만듭니다."""
        if self._driver is None:
            import os

            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options

            opts = Options()
            for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                        "--disable-extensions", f"--user-agent={self.policy.user_agent}"):
                opts.add_argument(arg)
            binary = os.getenv("CHROME_BINARY")  # 컨테이너(Cloud Run Job)의 /usr/bin/chromium 처럼 크롬 위치를 지정할 때
            if binary:
                opts.binary_location = binary
            self._driver = webdriver.Chrome(options=opts, service=self._service())
            self._driver.set_page_load_timeout(self.page_load_timeout)
            logger.info("헤드리스 크롬 시작")
        return self._driver

    def _fetch(self, url: str) -> str:
        """페이지를 열고 선택자가 나타날 때까지 기다린 뒤 HTML 을 반환합니다."""
        from selenium.common.exceptions import TimeoutException
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as ec
        from selenium.webdriver.support.ui import WebDriverWait

        driver = self._driver_or_create()
        try:
            driver.get(url)
            final_host = (urlsplit(driver.current_url).hostname or "").lower()
            if final_host not in self.policy.allowed_hosts:
                raise FetchBlocked(f"리다이렉트로 허용 밖 호스트 이동: {final_host}")
            if self.wait_selector:
                try:
                    WebDriverWait(driver, 15).until(
                        ec.presence_of_element_located((By.CSS_SELECTOR, self.wait_selector)))
                except TimeoutException:
                    logger.warning("선택자 대기 시간 초과(%s) — 현재 HTML 로 진행", self.wait_selector)
            return driver.page_source
        except Exception:
            logger.exception("Selenium 수집 실패 %s", url)
            raise

    def close(self) -> None:
        """브라우저와 HTTP 클라이언트를 닫습니다."""
        try:
            if self._driver is not None:
                self._driver.quit()
            self._robots_client.close()
        except Exception:
            logger.warning("Selenium 종료 오류", exc_info=True)
        finally:
            self._driver = None
