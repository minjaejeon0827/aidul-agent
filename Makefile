# 아이들 에이전트 — 자주 쓰는 명령
PY ?= python3
BACKEND := backend
FRONTEND := frontend

.PHONY: install data web run mcp test e2e login-check env-check compose-up compose-down eval quantize crawl-fixture security redteam openapi all

install:            ## 의존성 설치(개발)
	cd $(BACKEND) && $(PY) -m pip install -r requirements-dev.txt
	cd $(FRONTEND) && npm ci

data:               ## 문구 데이터·골든셋·예시 그림 생성
	cd $(BACKEND) && $(PY) scripts/build_quote_dataset.py && $(PY) scripts/build_golden.py \
	  && $(PY) scripts/make_sample_drawings.py && $(PY) scripts/publish_samples.py

web:                ## 프런트엔드 빌드 → backend/static
	cd $(FRONTEND) && npm run build

run: web            ## API + 화면 실행(http://127.0.0.1:8000)
	cd $(BACKEND) && $(PY) -m uvicorn app.main:app --host 127.0.0.1 --port 8000

mcp:                ## MCP 서버(stdio)
	cd $(BACKEND) && $(PY) -m app.mcp_server.server

test:               ## pytest + vitest
	cd $(BACKEND) && $(PY) -m pytest tests -q --cov=app --cov=crawler
	cd $(FRONTEND) && npm test

e2e:                ## 브라우저 E2E(서버 실행 중이어야 함)
	cd $(BACKEND) && $(PY) e2e/run_e2e.py

login-check:        ## 데모 계정(demo·demo1~3)마다 실제 로그인 확인(서버 실행 중, backend/.env 의 계정 사용)
	cd $(BACKEND) && $(PY) ../deploy/gcp/verify_login.py --base http://127.0.0.1:8000 --env-file .env

env-check:          ## backend/.env 사전 점검(로컬 실행 기준, 비밀값 출력 없음)
	$(PY) deploy/local/env_check.py --env-file backend/.env --target local

compose-up:         ## 내 PC 운영 모드 리허설(Docker Compose): 점검 → 기동 → 데모 계정 로그인 확인(WSL·리눅스·맥)
	./deploy/local/compose.sh up

compose-down:       ## 리허설 끄기(DB 데이터는 남김)
	./deploy/local/compose.sh down

eval:               ## 골든셋 평가(검색·생성·그림 놀이·보안)
	cd $(BACKEND) && $(PY) -m evaluation.run_eval

quantize:           ## FP32 / PTQ 동적·정적 / QAT 비교
	cd $(BACKEND) && $(PY) -m quantization.run_quantization

crawl-fixture:      ## 수집 파이프라인(오프라인 고정본)
	cd $(BACKEND) && $(PY) -m crawler.run_crawl --fixtures tests/fixtures/crawler --out data/candidates_fixture

security:           ## Bandit + pip-audit
	cd $(BACKEND) && bandit -q -r app crawler && pip-audit -r requirements.txt

redteam:            ## Promptfoo 레드팀(서버 실행 중, AIDUL_API_KEY 필요)
	cd $(BACKEND) && npx promptfoo@0.126.0 eval -c redteam/promptfooconfig.yaml -o reports/tests/promptfoo.json

openapi:            ## OpenAPI 명세 내보내기
	cd $(BACKEND) && $(PY) scripts/export_openapi.py
