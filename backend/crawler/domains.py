"""자동 수집 도메인 승인·차단 CLI — ``python -m crawler.domains list|approve|block`` (crawler/discovery/domains.py)."""

from crawler.discovery.domains import main

if __name__ == "__main__":
    raise SystemExit(main())
