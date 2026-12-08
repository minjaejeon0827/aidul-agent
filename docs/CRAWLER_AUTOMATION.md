# 웹크롤러(Selenium·BS4) 자동 수집 — 설계·운영 문서

> 한 줄 요약: **웹 서버(FastAPI)를 켜 두면 개발자가 명령을 치지 않아도, 이용이 적은 00:00~06:00(한국 시각)에 10분마다 '할 일'을 확인해 수집기를 별도 프로세스로 돌리고, 결과를 MySQL 에 저장합니다. 06:00 이 되면 스스로 멈춥니다.** 운영(GCP)에서는 같은 코드를 Cloud Scheduler → Cloud Run Job 으로 실행합니다.

관련 문서: [아키텍처 §5 웹크롤러](ARCHITECTURE.md#5-웹크롤러seleniumbs4-수집-구성) · [ERD](ERD.md) · [실행 가이드 §8](RUN_GUIDE.md) · [라벨 기준서 §1](LABEL_GUIDELINE.md) · 양식: [자동 수집 일일 점검표](templates/CRAWL_DAILY_CHECK_TEMPLATE.md), [수집처 추가 요청서](templates/CRAWL_SOURCE_REQUEST_TEMPLATE.md)

---

## 1. 무엇이 문제였나

| 지금까지 | 문제 |
|---|---|
| 개발자가 `python -m crawler.run_crawl --out data/candidates --mysql`, `python -m crawler.verify_sources` 를 **직접** 쳐야 수집·원문 대조가 됨 | 사람이 잊으면 후보가 쌓이지 않고, 출처 페이지가 바뀌어도(원문 대조 `mismatch`) 아무도 모름 |
| 수집 결과는 CSV·`quote_candidates` 에만 남고, **언제·어느 소스가 실패했는지** 기록이 없음 | 사이트 장애·차단을 뒤늦게 발견 |
| 원문 대조 결과는 `reports/source_verification.json` 파일에만 있음 | 여러 서버·운영 환경에서 조회 불가 |

## 2. 요구사항과 제약

| ID | 요구 | 어떻게 맞췄나 |
|---|---|---|
| FR-C1 | 개발자 명령 없이, 웹 애플리케이션이 실행되면 자동으로 수집 | FastAPI `lifespan` 에서 자동 수집 스케줄러를 켬(§4) |
| FR-C2 | 수집한 데이터를 DB 에 모두 저장 | 후보 → `quote_candidates`, 원문 대조 판정 → `quote_source_checks`, 실행 기록 → `crawl_runs`, 소스 상태 → `crawl_source_state`(§6) |
| FR-C3 | 이용이 적은 시간대(00:00~06:00)에 10분마다, 06:00 이후 종료 | `CRAWL_WINDOW_START/END`, `CRAWL_INTERVAL_MINUTES`, 06:00 마감(§4.3) |
| NFR-C1 | 여러 사용자가 쓰는 동안 느려지거나 오류가 나면 안 됨 | 보호 장치 8가지(§5) + 부하 측정(§11): 4만 건 요청 중 오류 0건 |
| NFR-C2 | 금지 기술 미사용(AWS·SQLAlchemy·SQLite·NoSQL·Flask·Django·Gradio·Streamlit·Triton·ONNX·TensorRT) | 표준 라이브러리 asyncio·subprocess + PyMySQL(`%s` 바인딩)만 사용. 새 의존성 없음 |
| NFR-C3 | robots.txt·요청 간격 등 수집 예절, 저작권 | 기존 수집기 정책(robots 확인, 허용 호스트, 3초 간격)을 그대로 쓰고, 성공한 소스는 **하룻밤에 한 번**만 다시 받음 |
| NFR-C4 | 아동 안전: 사람이 검토하지 않은 문장이 추천에 나오면 안 됨 | 자동 수집은 `quotes`(서비스 문구)를 **절대 바꾸지 않음**. 후보는 `status=collected` 로만 쌓이고, 서비스 반영은 사람이 검토 후(라벨 기준서 §1 ④~⑥) |
| NFR-C5 | 로컬(Windows PC)과 운영(GCP Cloud Run) 모두 | 로컬: 웹 서버 안 스케줄러 / 운영: Cloud Scheduler → Cloud Run Job. **같은 코드**(§3 결정) |

---

## 3. ADR: 웹크롤러 자동 수집 방식

- 날짜: 2026-12-08 · 상태: 승인(스테이징 확인 전) · 관련 요구사항: FR-C1~C3, NFR-C1~C5

### 배경

수집기는 CPU(크롬 렌더링·lxml 파싱·Kiwi 형태소 분석)와 네트워크 대기(요청 간격 3초)를 모두 씁니다. FastAPI 는 이벤트 루프 하나로 여러 사용자의 요청을 번갈아 처리하므로, **이벤트 루프 안에서 오래 걸리는 동기 코드를 돌리면 그동안 모든 요청이 멈춥니다**(Part 4 「비동기 처리 기초」 6.2절: `async def` 안의 `time.sleep(3)` 두 요청이 6초 걸린 실험). 스레드로 옮겨도 파이썬은 GIL 때문에 한 순간에 한 스레드만 파이썬 코드를 실행하므로(Part 4 「딥러닝 모델 변환과 양자화」 1.2절 이유 3), CPU 를 쓰는 수집이 요청 처리 스레드와 같은 프로세스에 있으면 요청이 느려집니다.

### 선택지

| 선택지 | 장점 | 단점 | 금지 기술·의존성 |
|---|---|---|---|
| A. 요청마다 `BackgroundTasks` 로 수집 | 구현 쉬움 | 사용자 요청이 수집을 일으킴(트래픽 많을수록 더 수집), 같은 프로세스·GIL 공유 | 없음 |
| B. 웹 프로세스 안 스레드에서 주기 수집 | 별도 프로그램 불필요 | GIL·메모리(크롬) 공유 → 요청 지연, 크롬이 죽으면 웹 프로세스도 위험 | 없음 |
| **C. 웹 프로세스 안 '스케줄러' + 수집은 '별도 프로세스'** | 웹 서버만 켜면 동작(요구 FR-C1), 수집은 다른 프로세스라 GIL·메모리 분리, 우선순위 낮춤 가능 | 웹 서버가 꺼져 있으면 수집도 안 함, 여러 서버면 중복 방지 필요 → DB 칸 차지·잠금으로 해결 | 없음 |
| D. Celery beat + 워커 | 분산 작업 큐 표준 | beat·워커 프로세스를 사람이 따로 켜야 함(FR-C1 위배), Windows 는 스레드 풀이라 카드 작업 슬롯(동시 2개)을 수집이 차지, 운영 Cloud Run 에는 워커가 없음 | 없음 |
| E. OS 작업 스케줄러(Windows 작업 스케줄러·cron) | 웹 서버와 무관하게 실행 | 서버마다 사람이 등록해야 함, 운영 컨테이너에는 cron 이 없음 | 없음 |
| **F. Cloud Scheduler → Cloud Run Job(운영)** | 웹 서비스와 컨테이너가 완전히 분리(사용자 요청에 영향 0), 필요할 때만 과금, 크롬을 웹 이미지에 넣지 않음 | GCP 전용, 배포 스크립트 추가 | 없음(GCP) |
| G. APScheduler 등 외부 스케줄러 라이브러리 | 크론 표현식 지원 | 필요한 기능(시간대 안 10분 간격)은 30줄이면 됨, 여러 서버 중복 방지는 어차피 직접 구현 | 새 의존성 |

### 결정

**로컬·단일 서버는 C, 운영(GCP)은 F.** 두 경로 모두 같은 함수(`CrawlScheduler.run_once`)를 부르므로 '무엇을 언제 수집할지' 규칙과 DB 기록이 한 벌입니다. Windows 작업 스케줄러(E)로 돌리고 싶을 때도 같은 진입점(`python -m crawler.auto_run`)을 씁니다.

### 근거

- **측정**(§11): 2코어 샌드박스에서 동시 사용자 20명이 쉬지 않고 요청(초당 약 130건)하는 동안 크롬을 포함한 수집을 1분마다 실행 → 약 4만 건 요청 중 **오류 0건**. 수집이 도는 약 5초 동안만 추천 API 지연 중앙값이 약 20% 늘고, `/healthz` 는 차이가 없었습니다. 실제 운영은 이 부하가 새벽에, 하룻밤 수십 초 정도만 생깁니다.
- Part 4: `lifespan` 으로 시작·종료 시 자원 관리(「FastAPI」 Chapter 10), 블로킹 작업을 이벤트 루프 밖으로(Chapter 6 `def`·`async def`, Chapter 10 `run_in_threadpool`), Cloud Run `--min-instances`·콜드 스타트(Chapter 12.7), Docker 이미지는 작게·역할별로(Part 4-1 Dockerfile 5.5 멀티 스테이지·5.6 `.dockerignore`).
- 운영 웹 이미지(`Dockerfile`)는 원래 수집기를 넣지 않는 설계(「수집은 개발 PC에서」)였으므로, 웹 이미지를 바꾸지 않고 Job 이미지를 따로 만드는 F 가 기존 결정과 충돌하지 않습니다.

### 결과와 후속 작업

- 새 파일: `app/services/crawl_scheduler.py`, `crawler/auto_run.py`, `crawler/signals.py`, `deploy/gcp/Dockerfile.crawler`, `deploy/gcp/crawler_job.sh`, `requirements-crawler.txt`
- 새 표 3개(§6), 설정 14개(§7), 「연동 상태」 웹크롤러 줄에 세부 점검 3줄 추가.
- **되돌리기**: `.env` 에 `CRAWL_SCHEDULE=false`(웹 서버 안 자동 수집만 끔, 기존 수동 명령은 그대로) / 운영은 `crawler_job.sh pause`.
- **다시 검토할 조건**: 수집처가 30곳 이상이 되거나 하룻밤에 다 못 돌면 → `CRAWL_SOURCES_PER_RUN`·시간대 조정, 그래도 부족하면 수집 전용 서버(`python -m crawler.auto_run --loop`)로 분리.

---

## 4. 동작 방식

### 4.1 한 번의 확인(10분마다)

1. **계획**: 소스별 마지막 수집 상태(`crawl_source_state`)를 보고 할 일을 정합니다.
   - 수집할 차례인 소스가 있으면 → 그중 **2곳만**(한 번의 실행을 짧게) 수집
   - 모두 최신이면 → 마지막 원문 대조가 20시간 넘었으면 **원문 대조**
   - 둘 다 아니면 → **쉼**(DB 조회 2번만 하고 끝)
2. **칸 차지**: `crawl_runs` 에 `slot_key='schedule:2026-12-09T00:10+09:00'` 를 `INSERT IGNORE` — 서버(워커)가 여러 대여도 한 칸은 한 번만 실행됩니다(UNIQUE).
3. **잠금**: MySQL `GET_LOCK('aidul_crawler_schedule', 0)` — 다른 수집이 아직 돌고 있으면 기다리지 않고 이번 칸을 `skipped` 로 닫습니다. 잠금은 전용 연결에 걸려 있어 프로세스가 죽으면 MySQL 이 자동으로 풉니다.
4. **실행**: `python -m crawler.run_crawl --mysql --only <소스> --trigger schedule --result-file …` 를 **별도 프로세스**로 띄우고(낮은 우선순위), 전용 스레드에서 끝나기를 기다립니다.
5. **기록**: 수집기가 남긴 결과 파일을 읽어 `crawl_runs`(상태·건수·소요 시간)·`crawl_source_state`(다음 수집 시각)를 갱신하고 잠금을 풉니다.

### 4.2 하룻밤 예시(소스 7곳, 한 번에 2곳)

| 시각 | 할 일 | 비고 |
|---|---|---|
| 00:00 | 수집: 윤동주·김소월(위키문헌) | 처음이거나 20시간이 지난 소스부터, `sources.yaml` 순서 |
| 00:10 | 수집: 한용운·빨강머리 앤 | |
| 00:20 | 수집: 월든·논어 | |
| 00:30 | 수집: 도덕경(ctext, **Selenium**) | 헤드리스 크롬 |
| 00:40 | 원문 대조(등록 문구 65개 → 출처 URL 24개) | 판정을 `quote_source_checks` 에 저장 |
| 00:50~05:50 | 쉼(확인만) | 실패한 소스가 있으면 30분·1시간·2시간… 뒤 다시 시도 |
| 06:00 | 새 실행 없음, 돌던 실행은 정리 신호 | 다음 날 00:00 까지 대기 |

**왜 10분마다 '전부 다시' 수집하지 않나요?** 수집처는 저작권이 만료된 고전(구텐베르크·위키문헌)이라 하룻밤 사이 내용이 거의 바뀌지 않습니다. 같은 페이지를 36번 받아도 새로 저장되는 문장은 0건이고(측정: 두 번째 실행부터 `새로 저장 0건`), 사이트에는 부담·차단 위험만 늘어납니다. 그래서 **10분마다 '확인'하고, 실제 수집은 소스마다 하룻밤에 한 번** 합니다. 정말 매번 다시 받아야 하는 소스가 생기면 `CRAWL_SOURCE_REFRESH_HOURS=0` 으로 바꿀 수 있습니다. 기본값이 24가 아니라 20인 이유: 00:10 에 수집한 소스가 다음 날 20:10 에 '차례'가 되어 그날 밤 00:00 에 다시 수집되도록(24면 하루씩 밀림).

### 4.3 06:00 종료·서버 종료·시간 초과

- 확인 시각은 `00:00, 00:10, …, 05:50` 뿐입니다. 06:00 이후에는 다음 날 00:00 까지 잠듭니다.
- 05:50 에 시작한 실행의 마감은 `min(시작 + 9분, 06:00)` = 06:00 입니다. 마감이 되면 수집기에 **정리 신호**(리눅스 SIGTERM, Windows CTRL_BREAK)를 보내고, 수집기는 그때까지 모은 후보를 저장하고 크롬을 닫은 뒤 종료 코드 143 으로 끝납니다(`crawler/signals.py`). 15초 안에 끝나지 않으면 프로세스 묶음(크롬 포함)을 강제 종료합니다.
- 웹 서버를 끄면(Ctrl+C·배포) 같은 순서로 정리합니다. `uvicorn --reload` 가 프로세스를 바로 죽여 `running` 으로 남은 기록은 다음 확인 때 `failed` 로 정리됩니다.
- PC 가 잠들어 있다가 깨어나면 놓친 칸은 건너뜁니다(밀린 수집을 한꺼번에 하지 않음).

### 4.4 서버를 처음 켰을 때(`CRAWL_ON_STARTUP`)

| 값 | 동작 | 언제 쓰나 |
|---|---|---|
| `if_empty`(기본) | 수집 기록·후보가 **하나도 없을 때만** 서버가 뜨고 30초 뒤 한 번 수집 | 새 PC·새 DB 에서 바로 데이터가 생기게. 이미 데이터가 있으면 낮에 수집하지 않음 |
| `always` | 켤 때마다 한 번 | 시연. **`--reload` 로 개발 중이면 파일 저장마다 수집하므로 비권장** |
| `never` | 시간대에만 | 운영 |

---

## 5. 여러 사용자가 쓰는 동안 느려지지 않게 — 보호 장치 8가지

| # | 장치 | 막는 문제 | 코드 | 근거 |
|---|---|---|---|---|
| 1 | **별도 프로세스**로 수집 | 수집기의 CPU 작업(크롬·lxml·Kiwi)이 웹 프로세스의 GIL·이벤트 루프를 차지 | `CrawlProcessRunner.run` | Part 4 GIL(1.2절), 비동기(6.2절) |
| 2 | **낮은 CPU 우선순위**: 리눅스 nice 10(크롬까지 프로세스 그룹 전체, 0.5초마다 다시 적용), Windows `BELOW_NORMAL` | CPU 가 부족할 때 웹 요청이 먼저 | `_lower_priority`, `_popen_kwargs` | 측정: 크롬이 스스로 우선순위를 바꾸는 것을 확인 → 그룹 재적용 추가 |
| 3 | **이벤트 루프를 막지 않음**: DB 조회는 `asyncio.to_thread`(수 ms), 수 분짜리 대기는 **전용 스레드 1개** | 공용 스레드 풀(동기 엔드포인트·DB 호출용)을 수 분 동안 차지 | `_in_own_thread` | Part 4 `run_in_threadpool` |
| 4 | **이용이 적은 시간대**(00:00~06:00) | 낮 시간 경합 | `CrawlWindow` | 요구사항 예시 |
| 5 | **짧게 나눠서**: 한 번에 소스 2곳, 실행당 9분 제한(확인 간격보다 짧게 자동 조정) | 긴 실행이 다음 칸과 겹침 | `CrawlPlanner`, `build_config` | |
| 6 | **한 번에 하나**: 칸 차지(UNIQUE) + `GET_LOCK` | 서버·워커가 여러 대일 때 같은 수집 중복(Dockerfile 은 `--workers 2`, Cloud Run 최대 10대) | `claim_run`, `try_lock` | |
| 7 | **예의 있는 수집**: 성공 소스는 하룻밤 1번, 실패는 30분→1시간→2시간… | 사이트 부담·차단, 불필요한 DB 쓰기 | `next_due_at`, `CrawlPlanner.is_due` | robots·3초 간격은 기존 수집기 그대로 |
| 8 | **스케줄러 오류가 웹을 멈추지 않음**: 스케줄러 생성·실행 오류는 기록만, 웹 서버는 계속 | 수집 문제로 서비스 중단 | `main.py lifespan`, `create_crawl_scheduler` | fail-safe |

---

## 6. 저장되는 데이터

| 표 | 무엇 | 누가 씀 | 비고 |
|---|---|---|---|
| `quote_candidates`(기존) | 수집한 문장 후보(원문·출처·상태 collected/duplicate/excluded) | 수집기 `run_crawl --mysql` | (정규화 해시, 소스) UNIQUE → 다시 수집해도 중복 저장 없음 |
| `quote_source_checks`(새) | 등록 문구별 원문 대조 최신 판정(verified/mismatch/no_source/unreachable, 점수, URL, 시각) | 수집기 `verify_sources --mysql` | `quotes(quote_id)` FK, 문구당 1행(덮어씀) |
| `crawl_runs`(새) | 자동 실행 기록(칸·누가·무엇·상태·건수·소요 시간·소스별 결과 JSON) | 스케줄러 | `slot_key` UNIQUE = 한 칸 한 번 |
| `crawl_source_state`(새) | 소스별 마지막 시도·성공·연속 실패·다음 수집 시각·마지막 오류 | 스케줄러 | 계획(무엇을 수집할지)의 기준 |

- 시각은 세션 시간대 영향을 받지 않도록 `DATETIME` 에 **UTC** 로 저장합니다(`*_utc`). 화면에서 이 PC 시각으로 바꿔 보여 줍니다(12-08 수정한 '9시간 늦게 보임' 문제와 같은 원인 차단).
- **`quotes`(서비스 문구)는 자동으로 바꾸지 않습니다.** 후보를 서비스 문구로 올리는 것은 사람이 라벨 기준서 §1 ④~⑥(선별·태깅·원문 대조)을 거쳐 `build_quote_dataset.py` 로 합니다. 원문 대조가 `mismatch` 여도 `servable` 은 사람이 바꿉니다(아동 안전·저작권 판단은 자동화하지 않음).
- 실행 로그: `backend/reports/crawler_runs/<시각>_<run_id>_<crawl|verify>/run.log`(최근 30개 유지), 마지막 결과 요약: `reports/crawler_status.json`(「연동 상태」가 읽음).

## 7. 설정(.env)

| 변수 | 기본값 | 설명 |
|---|---|---|
| `CRAWL_SCHEDULE` | (비움) | 비우면 개발·운영 켬, 테스트 끔. `false` 면 웹 서버 안 자동 수집 끔 |
| `CRAWL_TIMEZONE` | `Asia/Seoul` | Windows 에 tzdata 가 없어도 한국 시각(+9)으로 동작 |
| `CRAWL_WINDOW_START` / `END` | `00:00` / `06:00` | `22:00`~`02:00` 처럼 자정을 넘어도 됨, 같으면 하루 종일 |
| `CRAWL_INTERVAL_MINUTES` | `10` | 1~360 |
| `CRAWL_SOURCES_PER_RUN` | `2` | 한 번에 수집할 소스 수 |
| `CRAWL_SOURCE_REFRESH_HOURS` | `20` | 성공 소스 재수집 간격(0 = 매번). 바꾸면 서버 재시작 후 바로 반영 |
| `CRAWL_RETRY_MINUTES` | `30` | 실패 재시도 첫 간격(실패할수록 2배, 최대 재수집 간격) |
| `CRAWL_VERIFY_EVERY_HOURS` | `20` | 원문 대조 주기(0 = 자동 안 함) |
| `CRAWL_RUN_TIMEOUT_MINUTES` | `9` | 한 번 실행 최대 시간(간격-1분을 넘지 않게 자동 조정) |
| `CRAWL_ON_STARTUP` | `if_empty` | §4.4 |
| `CRAWL_STARTUP_DELAY_S` | `30` | 기동 직후 부하를 피해 첫 수집을 늦춤 |
| `CRAWL_KEEP_RUNS` | `30` | 실행 로그 폴더 보관 수 |
| `CRAWL_FIXTURES_DIR` | (비움) | `tests/fixtures/crawler` 로 두면 인터넷 없이 고정 HTML 로 수집(시연·테스트) |
| 환경 변수 `CHROME_BINARY`·`CHROMEDRIVER_PATH` | (자동 탐색) | 컨테이너처럼 크롬 위치가 다를 때. `.env` 가 아니라 OS 환경 변수로 지정 |

---

## 8. 확인 방법(로컬 PC)

1. **평소처럼 서버만 켭니다**: `uvicorn app.main:app --reload --port 8000`. 터미널에 `웹크롤러 자동 수집 켜짐: 00:00~06:00 (Asia/Seoul) · 10분마다 · 소스 7곳 · 한 번에 2곳` 이 보이면 동작 중입니다.
2. **「연동 상태」 탭 → 연동 점검하기** → '웹크롤러' 줄의 세부 점검:
   - `자동 수집 스케줄러` ○ 켜짐 · 시간대 · 다음 확인 시각(실행 중이면 '지금 자동 수집 중')
   - `최근 자동 수집` ○ 시각 · 소스 n/n곳 · 후보 n건 · 새로 저장 n건 · 소스 n/7곳 최근 성공
   - `최근 자동 원문 대조` ○ 시각 · verified n · DB quote_source_checks 건수
3. **새벽까지 기다리지 않고 지금 확인하기**(둘 중 하나):
   - 지금 한 칸 실행: `python -m crawler.auto_run --force` (웹 서버가 켜져 있어도 됨, 잠금으로 동시 실행 방지)
   - 시간대를 잠깐 지금으로: `.env` 에 `CRAWL_WINDOW_START=14:00`, `CRAWL_WINDOW_END=15:00`, `CRAWL_INTERVAL_MINUTES=2` → 서버 재시작 → 확인 후 원래대로
   - 인터넷 없이: 위에 `CRAWL_FIXTURES_DIR=tests/fixtures/crawler` 를 더함(별도 DB 권장)
4. **DB 에서 직접 확인**(MySQL Workbench 등):

```sql
SELECT run_id, trigger_type, task, status, candidates, saved, duration_ms, started_at_utc, message
FROM crawl_runs ORDER BY run_id DESC LIMIT 10;
SELECT source_id, last_status, consecutive_failures, last_success_at_utc, next_due_at_utc, last_error
FROM crawl_source_state;
SELECT status, COUNT(*) FROM quote_candidates GROUP BY status;
SELECT status, COUNT(*) FROM quote_source_checks GROUP BY status;
```

5. **PC 를 밤새 켜 둘 때**: Windows 절전이 되면 수집이 멈춥니다(놓친 칸은 건너뜀). 제어판 → 전원 옵션에서 '절전 모드 해제' 또는 아래 Windows 작업 스케줄러에서 '작업을 실행하기 위해 절전 모드 해제'를 켭니다.

### 8.1 (선택) 웹 서버를 끄고도 수집하고 싶을 때 — Windows 작업 스케줄러

관리자 PowerShell 에서 한 번 등록합니다(경로는 본인 PC 에 맞게). 웹 서버 안 스케줄러와 함께 켜 두어도 같은 칸은 한 번만 실행됩니다.

```powershell
schtasks /Create /TN "aidul-crawler" /SC DAILY /ST 00:00 /RI 10 /DU 0006:00 /F `
  /TR "cmd /c cd /d D:\minjae\aidul-agent\backend && .venv\Scripts\python.exe -m crawler.auto_run >> reports\auto_run.log 2>&1"
schtasks /Run /TN "aidul-crawler"      # 지금 한 번(시간대 밖이면 '시간대가 아니에요' 남기고 끝)
schtasks /Delete /TN "aidul-crawler" /F  # 해제
```

---

## 9. 운영(GCP) — Cloud Scheduler → Cloud Run Job

```bash
PROJECT_ID=<프로젝트> ./deploy/gcp/crawler_job.sh build                       # 수집 전용 이미지(크롬 포함)
PROJECT_ID=<프로젝트> IMAGE=<build 출력 이미지> ./deploy/gcp/crawler_job.sh deploy  # Job 만들기
PROJECT_ID=<프로젝트> ./deploy/gcp/crawler_job.sh run                         # 지금 한 번(--force)으로 확인
PROJECT_ID=<프로젝트> ./deploy/gcp/crawler_job.sh status
PROJECT_ID=<프로젝트> ./deploy/gcp/crawler_job.sh schedule                    # 00:00~05:50 10분마다 켜기
```

| 항목 | 값 | 이유 |
|---|---|---|
| 스케줄 | `*/10 0-5 * * *`, `Asia/Seoul` | 00:00~05:50, 36회 |
| Job | 1 vCPU · 2 GiB · 작업 시간 제한 600초 · 재시도 0 | 수집 9분 제한보다 길게, 실패는 다음 칸이 처리 |
| DB | 같은 Cloud SQL(유닉스 소켓), 비밀번호는 Secret Manager | 웹과 같은 데이터 |
| 로그 | 실행 로그는 결과 버킷(`/app/reports`, 7일 보관) | |
| 권한 | 스케줄러 전용 계정에 이 Job 의 `roles/run.invoker` 만 | 최소 권한 |
| 웹 「연동 상태」 | 웹 이미지에는 수집기가 없으므로 '이 서버 스케줄러: 꺼짐' + DB 의 최근 자동 수집·원문 대조 표시 | 결과는 같은 DB 에서 읽음 |
| 멈춤 | `crawler_job.sh pause` / `resume` | 사이트 장애·차단 공지 때 |

> 이 스크립트와 `Dockerfile.crawler` 는 샌드박스에서 GCP·Docker 레지스트리에 접속할 수 없어 실제 배포는 해 보지 못했습니다. 대신 이미지와 **같은 파일 구성·같은 최소 의존성(`requirements-crawler.txt`)** 으로 `ENV=production` 에서 수집 2회·Selenium 1회·원문 대조 1회를 실행해 확인했습니다. 스테이징에서 `run` → `status` 결과를 먼저 확인하세요.

## 10. 장애 대응 런북

| 증상(「연동 상태」·로그) | 원인 | 조치 |
|---|---|---|
| `자동 수집 스케줄러` – 꺼짐 · "테스트 환경…" | `ENV=test` | 개발은 `ENV=development` |
| – 꺼짐 · "MySQL 저장소가 아니라…" | `USE_MYSQL=false` 또는 MySQL 접속 실패로 메모리 저장소 | MySQL 실행·계정 확인, `/healthz` 의 `store` |
| – 꺼짐 · "수집기 라이브러리…" | bs4·lxml 미설치 | `pip install -r requirements-dev.txt` |
| × "스케줄러가 멈췄어요" | 반복 태스크가 예외로 종료 | FastAPI 터미널에서 `자동 수집` 로그 확인 → 서버 재시작 |
| `최근 자동 수집` △ partial "(실패: gutenberg_walden)" | 일부 소스 접속 실패 | `crawl_source_state.last_error` 확인. 30분·1시간… 뒤 자동 재시도. 계속 실패하면 URL 이 바뀌었는지 브라우저로 확인 → `sources.yaml` 수정(수집처 추가 요청서) |
| △ blocked | robots.txt 금지·허용 밖 호스트 | 그 소스는 쓰지 않음(robots 우회 금지). `sources.yaml` 에서 제거 검토 |
| △ timeout | 9분 안에 못 끝냄(사이트 느림) | `CRAWL_SOURCES_PER_RUN=1`, 또는 해당 소스 확인 |
| × 연속 failed + Selenium 오류 | 크롬·chromedriver 버전 불일치 | `pip install chromedriver-py==<크롬 버전>` 또는 `CHROMEDRIVER_PATH` |
| `skipped` 가 반복 | 다른 수집이 잠금을 쥐고 있음 | `SELECT IS_USED_LOCK('aidul_crawler_schedule')` 로 연결 확인, 오래된 연결이면 그 연결 종료 |
| 낮에 갑자기 수집 | `CRAWL_ON_STARTUP=always` + `--reload` | `if_empty` 로 |
| 원문 대조 `mismatch` 증가 | 출처 페이지 판본 변경 또는 문구 오기 | 해당 문구를 사람이 확인 → 필요하면 `servable=0`(사고 대응 절차 §4.5) |

## 11. 측정 결과(다중 사용자 부하 중 자동 수집)

- **환경**: 샌드박스 2 vCPU · 8 GB(Cloud Run 2 vCPU 와 비슷), FastAPI 워커 1개, MySQL·부하 발생기·수집기 모두 같은 머신(가장 불리한 조건), 오프라인 LLM.
- **부하**: 동시 사용자 20명이 쉬지 않고 `/healthz` 와 `POST /api/v1/quotes/recommend` 를 번갈아 호출(초당 약 130건 — 새벽 실제 사용량보다 훨씬 많음).
- **수집**: 1분마다 소스 3곳(정적 2 + **Selenium 크롬** 1)을 다시 수집(1회 약 5초). 같은 실행 안에서 '수집 중'과 '수집 없음' 구간의 지연을 나눠 비교.

| 구간 | 요청 수 | 오류 | 추천 p50 | 추천 p95 | 추천 p99 | /healthz p50 | /healthz p95 |
|---|---|---|---|---|---|---|---|
| 자동 수집 꺼짐(45초) | 6,464 | 0 | 173 ms | 237 ms | 394 ms | 95 ms | 157 ms |
| 켜짐 · 수집 없는 구간 | 20,370 | 0 | 191 ms | 259 ms | 401 ms | 103 ms | 168 ms |
| 켜짐 · **수집 중** 구간(약 15초) | 1,832 | 0 | 230 ms | 320 ms | 416 ms | 98 ms | 164 ms |
| 재측정(크롬 그룹 우선순위 적용) · 수집 없음 / 수집 중 | 18,086 / 1,758 | 0 / 0 | 209 / 258 ms | 294 / 355 ms | 439 / 464 ms | 118 / 121 ms | 192 / 207 ms |

**읽는 법**: 수집이 도는 몇 초 동안 CPU 2개를 나눠 써서 추천 지연이 20% 안팎 늘지만, **요청이 실패하거나 멈추지는 않습니다**(약 4만 건 중 오류 0건). 실제 운영에서는 ① 이 수집이 새벽에만, ② 하룻밤 실제 수집은 4~5회(나머지는 확인만), ③ GCP 에서는 아예 다른 컨테이너(Cloud Run Job)에서 돌기 때문에 웹 서비스에 주는 영향은 이보다 작습니다. 측정 클라이언트까지 같은 2코어를 쓴 점은 결과를 나쁘게 만드는 쪽의 오차입니다.

## 12. 테스트

| 파일 | 건수 | 무엇을 |
|---|---|---|
| `tests/test_crawl_scheduler.py` | 48 | 시간대·칸 계산(자정 넘김·06:00), 계획(우선순위·재시도·설정 변경 반영), 결과 요약, 한 칸 실행(칸 차지·잠금·실패 정리), 반복·종료, 06:00 마감, 실제 자식 프로세스(결과 파일·시간 초과 정리 신호·서버 종료·신호 무시 시 강제 종료·nice), SIGTERM→정리, 수집 중단 시 앞 소스 보존, 원문 대조 저장(바인딩), 「연동 상태」 줄 4종, `auto_run` |
| `tests/test_crawl_scheduler_mysql.py` | 5 | 실제 MySQL: 표 생성, 칸 UNIQUE, GET_LOCK 배타, 기록·소스 상태·요약·오래된 실행 정리, **스케줄러 → 실제 수집기 프로세스 → MySQL 저장 → 원문 대조 → 쉼 → 하루 뒤 재수집(중복 0)** — MySQL 시간대 +09:00·+00:00 모두 통과 |

## 13. 한계와 다음 단계

- 샌드박스에서는 실제 사이트(위키문헌·구텐베르크·ctext)에 접속하지 못해 고정 HTML 로 확인했습니다. 첫 실제 수집 뒤 `crawl_source_state.last_error` 를 보고 `sources.yaml` URL 을 확인하세요.
- 수집처가 7곳이라 기본값(한 번 2곳)으로 00:40 이면 하룻밤 일이 끝납니다. 300~500개 후보 목표(라벨 기준서 §1 ①)를 채우려면 수집처를 늘려야 하며, 늘릴 때는 [수집처 추가 요청서](templates/CRAWL_SOURCE_REQUEST_TEMPLATE.md)로 robots·저작권을 먼저 확인합니다.
- 자동 수집은 '후보'까지입니다. 서비스 문구 반영(사람 검토 → `build_quote_dataset.py`)은 의도적으로 자동화하지 않았습니다.
