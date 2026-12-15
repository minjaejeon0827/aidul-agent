# 아이들 에이전트 — 단일 이미지(프런트엔드 빌드 + FastAPI). 빌드 컨텍스트: 저장소 루트
#   docker build -t aidul-agent .
#   docker build --build-arg WITH_ML=true -t aidul-agent:ml .   # 양자화 주제 분류기(torch CPU) 포함

# ── 1단계: React + TypeScript 빌드 ─────────────────────────────
FROM node:22-slim AS web
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build            # 결과물 → /src/backend/static

# ── 2단계: Python 런타임 ──────────────────────────────────────
FROM python:3.13-slim AS runtime
ARG WITH_ML=false
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ENV=production \
    LOG_JSON=true \
    PORT=8080 \
    FONT_PATH=/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc

# 한글 카드 렌더링용 글꼴만 설치(빌드 도구는 설치하지 않음)
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements-ml.txt ./
RUN pip install -r requirements.txt \
 && if [ "$WITH_ML" = "true" ]; then pip install -r requirements-ml.txt --extra-index-url https://download.pytorch.org/whl/cpu; fi

COPY backend/app ./app
COPY backend/data/quotes ./data/quotes
COPY backend/data/drawings ./data/drawings
COPY backend/models ./models
COPY backend/scripts/publish_samples.py ./scripts/publish_samples.py
COPY --from=web /src/backend/static ./static
RUN python scripts/publish_samples.py

# 루트가 아닌 사용자로 실행, 쓰기는 reports·index 에만 허용
RUN useradd --uid 10001 --create-home aidul \
 && mkdir -p /app/reports /app/data/index \
 && chown -R aidul:aidul /app/reports /app/data/index
USER aidul

EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/healthz', timeout=4)"

# Cloud Run 은 PORT 를 주입합니다. 프록시 헤더를 믿을 주소는 FORWARDED_ALLOW_IPS(기본 '*' = 지금까지와 같음).
# Cloud Run 은 앞단 Google 프런트엔드만 접속하므로 '*' 그대로 두고, 로그인 속도 제한은 앱이 X-Forwarded-For 맨 오른쪽 값을 씀
# (TRUSTED_PROXY_HOPS=1). Docker Compose 는 앞단 프록시가 없어 127.0.0.1 로 바꿔 위조된 X-Forwarded-For 를 무시(2026-12-15).
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-*}\" --workers 2 --no-server-header"]
