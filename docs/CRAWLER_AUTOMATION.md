# 웹크롤러(Selenium·BS4) 자동 수집 — 설계·운영 문서

> 12-09 개선: 수집할 페이지가 없으면 새 작품을 스스로 찾고(자동 발견), 모은 페이지는 다시 받지 않으며, 결과는 「웹크롤러」 탭에서 봅니다 → [§14](#14-자동-발견--새-작품-찾기와-웹크롤러-탭2026-12-09-개선)
>
> 12-10 개선: 공식 연설 Open API(외교부·국회)와 OpenAI 웹 검색으로 출처를 찾고, 승인 도메인만 수집하며, 이용 확인 상태(퍼블릭 도메인·이용허락 표시·공개 정치 연설·확인 필요)를 붙입니다. 12-09 실행 로그 오류(maxlag·Gutendex 시간 초과·30일 잠금·'제안 0편')도 고쳤습니다 → [§15](#15-출처형-자동-발견--공식-연설-open-apiopenai-웹-검색승인-도메인2026-12-10-개선)
>
> 12-18 오후: 운영 첫 작품 찾기가 `ModuleNotFoundError: fastapi`(수집 이미지에 라이브러리 없음)로 끝났던 원인과, 이미지 빌드 때 빠진 것을 잡는 자기 점검·실패 이유를 화면에 보이게 한 개선 → [§17](#17-운영-첫-작품-찾기가-종료-코드-1--수집-이미지에-빠진-라이브러리2026-12-18-오후)
>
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
| 00:30 | 수집: 도덕경(중국어 위키문헌 — 12-24 전에는 ctext, **Selenium**) | 헤드리스 크롬 |
| 00:40 | 원문 대조(등록 문구 65개 → 출처 URL 24개) | 판정을 `quote_source_checks` 에 저장 |
| 00:50~05:50 | 쉼(확인만) | 실패한 소스가 있으면 30분·1시간·2시간… 뒤 다시 시도 |
| 06:00 | 새 실행 없음, 돌던 실행은 정리 신호 | 다음 날 00:00 까지 대기 |

> 12-09 개선: 이제 이미 모은 페이지는 아예 다시 받지 않고(`CRAWL_RECRAWL_COMPLETED=false`), 수집할 것이 없으면 새 작품을 찾습니다(§14). 아래 설명은 `true` 로 되돌렸을 때의 동작입니다.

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
| `CRAWL_RECRAWL_COMPLETED` | `false` | 이미 모은 페이지(완료 목록) 재수집 여부(§14) |
| `CRAWL_SOURCE_REFRESH_HOURS` | `20` | `RECRAWL_COMPLETED=true` 일 때 성공 소스 재수집 간격(0 = 매번), robots 금지 소스 재확인 간격 |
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

**(2026-12-17) 한 줄로.** 웹 서비스를 `deploy` 한 뒤 Ubuntu 에서 아래 한 줄이 빌드 → Job → 스케줄 → 지금 한 번 → 웹 서비스에 Job 이름 연결(`CRAWLER_JOB`)까지 합니다. 그 뒤 브라우저 「연동 상태」 웹크롤러 줄이 Job 의 마지막 실행 기록(같은 버킷의 `reports/crawler_status.json`: 수집·Selenium·BeautifulSoup4·원문 대조)과 DB(`crawl_runs`·`quote_candidates`)를 보여 주고, 「웹크롤러」 탭이 수집 통계·게시판을 보여 줍니다.

```bash
export PROJECT_ID=aidul-agent
./deploy/gcp/deploy.sh crawler
```

아래는 단계를 하나씩 할 때(같은 결과):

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
| Job | 1 vCPU · 2 GiB · 작업 시간 제한 900초(12-18, 예전 600초) · 재시도 0 | 수집·작품 찾기 9분 + 컨테이너 시작·멈춤 유예·DB 기록. 겹치면 `GET_LOCK` 이 건너뜀, 실패는 다음 칸이 처리 |
| DB | 같은 Cloud SQL(유닉스 소켓), 비밀번호는 Secret Manager | 웹과 같은 데이터 |
| 로그 | 실행 로그는 결과 버킷(`/app/reports`, 7일 보관) | |
| 권한 | 스케줄러 전용 계정에 이 Job 의 `roles/run.invoker` 만 | 최소 권한 |
| 웹 「연동 상태」 | (12-17) 웹 이미지에는 수집기가 없으므로 `CRAWLER_JOB` 이 있으면 'Job 모드': Job 줄 + 마지막 수집·Selenium·BeautifulSoup4·원문 대조(버킷 기록) + DB 최근 자동 수집 + MySQL 건수. Job 이 없으면 △ + `deploy.sh crawler` 안내. 시각은 한국 시각 | 결과는 같은 DB·버킷에서 읽음 |
| 버킷 마운트 | (12-17) `uid=10001;gid=10001`(수집 이미지 실행 사용자) | 기본 root 소유라 실행 기록을 못 쓰던 함정 |
| 외부 키 | (12-17) 웹과 같은 판정(`deploy.sh key-flags`) — 값이 있는 시크릿만 연결 | 자동 발견이 쓰는 OpenAI·국립중앙도서관·열린국회정보 키 |
| 나가는 IP | (12-17 오후) 웹 서비스가 서울 고정 IP 면 Job 도 같은 커넥터 `aidul-egress` · all-traffic(`deploy.sh egress-flags`, `egress` 가 기존 Job 도 옮김) | 자동 발견의 외교부(`apis.data.go.kr`)·열린국회정보가 공유 IP 풀을 막음 |
| 작품 찾기 파일 | (12-18) `CRAWL_DISCOVERY_DIR=/app/reports/crawler`(버킷 마운트) | Job 은 실행마다 새 컨테이너 — 대기열 사본·Open API 본문(외교부 연설문)이 다음 칸 전에 사라지던 문제. 대기열 사본은 수집 직전에 DB 에서 다시 만듦 |
| 마지막 자동 확인 | (12-18) 칸마다 `crawler_status.json` 의 `auto_run` 구역(언제·무엇을·왜, '쉼' 포함) → 「연동 상태」 줄·`crawler_job.sh status` | '쉼'이 어디에도 남지 않아 밤새 멈춘 것처럼 보이던 문제. 시간대 안에서 기록이 끊기면 경고 |
| 이미지 자기 점검 | (12-18 오후) 빌드 마지막 `RUN python -m crawler.image_check` — 진입점 5개에서 import 를 따라가 모든 모듈·라이브러리를 가져와 봄 | 빠진 것이 있으면 **빌드 실패**(예전: 운영 00:00 에 `ModuleNotFoundError` 로 처음 드러남) |
| 실패 원인 보기 | (12-18 오후) `crawler_job.sh logs` — 버킷의 최근 `crawler_runs/…/run.log` 끝부분(키·토큰 가림) + 원인 안내 | 자식 프로세스 출력은 Cloud Logging 이 아니라 이 파일에만 있음 |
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
| (12-18) 원문 대조 뒤 밤새 아무 기록 없음 · 「웹크롤러」 검색 API 0 · '최근 자동 작품 찾기 아직 없음' | 예전 기준: 검토 대기 **문장** 500건 이상이면 작품 찾기 쉼 — 책 한 권이 수천 문장이라 첫 수집 뒤 영원히 쉼(§16) | 새 이미지로 `./deploy/gcp/deploy.sh crawler`. 「연동 상태」 '마지막 자동 확인' 줄에 쉬는 이유가 보임 |
| (12-18) '마지막 자동 확인' △ "N분 동안 확인 기록이 없어요" | Cloud Scheduler 가 멈춤(PAUSED)·Job 이 시작 전에 실패(이미지·권한·DB) | `crawler_job.sh status` → 스케줄 state·실행 기록. PAUSED 면 `resume`, 실패면 콘솔 → Cloud Run → 작업 → 로그 |
| (12-18) '마지막 자동 확인' ○ "쉼 — 최근 7일 동안 새로 모은 글 N편" | 정상: 사람 검토 속도에 맞춰 쉼(안내된 시각 이후 다시 찾음) | 검토를 먼저. 더 자주 찾으려면 `CRAWL_DISCOVERY_REVIEW_PAGES` 를 올림 |
| (12-18 오후) '최근 자동 작품 찾기' × `수집기 종료 코드 1: ModuleNotFoundError: No module named 'fastapi' — …` | 수집 이미지에 라이브러리가 빠짐(이 패치 전 이미지) | 새 이미지로 `./deploy/gcp/deploy.sh crawler` — 빌드 끝에 `○ 수집 이미지 점검 통과` 확인 |
| (12-18 오후) `수집기 종료 코드 1: run.log 를 확인하세요`(이유 없음) | 자식이 예외 줄 없이 끝남(메모리 한도 등) | `./deploy/gcp/crawler_job.sh logs`(run.log 끝부분), 그래도 없으면 콘솔 → Cloud Run → 작업 → 실행 → 로그 |
| (12-18 오후) 작품 찾기 '일부 실패'·`검색 API 일시 장애`와 외교부·국회 시간 초과 | 수집 Job 이 공유 IP 풀로 나감 | `./deploy/gcp/deploy.sh egress`(웹 서비스와 Job 을 함께 고정 IP 로) — Job 배포 줄이 `나가는 IP: 고정 IP(…)` 인지 |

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
| `tests/test_crawl_scheduler_mysql.py` | 5 | 실제 MySQL: 표 생성, 칸 UNIQUE, GET_LOCK 배타, 기록·소스 상태·요약·오래된 실행 정리, **스케줄러 → 실제 수집기 프로세스 → MySQL 저장 → 새 작품 찾기 → 대기열 수집·완료 목록 → 원문 대조 → 쉼 → 하루 뒤에는 완료 목록을 다시 받지 않고(저장 0) 새 작품 찾기**(12-09 개선 반영) — MySQL 시간대 +09:00·+00:00 모두 통과 |

## 13. 한계와 다음 단계

- 샌드박스에서는 실제 사이트(위키문헌·구텐베르크·ctext)에 접속하지 못해 고정 HTML 로 확인했습니다. 첫 실제 수집 뒤 `crawl_source_state.last_error` 를 보고 `sources.yaml` URL 을 확인하세요.
- (2026-12-22, E2E 2차 F-05) 위키문헌 세 시집이 '수집 완료'인데 문장 0개였습니다 — 설정 주소가 시집 목차(판본 목록) 쪽이었습니다.
  `sources.yaml` 에 `follow_subpages: 30` 을 두면 목차의 '<시집 제목>/<시 제목>' 하위 문서만(같은 호스트, 질의·조각 주소 제외) 최대 30쪽을
  요청 간격 3초 그대로 따라가 본문을 모읍니다(한 시집 약 1.5분). 윤동주 주소는 판본 목록 → `하늘과_바람과_별과_시_(1948년)` 으로 바꿨고,
  게시판 주소도 다음 수집 때 맞춰집니다. 문장 0개인 글은 상태를 바꾸지 않고(실패 재시도 대상 아님) 게시판에 '본문 없음'·'전부 제외'로 표시합니다.
- (2026-12-22, E2E 2차 F-02) 원문 대조는 구텐베르크 소개 쪽(`/ebooks/N`) 대신 같은 책 본문 파일(`/cache/epub/N/pgN.txt`)과,
  띄어쓰기·문장부호·이체자(隣/鄰·晩/晚 등)를 무시한 비교를 한 번 더 합니다. 화면의 출처 주소는 바꾸지 않습니다.
- 수집처가 7곳이라 기본값(한 번 2곳)으로 00:40 이면 하룻밤 일이 끝납니다. 300~500개 후보 목표(라벨 기준서 §1 ①)를 채우려면 수집처를 늘려야 하며, 늘릴 때는 [수집처 추가 요청서](templates/CRAWL_SOURCE_REQUEST_TEMPLATE.md)로 robots·저작권을 먼저 확인합니다.
- 자동 수집은 '후보'까지입니다. 서비스 문구 반영(사람 검토 → `build_quote_dataset.py`)은 의도적으로 자동화하지 않았습니다.

---

## 14. 자동 발견 — 새 작품 찾기와 「웹크롤러」 탭(2026-12-09 개선)

> 한 줄 요약: **같은 7개 페이지를 밤마다 다시 받던 자동 수집을, 수집할 대기열이 비면 스스로 '새 작품'을 찾아(OpenAI Structured Outputs → MediaWiki·Wikidata·Gutendex 확인) 대기열에 올리고, 모은 페이지는 완료 목록으로 옮겨 다시 받지 않는 흐름으로 바꿨습니다.** 결과는 React 「웹크롤러」 탭(파이·선 그래프·게시판)에서 봅니다.

### 14.1 요청한 순서와 실제로 바꾼 순서

| 단계 | 요청 예시 | 그대로 하면 생기는 문제 | 개선(구현한 방법) |
|---|---|---|---|
| 1 | LLM 에게 "저작권 만료 작품 20권(영어권 10, 대한민국 10) 이름·작가를 JSON 으로" 자동 질문 | ① LLM 은 사망 연도를 틀리게 말할 수 있음(예: 미국은 퍼블릭 도메인이지만 국내는 보호 중인 작가) ② 매일 같은 유명작 20권을 다시 추천 ③ 키가 없거나 장애면 멈춤 | 질문은 요청 문구 그대로 **코드가 자동으로** 보내고(Structured Outputs, `strict` JSON 스키마), **이미 수집·대기·제외한 작품 목록을 함께 보내** 겹치지 않게 함. LLM 답은 '후보'일 뿐이고 저작권 판정은 2단계 코드가 함. 키가 없거나 실패하면 **기본 목록(`seed_works.yaml`)** 으로 대신하고, LLM 이 모자라게 주면 기본 목록으로 채움(전략 패턴) |
| 2 | MediaWiki Action API·Gutendex 로 실제 URL·텍스트를 받음(XML 이면 JSON 으로) | ① 20권 전문을 2단계에서 받으면 4단계 수집과 **두 번** 내려받음 ② 구텐베르크 사이트는 자동 접근을 막음 ③ 책 전문 보관은 제안서의 '전문 미수집' 원칙과 어긋남 | 2단계는 **메타데이터만**: Wikidata(작가 P31=사람, P570 사망 연도) → 국내 저작권 판정(코드) → 위키문헌 문서·하위 문서(장·시) 존재와 크기 확인. 본문은 4단계에서 **한 번만** 받음. Gutendex 는 '미국 퍼블릭 도메인 여부·사망 연도' 확인에만 쓰고, 본문은 위키문헌에서 받음. **XML 응답은 `defusedxml` 로 안전하게 JSON 으로 바꾼 뒤 JSON 과 같은 모양으로 맞춰** 같은 코드로 읽음 |
| 3 | `completed_sources.yaml` 에 있으면 제외, 없으면 `sources.yaml` 에 id·name·url·language·author·work·rights·mode·selector 로 기록 | 웹 서버(워커) 여러 개·Cloud Run Job(컨테이너 파일이 실행마다 사라짐)에서 YAML 파일을 동시에 고치면 깨지거나 사라짐 | **원본은 MySQL**(`crawl_works`·`crawl_work_pages`), YAML 두 개는 DB 에서 다시 만드는 **사본**(임시 파일 → 바꿔치기). 중복 기준은 작품 키(정규화 작가+작품 SHA1)와 URL 해시. `sources.yaml` 항목은 요청한 9개 필드 그대로이고, 머리에 수집 설정(user_agent·간격·허용 호스트)이 있어 **4단계 수집기의 `--config` 로 바로 씀** |
| 4 | §5.2 수집 흐름 | — | 그대로(robots·허용 호스트·3초 간격·httpx+BS4 / Selenium → 후보 파이프라인 → `quote_candidates`). 본문(BS4 문단)을 게시판 '원문'용으로 함께 남김(최대 5만 자) |
| 5 | DB 저장 → `completed_sources.yaml` 추가 → `sources.yaml` 초기화·삭제 | — | 수집이 끝나면 스케줄러가 페이지를 `collected`(또는 3회 실패 시 `failed`)로 바꾸고 두 YAML 을 다시 만듦 → 완료 목록에 추가, 대기열에서 빠짐(다 끝나면 `sources: []`) |

추가로 바꾼 점: **이미 모은 페이지는 다시 수집하지 않습니다**(`CRAWL_RECRAWL_COMPLETED=false` 기본). 예전 기본(성공 소스 20시간마다 재수집)은 같은 문장만 다시 받아 '새로 저장 0건'이었기 때문입니다(§4.2 측정). 예전처럼 쓰려면 `true`.

### 14.2 ADR-2: 새 작품을 어떻게 찾고, 무엇을 원본으로 둘까

- 날짜: 2026-12-09 · 상태: 승인(실제 API 연결 확인 전) · 관련: FR-C2, NFR-C3·C4, 제안서 '전문 미수집'

| 선택지 | 장점 | 단점 |
|---|---|---|
| A. 요청 예시 그대로(LLM 20권 → 2단계에서 전문 → YAML 이 원본) | 이해 쉬움 | LLM 사망 연도 오류가 그대로 저작권 판정이 됨, 전문 두 번 다운로드·보관, 여러 워커·Job 에서 YAML 경합 |
| B. LLM 없이 기본 목록만 | 외부 의존 없음 | 24편이 끝나면 더 찾지 못함 |
| **C. LLM(+기본 목록) = 후보, 코드 = 판정, DB = 원본, YAML = 사본** | 저작권 판정이 재현 가능(코드·근거 기록), 전문 1회만, 동시 실행 안전, LLM 장애에도 동작 | 표 3개·모듈 1개 추가 |

**결정: C.** 근거:
- 국내 기준: 저작재산권은 사후 70년(2013-07-01 시행, 그전 50년) — 그래서 1962년 이전 사망 저작자는 2012년에 만료됐고 1963년 사망자부터는 2033년 이후 만료됩니다(문화체육관광부 저작권 Q&A, 위키문헌 `PD-대한민국` 틀). `rights.py` 가 이 규칙을 코드로 판정하고, **사망 연도를 확인하지 못하면 제외**합니다(`rights_unverified`).
- 위키미디어 API 예절: 한 번에 하나씩 차례로, 이름·연락처가 담긴 User-Agent, 비대화형 작업은 `maxlag` 사용 → `PoliteApiClient` 가 한곳에서 지킵니다(호출 간격 1초, `maxlag=5`, 429·503 은 `Retry-After` 를 보고 한 번만 재시도).
- 구텐베르크: 사이트는 사람용이며 자동 접근은 IP 차단될 수 있고, 대량 이용은 미러·카탈로그 데이터를 쓰라고 안내합니다 → Gutendex(카탈로그 JSON)로 메타데이터만 보고 본문은 받지 않습니다. 사용자가 준 Gutendex 메모대로 `copyright=false`·`languages=en`·`search` 를 쓰고, 공개 서버는 시험용이라 **결과가 없어도 Wikidata 로 대신 확인**합니다(시간 초과 시 자동 대체, 테스트로 확인).
- 사람 검토 속도에 맞춤: ~~검토 대기 후보(`quote_candidates.status=collected`)가 500건 이상이면 쉼~~ → (2026-12-18) **최근 7일 동안 새로 모은 글(페이지)이 (기존)40편 -> (변경)500편 이상이면** 새 작품 찾기를 쉽니다(`CRAWL_DISCOVERY_REVIEW_PAGES`·`_DAYS`). 문장 기준은 책 한 권(수천 문장)으로 영원히 넘어 작품 찾기가 멈췄습니다([§16](#16-작품-찾기가-밤새-쉰-문제--기아-상태job-디스크마지막-자동-확인2026-12-18-개선)).

되돌리기: `CRAWL_DISCOVERY=false`(남은 대기열 수집·게시판 기록은 계속) / `CRAWL_DISCOVERY_LLM=seed`(LLM 안 씀) / `CRAWL_RECRAWL_COMPLETED=true`(예전 재수집).

### 14.3 개선된 실행 순서(한 칸에서 하는 일)

스케줄러는 10분마다 아래에서 **위에 있는 것 하나만** 합니다(한 번의 실행을 짧게, 별도 프로세스·낮은 우선순위·잠금은 §5 그대로).

1. 기본 수집처(`crawler/sources.yaml`) 중 아직 못 모은 곳 → 수집
2. 자동 발견 대기열(`data/crawler/sources.yaml`) → 2쪽씩 수집 → **5단계**(DB·완료 목록·대기열 갱신)
3. 대기열이 비었고, 마지막 작품 찾기에서 20시간이 지났고(실패했으면 30분 뒤), 검토 대기 후보가 500건 미만이면 → **새 작품 찾기**(`python -m crawler.discover`, 1~3단계)
4. 원문 대조(20시간마다) 
5. 쉼

| 시각(예) | 할 일 | 결과 |
|---|---|---|
| 00:00 | 기본 수집처 2곳 | 게시판에 올라감, 완료 목록 2쪽 |
| 00:10 | 기본 수집처 1곳(Selenium) | 완료 목록 3쪽 |
| 00:20 | 새 작품 찾기 | 제안 20편 → 확인 → 새 작품 n편(m쪽) 대기열, 제외 사유 기록 |
| 00:30~ | 대기열 2쪽씩 수집 | 성공 → 완료 목록, 실패 → 30분·1시간 뒤 재시도, 3번 실패 → `failed` |
| 대기열이 비면 | 원문 대조 → 쉼 | 다음 작품 찾기는 20시간 뒤(다음 날 밤) |

시퀀스·상태 그림은 [아키텍처 §5.8](ARCHITECTURE.md#58-자동-발견--새-작품-찾기15단계와-웹크롤러-탭)에 있습니다.

### 14.4 저장되는 데이터(새 표 3개)

| 표 | 무엇 | 비고 |
|---|---|---|
| `crawl_works` | 확인한 작품(작가·사망 연도·확인 방법·권리 근거·상태 queued/collected/partial/failed/rejected·제외 사유·근거 JSON) | `work_key` = SHA1(정규화 작가\|작품). 제외(`rejected`)는 30일 뒤 다시 확인 |
| `crawl_work_pages` | 페이지 = 대기열·완료 목록·게시판 글(소스 id·URL·selector·상태·시도 횟수·후보 수·새로 저장 수·**본문 최대 5만 자**) | `source_id`·`url_hash` UNIQUE. 기본 수집처도 처음 수집할 때 함께 기록(게시판에 보이도록) |
| `crawl_api_calls` | 검색 API 호출 1번 = 1행(api·목적·성공/실패/건너뜀·사유 코드·HTTP 상태·걸린 시간·XML 여부) + 페이지 수집 결과 | 대시보드 통계의 원본. 400일 보관 후 자동 삭제. **키·응답 본문은 저장하지 않음** |

실패 사유 코드(대시보드 '실패 사유'): 시간 초과·네트워크·요청 제한(429)·서버 혼잡(maxlag)·4xx·5xx·응답 형식 오류·검색 결과 없음·본문 없음·사망 연도 확인 불가·저작권 보호 중·LLM 거절/형식 오류/키 없음·robots 금지·서버 종료로 중단·기타(`app/services/crawler_labels.py`).

### 14.5 「웹크롤러」 탭(데이터 수집 조회)

| 영역 | 내용 | API |
|---|---|---|
| 기준 날짜(필터 한 줄) | 날짜를 바꾸면 아래 모든 차트가 같은 기준으로 다시 그려짐 | `GET /api/v1/crawler/dashboard?date=YYYY-MM-DD` |
| 하루·이번 달·올해 | 파이(도넛) 2개: **검색 API 유형별 호출**(OpenAI·MediaWiki·Wikidata·Gutendex), **실패 사유**(연결·서버 / 찾지 못함·본문 없음 / 권리·LLM 판단 묶음, 범례에 사유별 건수) + 성공·실패·건너뜀 막대(○ × – 표식) + 페이지 수집 성공·실패 + XML→JSON 변환 건수 + '표로 보기' | 같은 응답 |
| 최근 12개월 | 선 그래프 2개(같은 달을 함께 짚음): API 유형별 월 호출 수, 페이지 수집 성공·실패 수. 범례 눌러 선 숨기기, ←→ 키로 달 이동, 표로 보기 | 같은 응답 |
| 수집한 글 | 게시판(최근 수집 순, 제목·작가·작품 검색, 언어·출처 거르기, 15개씩) | `GET /api/v1/crawler/posts` |
| 원문 쪽지 | 글을 누르면 오른쪽에 **논모달 사이드 드로어**: 원문(보관한 본문), 작품·사망 연도·권리·확인 경로, 원문 페이지·Wikidata·Gutenberg 링크, 뽑은 문장 후보. 배경을 막지 않아 열린 채로 날짜·검색을 바꿀 수 있고, Esc·닫기로 닫으면 그 글 제목으로 돌아감 | `GET /api/v1/crawler/posts/{id}` |

- 권한: 「연동 상태」와 같음(개발은 로그인 계정 모두, 운영은 `OPS_USERNAMES`·서비스 키). 탭도 같은 계정에만 보입니다.
- 시간대: `CRAWL_TIMEZONE`(기본 Asia/Seoul) 기준으로 하루·달·해를 나누고, DB 에는 UTC 경계로 물어봅니다(인덱스 범위 검색).
- 차트는 라이브러리 없이 SVG 로 그렸고(새 의존성·CSP 예외 없음), 색은 색각 이상 검증(ΔE)을 통과한 순서로 API·사유마다 고정했습니다(필터가 바뀌어도 같은 API 는 같은 색). 값은 범례·표로도 모두 읽을 수 있습니다.

### 14.6 설정(.env) — 추가분

| 변수 | 기본값 | 설명 |
|---|---|---|
| `CRAWL_RECRAWL_COMPLETED` | `false` | 이미 모은 페이지 재수집 여부 |
| `CRAWL_DISCOVERY` | `true` | 새 작품 찾기(1~3단계) |
| `CRAWL_DISCOVERY_LLM` | `auto` | `auto`: OpenAI 키가 있고 `LLM_PROVIDER` 가 openai 이면 LLM, 아니면 기본 목록 · `openai` · `seed` |
| `CRAWL_DISCOVERY_EVERY_HOURS` | `20` | 작품 찾기 주기(실패하면 `CRAWL_RETRY_MINUTES` 뒤) |
| `CRAWL_DISCOVERY_WORKS_PER_REGION` | `10` | 대한민국 10 + 영어권 10(최대 25) |
| `CRAWL_DISCOVERY_PAGES_PER_WORK` | `2` | 작품당 페이지(장·시) 수 |
| `CRAWL_DISCOVERY_REVIEW_PAGES` | `(기존)40` -> `(변경)500` | (12-18) 자동 수집: 최근 `REVIEW_DAYS` 일 새 글이 이만큼이면 작품 찾기 쉼 |
| `CRAWL_DISCOVERY_REVIEW_DAYS` | `7` | (12-18) 위 기준을 세는 기간 — 지나면 저절로 다시 찾음 |
| `CRAWL_DISCOVERY_REVIEW_BACKLOG` | `500` | 수동 `python -m crawler.discover` 만: 검토 대기 **문장**이 이만큼이면 쉼(자동 수집은 위 두 값) |
| `CRAWL_DISCOVERY_MAX_ATTEMPTS` | `3` | 페이지 수집 실패 허용 횟수 |
| `CRAWL_DISCOVERY_TEXT_MAX_CHARS` | `50000` | 게시판 원문 보관 글자 수 |
| `CRAWL_DISCOVERY_REJECT_RECHECK_DAYS` | `30` | 제외한 작품 다시 확인까지 |
| `CRAWL_DISCOVERY_API_INTERVAL_S` | `1.0` | 검색 API 연속 호출 간격 |
| `CRAWL_DISCOVERY_DIR` | `data/crawler` | 두 YAML 사본 위치(`.gitignore`) |
| `CRAWL_API_CALL_RETENTION_DAYS` | `400` | 호출 기록 보관(12개월 그래프 + 여유) |
| `RATE_LIMIT_CRAWLER` | `60/minute` | 「웹크롤러」 탭 조회 |

OpenAI 모델·키는 기존 `OPENAI_MODEL`·`OPENAI_API_KEY` 를 그대로 씁니다(키는 기록·로그·화면 어디에도 남기지 않음).

### 14.7 확인 방법

```powershell
# 인터넷·OpenAI 없이 1~5단계 전체를 지금 확인(별도 DB 권장)
cd D:\minjae\aidul-agent\backend
python -m crawler.discover --mysql --fixtures tests/fixtures/crawler --per-region 4   # 1~3단계
type data\crawler\sources.yaml                                                       # 대기열(6쪽)
python -m crawler.auto_run --force   # 대기열 2쪽 수집 → 5단계(반복하면 다음 2쪽)
type data\crawler\completed_sources.yaml
```

```sql
SELECT title, author, author_death_year, verified_by, status, reason FROM crawl_works ORDER BY updated_at_utc DESC;
SELECT source_id, status, attempts, candidates, saved, body_chars, last_error FROM crawl_work_pages ORDER BY page_id DESC;
SELECT api, status, reason, response_format, COUNT(*) FROM crawl_api_calls GROUP BY 1,2,3,4;
```

실제 인터넷에서는 `--fixtures` 없이 실행합니다. OpenAI 키가 있으면 1단계가 LLM 으로, 없으면 기본 목록으로 돌고, 그 이유가 대시보드에 '건너뜀: LLM 키 없음'으로 남습니다.

### 14.8 테스트와 E2E

| 파일 | 건수 | 무엇을 |
|---|---|---|
| `tests/test_crawler_discovery.py` | 35 | 국내 저작권 판정(1962 경계·70년·모름=제외), **XML→JSON**(모양 맞춤·XML 폭탄 차단), 예의 있는 호출(간격·Retry-After·maxlag), OpenAI Structured Outputs(요청 스키마 `strict`·거절·형식 오류·5xx 기록, 키가 기록에 없음), 기본 목록 대체·채움, 2단계 확인(시간 초과 대체·no_text·중복 URL), 수집기 본문 파일·소스별 저장 수, 실행 순서(기본→대기열→작품 찾기→원문 대조), 작품 찾기 주기·검토 대기 |
| `tests/test_crawler_dashboard.py` | 9 | 로그인·권한(401·403)·MySQL 아님(503), 한국 날짜→UTC 범위, 검색 API·수집 분리 집계, https 링크만, LIKE 이스케이프·바인딩, 12개월 |
| `tests/test_crawler_discovery_mysql.py` | 4 | 실제 MySQL: 1~3단계 → 대기열 YAML(9개 필드) → 두 번째 실행은 아는 작품 제외 → 4·5단계(수집·완료 목록·대기열 비움·작품 상태) → 대시보드 집계·게시판·원문 |
| `frontend/src/pages/CrawlerPage.test.tsx` | 7 | 탭 권한, 하루·이번 달·올해 파이(API·결과·실패 사유), 날짜 변경 재조회, 선 그래프 키보드, **논모달 드로어**(열린 채 검색·Esc·포커스 복귀), 게시판 거르기, 쿼리 문자열 |

샌드박스 E2E(가짜 API·고정 HTML, 실제 웹 서버 + 스케줄러 + 자식 프로세스 + MySQL): §14.3 순서대로 기본 수집처 → 작품 찾기 → 대기열 수집 → 완료 목록 → 원문 대조 → 쉼을 확인했고, 「웹크롤러」 탭 화면을 캡처했습니다(최종 보고 참고).

### 14.9 한계와 다음 단계

- 샌드박스는 OpenAI·위키미디어·Gutendex 에 접속할 수 없어 **가짜 API(응답 모양은 실제 문서 기준)** 로 확인했습니다. 첫 실제 실행 뒤 대시보드의 실패 사유(특히 `not_found`·`rights_unverified`)를 보고 `seed_works.yaml`·프롬프트를 다듬으세요.
- 위키문헌 검색은 '제목 + 작가'로 찾고 하위 문서(장·시)는 앞에서부터 고릅니다. 판본이 여러 개인 작품은 첫 판본이 골라질 수 있습니다 — 자동 발견 글도 서비스 반영 전 사람 검토(라벨 기준서 §1 ④~⑥)를 거칩니다.
- 영어권 작품은 '국내 기준 만료 + 영어 원문'으로 수집합니다. 추천 화면에 내보낼 때의 한국어 번역 표기 규칙은 기존 라벨 기준서를 따릅니다.

## 15. 출처형 자동 발견 — 공식 연설 Open API·OpenAI 웹 검색·승인 도메인(2026-12-10 개선)

> 한 줄 요약: **문학 작품만 찾던 자동 발견을 세 갈래(문학 작품 · 공식 연설 Open API · OpenAI 웹 검색)로 넓히되, LLM 은 '후보와 근거'만 내고 수집 허용(승인 도메인)·권리(이용 확인 상태)·원출처 판단은 코드와 사람이 합니다.** 12-09 실행 로그의 실패(Wikidata maxlag 8건·Gutendex 시간 초과 4건·작품 8편 30일 잠금·'제안 0편')도 함께 고쳤습니다.

### 15.1 12-09 실행 로그 분석 — 원인과 고친 점

| 로그에서 본 것 | 원인(근거) | 고친 점 | 확인 |
|---|---|---|---|
| Wikidata 8건 `server_busy` — HTTP 200 인데 본문이 `{"error":{"code":"maxlag","info":"Waiting for wdqs1017: 6.68 seconds lagged."}}`, 작품마다 같은 요청 2번(6.5초 간격) | 요청에 `maxlag=5` 를 붙였고, Wikidata 의 maxlag 는 **쿼리 서비스(WDQS) 지연까지 포함**해 그날 6초 넘게 유지됨(Phabricator T244030 — 읽기 요청에는 maxlag 를 쓰지 않아도 된다는 논의, T421642 — WDQS 지연이 6초 아래로 내려가지 않는 문제). 예전 코드는 5초 쉬고 **1번만** 다시 시도 | 읽기에는 maxlag 를 붙이지 않음(`CRAWL_DISCOVERY_WIKIDATA_MAXLAG=0`, 5 로 두면 예전 동작). maxlag·429·503 은 `Retry-After` 를 지키며 **최대 3번**(5·10·20초, 한 번에 최대 30초) | `test_retry_after_is_honoured_up_to_the_retry_limit` |
| Gutendex 4건 `timeout`(작품마다 15초씩, 합계 1분) | 공개 Gutendex 서버는 시험용이라 느리거나 멈춤 | 시간 제한 20초 + **연속 2번 실패하면 그 실행 동안 건너뜀**(Circuit Breaker, 사유 `circuit_open`) → 나머지 작품은 바로 Wikidata 로 | `test_two_timeouts_open_the_circuit_for_the_rest_of_the_run` |
| 작품 8편 모두 `rights_unverified`(사망 연도 확인 불가) → **30일 동안 다시 안 봄** | 확인 API 의 '일시 장애'와 '정말 모름'을 같은 사유로 처리 | 일시 장애는 `verify_unavailable`(대시보드 '확인 API 일시 장애') → **30분 뒤 다시 확인**하고 다음 실행에서 먼저 처리. 대한민국 작가는 Wikidata 가 안 되면 **공유(만료)저작물 Open API(8번)** 로 한 번 더 확인 | 메밀꽃 필 무렵(Wikidata 시간 초과 → 공유저작물로 확인 → 대기열) |
| `['discover']['api_calls']` 가 `{}`, 로그 끝줄 '제안 0편' | 검토 대기 후보 10,608건 ≥ 기준 500건이라 1~3단계를 통째로 건너뜀(의도한 동작). 그런데 **이유가 로그에 없었음** | 건너뛴 이유를 요약(`skipped`)·로그·스케줄러 메시지에 그대로 남김. 지금 꼭 찾아야 하면 `--ignore-backlog`(수동 실행 1회만) | `python -m crawler.discover --mysql --ignore-backlog` |
| 터미널 로그에 Open API 주소가 그대로 찍힐 위험 | httpx 는 요청 URL 을 INFO 로 남김(서비스키·cert_key·KEY 가 쿼리에 들어가는 Open API) | httpx·httpcore 로거에 **키 가림 필터**(`serviceKey=***`) | `test_keys_are_masked_in_logs` |

스케줄러도 바꿨습니다: 작품 찾기가 '일부 API 장애'(`partial`)로 끝나면 20시간이 아니라 **30분 뒤** 다시 시도합니다(화면 메시지: "검색 API 일시 장애 — 30분 뒤 다시 확인").

### 15.2 요청한 순서와 실제로 바꾼 순서

| 단계 | 요청 | 그대로 하면 생기는 문제 | 개선(구현) |
|---|---|---|---|
| 1 | LLM Structured Outputs 로 "후보·근거만" 자동 질문(예시 문구 그대로) | Structured Outputs 만으로는 **웹을 보지 못해** URL 을 지어낼 수 있음. 웹 검색 도구와 JSON 스키마를 한 번에 강제하면 인용(출처) 정보가 빠지기 쉬움 | **호출을 둘로 나눔**: ① Responses API `web_search`(도구 사용 강제, `include=web_search_call.action.sources`, 차단 도메인 `filters`) ② 그 답과 '검색에서 확인한 URL 목록'만 주고 `chat.completions.parse`(strict 스키마 `SourceLeads`)로 정리. **검색 인용에 없던 URL 은 비우고 '확인 필요'**. 질문은 사용자 예시 문구 그대로(`SOURCE_QUESTION`), 키가 없으면 사람이 확인한 기본 출처 목록(`seed_sources.yaml`) |
| 2 | MediaWiki·Gutendex 등 API 로 실제 URL·텍스트(XML→JSON) | 연설·인터뷰는 위키문헌에 없음. 공식 기록이 있는데 웹 검색부터 하면 2차 출처(기사·명언 모음)가 섞임 | **공식 Open API 먼저**: 외교부 연설문(16, 본문 포함) · 국회 외빈/취임/시정연설 회의록(15·17·18, PDF 주소) — LLM 없이 바로 후보. 웹 검색 후보는 페이지를 1번 받아 확인(저장 안 함), 유형별 확인기(아래 §15.4). XML 응답(국회·공유저작물)은 기존 `defusedxml` 변환기로 JSON |
| 3 | `completed_sources.yaml` 확인 → `sources.yaml` 에 9개 필드 | 웹 출처에는 '이용 확인 상태·원출처 점수·번역 구분' 같은 정보가 더 필요하지만 필드를 늘리면 기존 수집기 형식이 깨짐 | **9개 필드 그대로**. 이용 확인 상태는 `rights` 칸 앞머리(`[공개 정치 연설]`, `[확인 필요·최소 수집]` …)로 넣어 수집기가 읽고, 나머지는 새 표 `crawl_page_meta` 에 저장. 중복 기준에 **발언자+날짜+제목**(meta_key)과 URL 해시를 함께 씀 |
| 4 | §5.2 흐름 | PDF·Open API 본문·JS 페이지는 기존 HTML 추출로 못 읽음 | `mode` 를 `static`·`selenium`·**`pdf`**(국회 회의록, `selector: speaker:대통령`·`speaker:외빈` 으로 그 발언만)·**`openapi`**(외교부 본문 파일)로 확장. `selector: auto` 는 일반 본문 추출기(메뉴·머리말·댓글 제거). **확인 필요 출처는 최소 수집**(후보 문장 + 앞뒤 1문장 + 링크) |
| 5 | DB 저장 → 완료 목록 → 대기열 초기화 | — | 그대로. Open API 본문 임시 파일(`data/crawler/api_texts/`)도 수집 뒤 지움 |
| (새) | — | 새 도메인을 자동으로 긁으면 커뮤니티·상담 게시판·명언 사이트가 섞임 | **승인 도메인만 수집**. 새 도메인은 '승인 대기'로 쌓고 사람이 승인하면 다음 실행에서 다시 확인해 대기열로(`python -m crawler.domains approve …`) |

### 15.3 ADR-3: 출처형 자동 발견 — LLM 은 후보, 코드·사람은 판정

- 날짜: 2026-12-10 · 상태: 승인(실제 키 연결 확인 전) · 관련: 제안서 '문구별 이용 확인 상태', '출처 표시만으로 이용이 허용되지 않음', PLG §4.3

| 선택지 | 장점 | 단점 |
|---|---|---|
| A. 요청 예시 그대로(LLM 한 번 → URL → 바로 수집) | 단순 | 지어낸 URL·2차 출처·권리 판단을 LLM 이 함, 상담글·개인정보 섞임 |
| B. 공식 Open API 만 | 권리 근거 명확 | 인터뷰·출판사 소개 등은 찾지 못함 |
| **C. 공식 Open API 먼저 + 웹 검색(검색·정리 2번 호출) → 코드 확인 → 승인 도메인만 수집 → 확인 필요는 최소 수집·서비스 금지** | 근거가 남고 재현 가능, 사람 승인 지점이 하나(도메인), 장애에도 기본 목록으로 동작 | 모듈·표 추가, 승인 대기 관리 필요 |

**결정: C.** 근거:
- 저작권법 제24조: 공개적으로 한 정치적 연설과 국회에서 공개적으로 한 진술은 어떤 방법으로도 이용할 수 있음 — **다만 같은 사람의 연설을 편집해 모으는 것은 제외**. 그래서 연설은 '문장 후보' 단위로만 쓰고 한 사람의 연설집을 만들지 않습니다(라벨 기준서·검토 양식에 적음). 제24조의2(공공저작물)는 외교부 게시물의 보조 근거.
- OpenAI 웹 검색: 도메인 필터(최대 100개), 검색 출처 목록(`action.sources`)·인용(`url_citation`)을 받을 수 있음 → 'URL 은 검색에서 확인된 것만'을 코드로 강제.
- Wikiquote: 인용 모음이라 **수집하지 않고**, 원출처 단서(인용 출처 링크)와 '잘못 알려진 인용' 확인에만 씀(차단 목록에 `*.wikiquote.org`).
- 출처 표시만으로 이용이 허용되지 않음(제안서 4쪽) → 권리가 살아 있는 출처는 '확인 필요'로 두고 **전체 본문을 보관하지 않음**(최소 수집), 서비스 반영은 담당자 검토 뒤.

되돌리기: `CRAWL_DISCOVERY_LANES=literature`(예전과 같음) / `CRAWL_DISCOVERY_WEB_SCOPE=approved`(승인 도메인 안에서만 검색) / 도메인 차단 `python -m crawler.domains block <도메인> --note …`.

### 15.4 출처 확인 순서(유형별 확인기)

```
후보(URL 있음?) ─없음→ 제외(url_unverified)
  └ 수집 허용: 차단 목록·상담 게시판 주소 → 제외(domain_blocked / pii_detected)
              새 도메인 → 승인 대기(held, 페이지를 받지 않음)
  └ robots.txt 허용? → 페이지 1번 받아 확인(저장 안 함, 일시 장애면 30분 뒤)
  └ 개인정보·상담글 의심(주민번호 1개 또는 전화·이메일·학급 3개 이상, 게시판 표지 3개 이상) → 제외
  └ 유형별: 연설 = 공식 기관 주소면 '공개 정치 연설'
            출판사 소개 = 국립중앙도서관 ISBN(14)으로 책·저자·발행처 확인, 발행처 홈페이지와 같으면 공식 사이트
            인터뷰·기관 기록 = Wikidata P856(공식 웹사이트)과 주소 비교
  └ 라이선스 표시: 공공누리 1유형·CC BY·CC BY-SA → '이용허락 표시 있음' / CC0·PDM → 퍼블릭 도메인 / NC·ND·공공누리 2~4 → 확인 필요
  └ Wikiquote '잘못 알려진 인용'에 있으면 제외(misattributed), 인용 출처로 실려 있으면 +10점
  └ 원출처 점수 < 40 → 제외(not_original)
```

| 원출처 점수 | 기준 |
|---|---|
| 90 | 공식 Open API(외교부·국회) |
| 85 | 정부·국회 주소(`*.go.kr`, `record.assembly.go.kr` …) |
| 80 | 공식 사이트(Wikidata P856 또는 ISBN 발행처 주소와 일치) |
| 70 | 출판사 소개 + ISBN 확인 |
| 60 / 45 | 원 인터뷰 기사 / 그 밖 |
| +10 / −25 | Wikiquote 인용 출처 / 페이지에 발언자·제목이 없음 |

이용 확인 상태(4가지)와 서비스 반영:

| 상태 | 수집 | 서비스 |
|---|---|---|
| 퍼블릭 도메인 | 전체 | 검토 뒤 가능 |
| 이용허락 표시 있음 | 전체(라이선스 조건·출처 표시 기록) | 검토 뒤 가능 |
| 공개 정치 연설 | 전체(연설 부분만) | 검토 뒤 가능(한 사람 연설 모음 금지) |
| **확인 필요** | **최소 수집**(후보 문장 + 앞뒤 1문장 + 링크) | **금지** — 게시판에 '서비스 금지' 표시, 담당자 이용 확인 뒤에만 |

번역 구분: 원문 · 자체 번역 필요(영어 원문) · 출간 번역(번역자 있음) · 기관 번역(비공식 국문본·통역).

### 15.5 저장되는 데이터(새 표 2개)

| 표 | 무엇 |
|---|---|
| `crawl_page_meta` | 페이지마다 출처 유형·이용 확인 상태·수집 방식(full/minimal)·기관·날짜·번역 구분·원출처 점수·도메인·중복 키(발언자+날짜+제목, UNIQUE). `crawl_work_pages` 를 지우면 함께 지워짐 |
| `crawl_domains` | 도메인 승인 목록(approved/pending/blocked)·근거·허용 출처 유형·처음 본 주소·본 횟수·승인자·승인 시각. `domains.yaml` 승인 목록은 처음 실행 때 넣고, 사람 결정은 덮어쓰지 않음 |

### 15.6 「웹크롤러」 탭 — 바뀐 점

| 영역 | 바뀐 점 |
|---|---|
| 검색 API 유형 | 13종(14 국립중앙도서관 ISBN · 15 국회 외빈연설 · 16 외교부 연설문 · 17 국회 취임연설 · 18 국회 시정연설 포함)을 **4개 묶음**(OpenAI / 위키미디어 / 도서·저작권 목록 / 공공 연설 Open API·출처 확인)으로 파이를 그림. 색 13개는 서로 구분되지 않아(색각 이상 기준) 검증된 4색을 묶음에 쓰고, **API 별 건수는 범례 아랫줄과 '표로 보기'에 13종 모두(0건 포함)** |
| 최근 12개월 | 선 그래프는 묶음 4줄, 아래 '검색 API 13종 월별 호출 수 표로 보기' |
| 출처 유형·이용 확인 상태(새) | 유형 × 상태 표(페이지 수), 서비스 가능/검토만 후보 문장 수, 승인 대기 도메인 수 |
| 수집한 글 | 거르기에 '출처 유형'·'이용 확인 상태', 줄마다 상태 표(글자 + 테두리, 확인 필요는 '서비스 금지') |
| 원문 쪽지(드로어) | 출처 유형·기관·날짜, 이용 상태, 원출처 점수·도메인·번역 구분, 최소 수집이면 '원문 발췌(최소 수집)' |
| 12-09 영상 문제 | 드로어를 연 채로 보면 실패 사유 범례가 한 글자씩 꺾이던 것 → 칸이 좁으면 범례를 도넛 아래로(컨테이너 쿼리). '문장' 숫자 줄바꿈(1,51/2) → 숫자 칸 줄바꿈 금지. 구텐베르크 『논어』 원문이 머리말(Title·Author·Release date)과 줄마다 끊긴 문단으로 보이던 것 → 머리말·꼬리말 제거, HTML 소스 줄바꿈은 공백으로(`<br>` 만 줄바꿈) |

### 15.7 설정(.env) — 추가분

| 변수 | 기본값 | 설명 |
|---|---|---|
| `CRAWL_DISCOVERY_LANES` | `literature,official,web` | 찾기 방식(문학 작품 · 공식 연설 Open API · OpenAI 웹 검색) |
| `CRAWL_DISCOVERY_SOURCES_PER_RUN` | `6` | 웹 검색 출처 후보 수(1회) |
| `CRAWL_DISCOVERY_OFFICIAL_PER_RUN` | `4` | 공식 연설 Open API 에서 가져올 연설 수(1회) |
| `CRAWL_DISCOVERY_SEARCH_MODEL` | (비움 = `OPENAI_MODEL`) | 웹 검색 모델(Responses API `web_search` 지원 모델) |
| `CRAWL_DISCOVERY_WEB_SCOPE` | `open` | `open`: 차단 목록만 빼고 검색(새 도메인은 승인 대기) · `approved`: 승인 도메인 안에서만 |
| `CRAWL_DISCOVERY_ERACO` | `제22대,제21대` | 국회 회의록 API 대수(앞에서부터) |
| `CRAWL_DISCOVERY_MINIMAL_CONTEXT` | `1` | 최소 수집 때 후보 문장 앞뒤로 남길 문장 수 |
| `CRAWL_DISCOVERY_API_RETRIES` | `3` | maxlag·429·503 재시도 횟수(Retry-After 지킴) |
| `CRAWL_DISCOVERY_API_MAX_WAIT_S` | `30` | 재시도 전 한 번에 쉬는 최대 시간 |
| `CRAWL_DISCOVERY_WIKIDATA_MAXLAG` | `0` | 0 = 읽기 요청에 maxlag 안 붙임 |
| `CRAWL_DISCOVERY_GUTENDEX_TIMEOUT_S` | `20` | Gutendex 대기 시간(연속 2번 실패 → 그 실행 동안 건너뜀) |
| `CRAWL_DISCOVERY_TRANSIENT_RECHECK_MINUTES` | `30` | 일시 장애로 못 본 후보를 다시 확인하기까지 |
| `NL_CERT_KEY` | (비움) | 14. 국립중앙도서관 ISBN 서지정보 인증키 |
| `ASSEMBLY_API_KEY` | (비움) | 15·17·18. 열린국회정보 인증키(16. 외교부는 `DATA_GO_KR_SERVICE_KEY` + 활용신청) |

키가 비어 있으면 그 Open API 는 호출하지 않고 대시보드에 '건너뜀: 인증키 없음'으로 남깁니다(연동 상태 탭에도 '키가 비어 있어요').

### 15.8 확인 방법

```powershell
cd D:\minjae\aidul-agent\backend
# 인터넷 없이 세 갈래 전체(가짜 API·고정 HTML/PDF) — 별도 DB 권장
python -m crawler.discover --mysql --fixtures tests/fixtures/crawler --per-region 4 --ignore-backlog
type data\crawler\sources.yaml          # 9개 필드, rights 앞머리 [공개 정치 연설] 등, mode static/pdf/openapi
python -m crawler.domains list          # 승인 6 · 승인 대기 1(www.haneul-books.kr)
python -m crawler.domains approve www.haneul-books.kr --types publisher_intro --note "출판사 소개 — 저작권 문구 확인" --by 홍길동
python -m crawler.discover --mysql --fixtures tests/fixtures/crawler --lanes web --ignore-backlog   # 승인된 출처 다시 확인 → 대기열
python -m crawler.auto_run --force      # 대기열 2쪽씩(반복)
```

```sql
SELECT m.source_type, m.usage_status, m.collect_mode, COUNT(*) FROM crawl_page_meta m GROUP BY 1,2,3;
SELECT domain, status, seen_count, sample_url FROM crawl_domains ORDER BY status, seen_count DESC;
SELECT api, status, reason, COUNT(*) FROM crawl_api_calls GROUP BY 1,2,3 ORDER BY 1;
```

### 15.9 테스트와 E2E

| 파일 | 무엇을 |
|---|---|
| `tests/test_discovery_sources.py`(28) | 웹 검색→정리 2번 호출(요청 본문: web_search·tool_choice·include·filters, strict 스키마), 검색에 없던 URL 비움·추적 꼬리 제거, 키 없음→기본 목록, 도메인 승인·차단·대기·상담 주소, 승인 대기는 페이지를 받지 않음, 라이선스 표시 6가지, 원출처 점수, rights 앞머리 왕복, **개인정보 정규식이 웹 가드와 같은지**, HTML 줄바꿈·구텐베르크 머리말·일반 추출기·국회 회의록 PDF 발언자·최소 수집, Open API 14~18(국회 JSON·INFO-200·ERROR-290·ERACO 검증, 국립중앙도서관 000/010, 외교부 returnType=JSON, 키 미노출), Retry-After 3번·연속 실패 차단·로그 키 가림 |
| `tests/test_crawler_discovery_mysql.py`(5) | 문학 갈래(메밀꽃 = 공유저작물로 확인) + **공식·웹 갈래**(PDF·openapi 대기열, 승인 대기 → 승인 → 다시 확인 → `[확인 필요·최소 수집]`, meta 표) |
| `tests/test_crawl_scheduler_mysql.py` | 스케줄러 끝에서 끝까지: 13쪽 대기열(9개 필드) → 2쪽씩 7번 → 완료 14 · 실패 1, 공개 정치 연설 ≥ 4, Open API 본문 파일 삭제 |
| 프런트 `CrawlerPage.test.tsx`(8)·`App.test.tsx` | 4개 묶음 파이(14~18 이름 표시), 묶음 선 그래프, 출처 유형×이용 상태 표, 거르기 2개, 연동 상태 14~18 |

샌드박스 E2E(가짜 API·고정 HTML/PDF, MySQL `aidul_crawl_e2e`): 기본 수집처 → 세 갈래 찾기(후보 29 · 대기열 13쪽 · 승인 대기 1) → 수집 성공 16쪽(기본 수집처 포함) · 실패 1쪽(봄봄: 목차뿐) → 원문 대조 → 도메인 승인 → 일시 장애(실제 네트워크 차단) → 30분 뒤 다시 확인 → 대기열 → 최소 수집. 화면은 최종 보고의 스크린샷.

### 15.10 한계와 다음 단계

- 샌드박스는 외부 API 에 접속할 수 없어 **가짜 API(응답 모양은 명세서·xlsx 예시 기준)** 로 확인했습니다. 실제 키를 넣은 첫 실행 뒤 대시보드 실패 사유(`auth_failed`·`key_missing`·`not_found`)를 보고 고칩니다.
- 외교부 연설문(16)은 공공데이터포털 **활용신청 승인**이 있어야 응답합니다(키가 있어도 미신청이면 `SERVICE_KEY_IS_NOT_REGISTERED_ERROR`).
- 국회 회의록 PDF 의 발언자 표시(◯대통령 …)는 회의록 양식이 바뀌면 다시 맞춰야 합니다 — 게시판 '원문'으로 주기적으로 확인하세요.
- 웹 검색은 유료 호출입니다(검색 1번 + 정리 1번). `CRAWL_DISCOVERY_SOURCES_PER_RUN` 과 실행 주기(20시간)로 비용을 묶습니다.
- ~~검토 대기 후보가 기준(500건)을 넘으면 찾기를 쉽니다. 12-09 기준 10,608건 → 먼저 검토하거나, 시험할 때만 `--ignore-backlog`.~~ → 이 한계가 운영에서 '밤새 작품 찾기 0회'로 드러나 §16 에서 기준을 바꿨습니다(자동 수집은 최근 7일 새 글 수).

## 16. 작품 찾기가 밤새 쉰 문제 — 기아 상태·Job 디스크·마지막 자동 확인(2026-12-18 개선)

### 16.1 증상(데모 영상 `2026_12_18_demo.mp4`, 운영 10:11~10:12 화면)

| 화면 | 보인 것 |
|---|---|
| 「연동 상태」 | 모두 정상. 웹크롤러 줄: 마지막 수집 12-18 00:10(소스 1/1) · 원문 대조 12-18 00:21 · **최근 자동 작품 찾기 '아직 기록이 없어요'** · 게시판 수집 완료 7쪽, 대기열 0쪽 · `quote_candidates` 12,661건 |
| 「웹크롤러」 하루(12-18) | 검색 API 13종 모두 0 · 성공 0 · 실패 0 · 건너뜀 0 · 페이지 수집 성공 3. **이번 달·올해도 API 호출 0** |
| 수집한 글 7편 | 12-18 00:00 구텐베르크 2권, 00:10 ctext(Selenium), 나머지는 12-17 `지금 한 번` 실행분 |

### 16.2 원인 — '호출 실패'가 아니라 '한 번도 부르지 않음'

사용자 추측(검색 API 가 호출되지 않아서)은 결과로는 맞고, 이유는 API 쪽이 아니었습니다. 「연동 상태」의 Open API 가 모두 ○ 이고, 실패 0·건너뜀 0 은 **작품 찾기 프로세스 자체가 시작되지 않았다**는 뜻입니다.

1. **작품 찾기 기준의 기아 상태(starvation).** 스케줄러는 '검토 대기 후보 **문장**이 500건 이상이면 작품 찾기를 쉼'이었습니다. 구텐베르크 책 3권만으로 12,658건(문장) → 00:20 부터 05:50 까지 34칸 모두 `idle`. 문장 상태(`collected`)를 바꾸는 검토 기능이 없어(검토는 CSV 시트에서) 숫자는 늘기만 하고 **저절로 풀릴 수 없는** 조건이었습니다. 운영체제 수업의 '특정 프로세스가 자원을 영원히 못 받는 기아 상태'와 같고, 해결도 같습니다(오래 기다리면 기회를 줌 = 에이징). 이 한계는 §15.10 에 '12-09 기준 10,608건'으로 적혀 있었지만 운영에서 처음 드러났습니다.
2. **'쉼'이 아무 데도 남지 않음.** `idle` 칸은 DB(`crawl_runs`)에도 실행 기록 파일에도 쓰지 않아, 화면에서는 00:21 이후 멈춘 것(시스템 오류)처럼 보였습니다. 이유는 Cloud Run Job 로그(stdout)에만 있었습니다.
3. **(다음 함정) Job 컨테이너 디스크는 휘발성.** 작품 찾기가 만든 대기열 사본 `data/crawler/sources.yaml` 과 Open API 본문(외교부 연설문 `api_texts/*.txt`)은 컨테이너 안에 쓰였습니다. Cloud Run Job 은 실행마다 새 컨테이너라 다음 칸의 대기열 수집이 `FileNotFoundError` 로 실패합니다(Part 4 4.4: 컨테이너가 사라지면 컨테이너 레이어의 파일도 사라짐 → 볼륨에). 1번 때문에 아직 드러나지 않았을 뿐입니다.

재현(작업 환경 MySQL·실제 수집기·오프라인 고정 HTML, `docs/TEST_RESULTS.md` §15): 예전 코드 → `00:20~05:50 idle "검토 대기 후보 12658건 — 작품 찾기 쉼(기준 500건)"`, `crawl_runs` = 수집·원문 대조 2줄뿐 — 영상과 같음. 1번만 고치고 컨테이너 디스크를 칸마다 지우면 → 외교부 연설문 페이지가 3번 실패해 `failed`.

### 16.3 ADR-5: 사람 검토 속도를 무엇으로 셀까

| 대안 | 장점 | 단점 |
|---|---|---|
| A. 500 → 20,000 처럼 숫자만 올림 | 한 줄 | 책 몇 권이면 다시 영원히 멈춤(근본 원인 그대로) |
| B. 문장 대신 '검토 대기 글 수'(누적) | 단위는 맞음 | 검토 완료를 기록하는 기능이 없어 역시 늘기만 함 → 다시 기아 |
| C. 검토 완료 버튼·상태 변경 기능 추가 | 정확 | 「웹크롤러」 화면·DB 변경(이번 요청 범위 밖), 사람이 누르지 않으면 같은 문제 |
| **D. 최근 7일 동안 새로 모은 글(페이지) 수 ≥ 40 이면 쉼** | 사람 검토 단위(글)와 주기(주 1회 검토표)에 맞음, 7일이 지나면 **저절로 풀림**, 새 표·열 없이 기존 인덱스(`idx_work_pages_status (status, collected_at_utc)`)로 조회 | 사람이 검토를 못 해도 7일 뒤엔 다시 찾음 — 상한이 '속도'라서 의도된 동작(한 주 최대 약 1~2묶음) |

**결정: D.** 스케줄러가 기준을 정하므로 작품 찾기 프로세스에는 `--ignore-backlog` 를 넘겨 문장 기준을 두 번 적용하지 않습니다. 수동 실행(`python -m crawler.discover`)의 문장 기준은 그대로입니다(수집기 코드는 바꾸지 않음).

### 16.4 개선된 한 칸(운영: Cloud Scheduler → Cloud Run Job)

```mermaid
sequenceDiagram
  autonumber
  participant CS as Cloud Scheduler(00:00~05:50, 10분)
  participant J as Cloud Run Job(새 컨테이너)
  participant A as crawler.auto_run
  participant S as CrawlScheduler.run_once
  participant DB as Cloud SQL(MySQL)
  participant B as 버킷 /app/reports
  participant W as 웹 「연동 상태」

  CS->>J: jobs:run(실행 전용 계정)
  J->>A: python -m crawler.auto_run
  A->>S: 지금 칸
  S->>DB: 소스 상태 · 대기열 · 마지막 작품 찾기 · 최근 7일 새 글 수
  alt 기본 수집처·대기열 남음
    S->>DB: 대기열 사본을 DB 원본에서 다시 만듦(export)
    S->>B: crawler/sources.yaml(버킷)
    S->>J: 자식 run_crawl --config 버킷 사본 --api-texts-dir 버킷
  else 대기열 비었고 최근 7일 새 글 < 40
    S->>J: 자식 discover --ignore-backlog(검색 API 13종)
    J->>B: crawler/sources.yaml · api_texts/*.txt(다음 칸이 읽음)
  else 그 밖
    S-->>A: idle(이유: 다음 작품 찾기 시각 / 최근 7일 새 글 N편 — 언제 다시)
  end
  S->>DB: crawl_runs(쉼 제외)·게시판·호출 기록
  A->>B: crawler_status.json 의 auto_run = 언제·무엇을·왜(쉼 포함)
  W->>B: 읽기 → '마지막 자동 확인' 줄(시간대 안에서 기록이 끊기면 △)
```

### 16.5 바뀐 것(범위: 스케줄러·배포·「연동 상태」만)

| 파일 | 바뀐 점 |
|---|---|
| `app/services/crawl_scheduler.py` | 작품 찾기 기준(최근 7일 새 글 수 + 다시 찾는 시각 안내), `--ignore-backlog`, 대기열 수집 직전 DB→YAML 사본(`_export_queue`), `CrawlWindow.latest_start` |
| `app/core/config.py` · `.env.example` | `(기존)CRAWL_DISCOVERY_REVIEW_PAGES=40` `(변경)CRAWL_DISCOVERY_REVIEW_PAGES=500` · `CRAWL_DISCOVERY_REVIEW_DAYS=7` 추가(문장 기준은 수동 실행용으로 남김) |
| `crawler/auto_run.py` | 칸마다 `auto_run` 구역 기록(쉼·설정 문제·시작 전 실패 포함, 값·본문 없음) |
| `app/services/integration_check.py` | 웹크롤러 줄에 '마지막 자동 확인'(이유 + 시간대 안 기록 끊김 △ + 지난밤 기록 없음 △) |
| `deploy/gcp/crawler_job.sh` | `CRAWL_DISCOVERY_DIR=/app/reports/crawler`, 작업 시간 제한 900초, `status` 가 마지막 자동 확인을 보여 줌 |

수집기(Selenium·BS4·추출)·작품 찾기 로직·Open API 클라이언트·「웹크롤러」 화면·DB 구조는 바꾸지 않았습니다.

### 16.6 운영 반영과 확인(Ubuntu, 한 줄씩)

```bash
export PROJECT_ID=aidul-agent
./deploy/gcp/deploy.sh build
./deploy/gcp/deploy.sh deploy
./deploy/gcp/deploy.sh crawler
./deploy/gcp/crawler_job.sh status
```

`crawler` 마지막의 '지금 한 번'이 바로 작품 찾기를 합니다(기본 수집처 7곳은 이미 모았고 대기열이 비었으며 최근 7일 새 글 7편 < 40). 그 뒤 「웹크롤러」 하루 표의 검색 API 호출이 0 이 아니게 되고, 대기열은 오늘 밤 00:00 부터 2쪽씩 수집됩니다. 「연동 상태」 웹크롤러 줄의 '마지막 자동 확인'에서 언제·무엇을·왜를 봅니다.

### 16.7 테스트

| 시험 | 확인한 것 |
|---|---|
| `test_crawler_discovery.py` +3 | 문장 12,661건이어도 최근 새 글 7편이면 찾음 · 57편이면 쉼 + 다시 찾는 시각(57−40=17번째 글 + 7일) · `--ignore-backlog` · 대기열 수집 전 사본 · 사본 실패해도 수집은 실행 |
| `test_crawl_scheduler.py` +4 | `latest_start`(자정 넘는 시간대 포함) · 쉼도 `auto_run` 에 이유와 함께 · 알 수 없는 키·긴 글 잘라냄 · DB 연결 실패도 '실패 — 이유'(경로 가림) |
| `test_integrations.py` +5 | 마지막 자동 확인 ○(쉼 이유) · 시간대 안 100분 끊김 △ · 00:10(아직 이름) ○ · 지난밤 기록 없음 △ · 실패 × + 안내 · 예전 이미지 – · 내 PC 는 경고 없음 |
| `test_deploy_gcp.py` +2 | Job 환경 `CRAWL_DISCOVERY_DIR=/app/reports/crawler`·900초 · `status` 가 버킷 기록을 한국 시각으로 |
| `test_crawl_scheduler_mysql.py` +1 | 실제 MySQL·수집기·작품 찾기: 문장 12,658건에서도 작품 찾기(대기열 13쪽, 자식 프로세스가 다시 쉬지 않음) → 대기열 사본을 지워도 DB 에서 다시 만들어 14쪽 수집 → 하루 뒤 '새 글 14편 — 쉼 + 다시 찾는 시각' → 8일 뒤 다시 찾음. 사본 만들기를 끄면 `FileNotFoundError` 로 실패함도 확인 |

### 16.8 한계

- 실제 GCP 에서는 실행해 보지 못했습니다(작업 환경에서 GCP 접속 불가). 같은 코드·같은 순서를 로컬 MySQL·고정 HTML 로 재현했고, 새 gcloud 인자(`storage cat`·`--task-timeout 900s`)는 진짜 gcloud 570 으로 형식을 확인했습니다.
- 7일 기준은 사람 검토를 '기다리지' 않습니다 — 검토가 계속 밀리면 「웹크롤러」의 후보가 쌓입니다. 주 1회 [자동 발견 작품 검토표](templates/CRAWL_DISCOVERY_REVIEW_TEMPLATE.md)로 검토하고, 버거우면 `CRAWL_DISCOVERY_REVIEW_PAGES` 를 낮춥니다.
- (별도 관찰) 운영에서 위키문헌 시집 3쪽(윤동주·김소월·한용운)과 ctext 도덕경은 '문장 0'으로 수집됐습니다. 위키문헌의 시집 제목 문서는 판본 안내·차례(시 제목 링크)이고 시 본문은 `하늘과 바람과 별과 시 (1948년)/쉽게 씨워진 시` 같은 **하위 문서**에 있습니다(고정 HTML 시험은 본문이 있는 모양이라 통과). 수집기 추출·수집처 목록은 이번 범위 밖이라 바꾸지 않았고, 다음 작업 후보로 남깁니다([수집처 추가 요청서](templates/CRAWL_SOURCE_REQUEST_TEMPLATE.md)로 하위 문서 URL 을 넣거나, 작품 찾기의 '작품당 하위 페이지' 방식 사용).

## 17. 운영 첫 작품 찾기가 '종료 코드 1' — 수집 이미지에 빠진 라이브러리(2026-12-18 오후)

### 17.1 증상(터미널 기록 12:12 · 데모 영상 `2026_12_18_demo2.mp4` 13:05)

| 화면 | 보인 것 |
|---|---|
| `deploy.sh crawler` | 수집 이미지 빌드 성공 → Job 배포 → '지금 한 번' `Task … failed with exit code: 1`(약 24초) |
| 「연동 상태」 웹크롤러 | `마지막 자동 확인 × 12-18 12:12 · 작품 찾기 실패 — 수집 대기열이 비어 새 작품을 찾아요(최근 7일 새 글 7편/기준 500편 · 검토 대기 문장 10205건)` · `최근 자동 작품 찾기 × 수집기 종료 코드 1: run.log 를 확인하세요` |
| 「웹크롤러」 | 검색 API 하루·이번 달·올해 0(성공·실패·건너뜀 모두 0) |

'작품 찾기 **실패**'는 기준(§16, 사용자 설정 500편)을 통과해 작품 찾기가 **시작**됐다는 뜻입니다. 그래서 `config.py` 의 기준을 올려도 달라지지 않았습니다. 검색 API 가 0 인 것은 API 를 부르기 전에 끝났기 때문입니다.

### 17.2 원인

작업 환경에서 수집 이미지와 같은 파일 구성(Dockerfile.crawler 의 COPY 목록)과 같은 최소 의존성(`requirements-crawler.txt`)만 깐 가상환경으로 스케줄러를 돌리니, 작품 찾기가 0.5초 만에 끝났고 run.log 끝은 이랬습니다.

```
File "…/crawler/discover.py", line 40 → crawler/discovery/official.py, line 20 → app/core/errors.py, line 12
    from fastapi import FastAPI, HTTPException, Request
ModuleNotFoundError: No module named 'fastapi'
```

- 작품 찾기의 공식 연설 갈래(§15, 12-10)는 웹과 같은 Open API 클라이언트를 쓰고, 그 클라이언트의 오류 클래스(`ServiceError`)가 있는 `app/core/errors.py` 가 FastAPI·SlowAPI 를 가져옵니다. 수집 이미지에는 둘 다 없었습니다.
- 12-10 부터 있던 문제지만 운영 작품 찾기는 §16 의 기아 상태 때문에 한 번도 돌지 않았고, 오늘 처음 돌자마자 드러났습니다.
- 같은 경로에서 「공공 데이터」 표 기록기(`app/public_data`)도 이미지에 없었습니다(오류 없이 건너뛰게 짜여 있어 조용했음).
- 시험은 웹·개발 의존성을 모두 깐 환경이라 볼 수 없었고, 자식 프로세스가 결과를 쓰기 전에 죽어 화면에는 'run.log 를 확인하세요'만 남았습니다(그 run.log 는 버킷 안).

### 17.3 바꾼 것

| 파일 | 바뀐 점 |
|---|---|
| `backend/requirements-crawler.txt` | `fastapi`·`starlette`·`slowapi`·`limits`(웹 `requirements.txt` 와 같은 버전) — 가져오기만, 웹 서버는 띄우지 않음 |
| `deploy/gcp/Dockerfile.crawler` | `app/public_data` 필요한 4개 파일 COPY + **마지막 `RUN python -m crawler.image_check`**(실행 사용자로) |
| `backend/crawler/image_check.py`(새) | 진입점 5개(auto_run·run_crawl·verify_sources·discover·domains)에서 import 문(함수 안 지연 import 포함)을 AST 로 따라가 app·crawler 파일이 있는지, 라이브러리를 실제로 가져올 수 있는지 확인. `try/except ImportError` 로 감싼 선택 라이브러리는 없어도 통과 |
| `app/services/crawl_scheduler.py` | 자식이 결과 없이 비정상 종료하면 run.log 끝의 마지막 예외 줄을 뽑아(키·경로·개인정보 가림) 실행 기록 메시지에 + 알려진 원인이면 고치는 방법(`crash_reason`·`with_hint`) |
| `app/services/integration_check.py` | '마지막 자동 확인'이 실패면 계획 이유 대신 결과 메시지, 안내는 '스케줄러'와 '실행 실패'를 나눔(`crawler_job.sh logs`) |
| `deploy/gcp/crawler_job.sh` | `logs`(버킷 run.log 끝부분 + 원인 안내), `status` 실패 이유, Job 배포 줄에 키 이름만, 공유 풀이면 egress 안내 |
| `deploy/gcp/run_logs.py` | `--text`(일반 글 run.log) + 원인 안내 `module_missing`·`egress_timeout` |
| `tests/test_crawler_image.py`(새) | Dockerfile 의 COPY 목록으로 이미지 폴더 구성을 만들고 모든 모듈·라이브러리가 있는지 정적으로 확인(예전 파일에서는 4개 실패) |

### 17.4 ADR-6: 수집 이미지가 웹 모듈을 가져올 때 무엇을 보장할까

| 대안 | 장점 | 단점 |
|---|---|---|
| A. 라이브러리만 추가 | 한 줄 | 다음에 다른 import 가 더해지면 또 운영에서 처음 드러남 |
| B. 수집 이미지에 웹 `requirements.txt` 전체 | 빠질 일이 없음 | LangChain·Presidio·FAISS 까지 — 이미지가 커지고 시작이 느려짐(§3 결정과 반대) |
| C. 오류 클래스를 웹 프레임워크와 분리(구조 변경) | 수집 이미지가 FastAPI 를 몰라도 됨 | 「공공 데이터」·「연동 상태」 공용 모듈까지 바뀜 — 이번 범위 밖, 다음 단계 후보 |
| **D. 라이브러리 추가 + 빌드 자기 점검 + 계약 시험** | 지금 고치고, 다시 빠지면 **빌드**와 **시험**이 막음(운영 00:00 이 아니라) | 라이브러리 4개(수 MB) |

**결정: D.** C 는 공용 모듈 정리 작업 때 함께 합니다(그때도 D 의 점검은 그대로 유효).

### 17.5 운영 반영과 확인(Ubuntu, 한 줄씩)

공공 Open API 시간 초과([ARCHITECTURE §4.8](ARCHITECTURE.md#48-확인-주소와-이미지-계약--cloud-run-예약-주소-healthz수집-이미지에-빠진-라이브러리2026-12-18-오후))와 함께 고치므로 순서가 중요합니다. `egress` 를 `crawler` 보다 먼저 하면 수집 Job 이 처음부터 고정 IP 로 배포되어 '지금 한 번'의 작품 찾기가 외교부·국회 Open API 까지 부릅니다.

```bash
export PROJECT_ID=aidul-agent
./deploy/gcp/deploy.sh build
./deploy/gcp/deploy.sh deploy
./deploy/gcp/deploy.sh egress
./deploy/gcp/deploy.sh crawler
./deploy/gcp/crawler_job.sh status
```

- `crawler` 빌드 끝에 `○ 수집 이미지 점검 통과: 모듈 49개 · 라이브러리 15개(…fastapi…slowapi…)` 가 보여야 합니다.
- '지금 한 번'이 실패하면 `./deploy/gcp/crawler_job.sh logs` — run.log 끝부분과 `원인 안내`.
- 사용자 설정(`CRAWL_DISCOVERY_REVIEW_PAGES=500`)이면 하룻밤 작품 찾기 1번이 최대 약 50쪽이라 7일 동안 기준에 거의 닿지 않습니다 — 사실상 20시간마다 찾습니다. 사람 검토가 밀리면 값을 낮추세요(§16.3).

### 17.6 시험

| 시험 | 확인한 것 |
|---|---|
| `test_crawler_image.py`(7) | COPY 목록대로 만든 폴더에 모든 모듈 · 모든 라이브러리가 `requirements-crawler.txt` 에 · 예전 파일이면 `fastapi`·`slowapi`·`app.public_data` 를 잡음 · 빌드 점검이 실행 사용자로 ENTRYPOINT 앞 · 실행 명령 통과 · 두 requirements 의 같은 라이브러리 같은 버전 · 선택 import 구분 |
| `test_crawl_scheduler.py` +3 | run.log 마지막 예외(키·경로 가림) · **진짜 자식 프로세스**가 가져오기 단계에서 죽으면 메시지에 이유 + `deploy.sh crawler` · 결과 오류가 먼저, 단서가 없으면 예전 문구 |
| `test_integrations.py` +3 | 실패한 칸은 결과(예외)를, 쉼은 계획 이유를 · 실패 안내는 `crawler_job.sh logs` · 공유 풀 안내의 '되돌렸어요' 한 줄 |
| `test_deploy_gcp.py` +2 | `crawler_job.sh logs`(최근 폴더만·키 가림·원인 안내) · `status` 실패 이유 |
| `test_deploy_run_logs.py` +1 | `--text` 모드 |
| 작업 환경 재현 | 예전 구성 → 0.5초 `ModuleNotFoundError`(운영과 같음) / 새 구성·새 가상환경 → 점검 통과, 스케줄러 끝에서 끝까지 작품 찾기 done(대기열 13쪽) → 대기열 수집, `openapi_calls` 에 `caller=crawler` |

### 17.7 한계

- 실제 Cloud Build·Cloud Run 에서는 실행해 보지 못했습니다. 같은 파일 구성·같은 최소 의존성·`ENV=production`·비밀값 없음(빌드 환경)으로 점검과 스케줄러를 재현했습니다.
- 점검은 `import` 문을 따라갑니다. `importlib.import_module("이름")` 처럼 글자로 정하는 가져오기나 bs4 의 `"lxml"` 파서 이름은 보지 못합니다(지금은 lxml 을 requirements 에 직접 적어 둠).

## 18. 05:50 까지 수집하기 · 모은 문장 쓰기 · 게시판 칸 통일(2026-12-20)

### 18.1 증상(데모 영상 `2026_12_20_demo.mp4`, 「웹크롤러」 12-20 16:39)

| 화면 | 보인 것 |
|---|---|
| 수집한 글 | 12-20 수집 시각 00:10 ~ 01:20, 12-19 01:20·01:30 — **01:30 이후 05:50 까지 한 편도 없음** |
| 하루 장부 | API 102회(OpenAI 3 · 위키미디어 81 · 도서 11 · 공공 연설 7), 페이지 수집 성공 13 · 실패 2 |
| 현황 줄 | 수집 완료 38 · 대기열 0 · 포기 5 · 문장 19,778건(문학 41편 19,601 · 연설 2편 177) |

12-18 패치(작품 찾기 기아 해결·수집 이미지 점검)는 운영에서 동작했습니다. 남은 문제는 **'하룻밤 1번'이라는 설계**입니다.

### 18.2 원인 — 하룻밤 36칸 중 26칸이 빈 칸

```
00:00 작품 찾기(약 15쪽) → 00:10~01:20 대기열 2쪽씩 8칸 → 01:30 원문 대조 → 01:40~05:50 쉼 26칸
```

1. 작품 찾기가 성공하면 `CRAWL_DISCOVERY_EVERY_HOURS=20` 시간 동안 쉽니다 → 하룻밤 1번.
2. 재시도를 기다리는 대기열 쪽(30분·1시간·2시간 뒤)도 '대기열 n쪽 재시도 대기'로 작품 찾기를 막았습니다.
3. 원문 대조(20시간마다)가 끝나면 할 일이 없어 '쉼'만 남습니다.

작업 환경 재현(밤 36칸 시뮬레이션, `tests/test_crawler_discovery.py::test_a_whole_night_uses_every_slot`):
예전 정책 = 찾기 1 · 수집 8 · 원문 대조 1 · **쉼 26**, 새 정책 = 찾기 3 · 수집 24 · 원문 대조 1 · 후보 선별 8 · **쉼 0**.

### 18.3 ADR-7: 대기열이 빌 때 작품 찾기를 어떻게 다시 할까

| 대안 | 장점 | 단점 |
|---|---|---|
| A. 사용자 제안: 00:00~05:50 에 대기열이 비면 계속 찾기 + '문장 500건 미만' 조건 | 이해하기 쉬움 | ① 문장은 이미 19,778건 → **'500건 미만'은 영원히 거짓**(조건을 넣으면 오히려 한 번도 안 찾음) ② 찾기 결과가 0쪽이어도 브레이크가 없어 10분마다 OpenAI·위키 API 를 헛부름(비용·위키미디어 예절) ③ 원문 대조가 계속 밀림(찾기가 대조보다 앞) ④ 시간대 조건은 Cloud Scheduler 가 이미 보장 |
| B. `EVERY_HOURS` 를 1~2 로 내림 | 한 줄 | 0쪽이어도 1시간마다 반복, 성공·실패를 구분 못 함, 밤마다 횟수 상한 없음 |
| **C. 하룻밤 예산(BudgetedRefill)** | 수집할 대기열이 떨어지면 다시 찾되 **밤마다 최대 3번**, 지난 찾기가 **0쪽·실패면 30분 백오프**, 재시도 대기 쪽은 막지 않음, 사람 검토 속도(최근 7일 새 글 500편)는 그대로 | 정책 객체 하나 추가 |

**결정: C.** `DiscoveryPolicy`(전략 패턴)로 '지금 찾을지'만 분리했습니다. `CRAWL_DISCOVERY_POLICY=nightly` 면 예전 동작 그대로입니다.
남는 칸은 '쉼' 대신 **모은 문장을 서비스에 쓰는 일(후보 문장 AI 1차 선별)** 에 씁니다(§18.5).

### 18.4 개선된 하룻밤(우선순위: 위가 먼저)

```mermaid
flowchart TD
  T[10분 칸 시작] --> A{기본 수집처 차례?}
  A -- 예 --> C1[수집 run_crawl]
  A -- 아니오 --> B{대기열 쪽 중 지금 차례?}
  B -- 예 --> C2[대기열 2쪽 수집]
  B -- 아니오 --> D{작품 찾기 정책<br/>오늘 밤 3번 미만 · 지난 찾기 0쪽·실패면 30분 뒤<br/>최근 7일 새 글 < 500}
  D -- 찾음 --> C3[작품 찾기 discover<br/>부족 주제 먼저]
  D -- 쉼 --> E{원문 대조 20시간 지남?}
  E -- 예 --> C4[원문 대조 verify]
  E -- 아니오 --> F{선별 전 후보 문장 있음?}
  F -- 예 --> C5[후보 문장 AI 1차 선별 curate]
  F -- 아니오 --> I[쉼 + 이유 기록]
```

| 시각 | 예전 | 이제 |
|---|---|---|
| 00:00 | 작품 찾기 | 작품 찾기(오늘 밤 1/3) |
| 00:10~01:20 | 수집 8칸 | 수집 8칸 |
| 01:30 | 원문 대조 | **작품 찾기(2/3)** |
| 01:40~02:50 | 쉼 | **수집** |
| 03:00 | 쉼 | **작품 찾기(3/3)** |
| 03:10~04:20 | 쉼 | **수집** |
| 04:30 | 쉼 | 원문 대조 |
| 04:40~05:50 | 쉼 | **후보 문장 선별 8칸**(문장 120개씩) |

### 18.5 모은 문장 쓰기 — 후보 문장 AI 1차 선별(curate)

수집 문장 19,778건은 지금까지 게시판·통계·원문 대조에만 쓰였고 '오늘의 문장' 답에는 한 건도 쓰이지 않았습니다
(추천 후보는 `data/quotes/quotes.json` 65건 고정). 빈 칸에서 아래 파이프라인이 문장을 추천 후보로 옮깁니다.

```mermaid
flowchart LR
  Q[(quote_candidates<br/>status=collected)] --> R[① 규칙 검사<br/>길이·한국어·이용 상태·옛한글·민감·개인정보·위기·잘린 문장]
  R -- 규칙 제외 / 사람 확인 --> CR[(candidate_reviews)]
  R -- 통과 --> J[② LLM-as-a-Judge + 라벨 초안<br/>gpt-6-luna Structured Outputs<br/>쉬움·위로·홀로 읽힘·안전 + 주제·메시지·뜻·상황]
  J -- 제외 / 사람 확인 --> CR
  J -- 통과 --> P[③ 추천 후보 등록<br/>quotes Q10001~ · ai_screened<br/>원문 그대로]
  P --> CR
  P --> U[(data_usage<br/>오늘의 문장 - 추천 후보)]
  P -. 5분마다 버전 확인 .-> S[QuoteService 스냅숏<br/>바뀐 문장만 임베딩]
  H[④ 사람 검토<br/>crawler.curate approve / reject / export] --> P
```

| 원칙 | 구현 |
|---|---|
| 문장은 원문 그대로(제안서 'AI 가 만든 문장을 인용문처럼 표시하지 않음') | `quotes.text` = 수집 원문. AI 는 판정·라벨 초안만 씀 |
| 요청 시점에 만들거나 찾지 않음(제안서 '실시간 인용문 생성 제외') | 밤 시간대 일괄 처리. 추천 요청은 저장된 후보에서만 고름 |
| 라벨 초안은 AI, 최종은 사람 | `review_status=ai_screened` → 사람이 `approve` 하면 `human_reviewed`. 출처 표시에 '사람 검토 전'을 붙임 |
| 이용 확인 상태 | 퍼블릭 도메인·공개 정치연설만 자동. 이용허락 표시·확인 필요·출처 글 없음은 '사람 확인' |
| 운영 안전 | `ENV=production` 이면 LLM 판정 없이는 등록하지 않음(`CURATION_REQUIRE_LLM`), 등록 상한 300문장(`CURATION_MAX_POOL`) |
| 위기·주의 | 위기 표현 문장은 규칙에서 제외, LLM 이 주의 코드(BULLYING·TOXIC_POSITIVITY 등)를 달면 그 상황에서는 추천 안 함 |

### 18.6 결과 없음(error.png) — 원인과 세 갈래 해결

입력 "친구가 나보고 뚱뚱하다고 놀렸어", 이번에 본 문장 Q025·Q035 → "지금 이야기에 꼭 맞는 문장을 찾지 못했어요".

| 원인 | 근거 |
|---|---|
| '뚱뚱'이 외모(SELF) 주제로, '놀렸어'가 따돌림(BULLYING) 주의로 잡히지 않음 | 규칙은 '놀림'만 있었음 → 주제 FRIEND · 주의 CLEAR_CAUSE 뿐 |
| 그래서 피해 학생에게 맞지 않는 문장이 후보에 남음 | Q023 '내가 원하지 않는 일은 남에게 하지 말라'(탓으로 들림) · Q063 '비 온 뒤에 땅이 굳어진다'(참으라는 말) — LLM 이 정확히 '맞는 문장 없음'을 고름 |
| 외모 문장이 65건 중 Q035 하나 | 주제별 SELF 20건 중 외모 상황은 Q035 뿐, 다음으로 가까운 것이 Q025 |
| 이번에 본 문장은 무조건 뺌 | 맞는 두 문장(Q035·Q025)을 이미 봐서 남은 후보가 없음 |

| 요청 | 결정 | 이유 |
|---|---|---|
| CASE 1 수집 문장으로 AI 답 | **구현**(§18.5) | 밤에 선별해 둔 문장에서 고르므로 응답 지연·비용이 늘지 않음 |
| CASE 2 관련 수집 문장이 없으면 OpenAI 웹 검색으로 찾아 답 | **요청 시점 검색은 하지 않고, 밤 작품 찾기로 바꿈** | 요청마다 5~20초·검색 비용, 학생 글이 외부 검색에 섞일 위험, 원문 대조·이용 확인 없이 '출처가 틀린 인용문'을 보여 줄 위험, 제안서 '실시간 인용문 생성 제외'와 충돌 → 결과 없음이면 **주제·상황 코드만**(학생 글 없음) `recommendation_gaps` 에 남기고, 다음 작품 찾기의 OpenAI 질문(문학·웹 검색)에 '이 고민의 청소년에게 맞는 작품을 먼저'를 넣음 |
| CASE 3 그 밖의 방법 | **구현** | ① 맥락 규칙 보강(뚱뚱·살쪘·몸무게·키 작 → 외모 / 놀렸·놀려·비웃·조롱·별명 → 따돌림, '놀았어·놀이터·놀려고'는 오탐 시험) ② '이번에 본 문장'만 맞으면 결과 없음 대신 가장 오래전에 본 문장을 "아까 본 문장이지만 지금 이야기에도 잘 맞아서 다시 보여 줄게요"로(QUOTE_RECENT_FALLBACK) ③ 위기 신호는 그대로 도움 안내 |

남는 '결과 없음'은 위기 신호(도움 기관 안내가 우선)와, 규칙·주의로 걸러 보니 정말 맞는 문장이 없는 경우뿐입니다.
그 경우도 코드가 남아 부족한 주제를 밤에 찾습니다(§18.4 '부족 주제 먼저').

### 18.7 게시판 칸 통일 — 같은 뜻은 같은 이름

| 칸(화면) | 「웹크롤러」 수집한 글 | 「공공 데이터」 저장한 공공 데이터 | API 공통 필드 |
|---|---|---|---|
| 글 | 글 제목 | 항목 제목(예: 소방관) | `title` |
| 데이터 활용 | **새 칸** | 예전 '처음 받은 곳' → 실제 쓰인 곳 | `usage_type`(코드 목록) · `usage_labels`(화면 이름) |
| 수집 | 수집 완료 시각 | 처음 받은 시각 | `collected_at` |
| 유형·이용 상태 / 서비스 이름 | 출처 유형 + 이용 확인 상태(권리) | Open API 서비스 이름 | `source_type`·`usage_status` / `source`·`service` |

- 사용자 예시는 공공 데이터의 '서비스 이름'을 `source_type` 으로 적었지만, 웹크롤러의 `source_type` 은 '문학·연설' 같은 **내용 유형**이라
  이름이 같으면 뜻이 달라집니다. 그래서 '서비스 이름'은 기존 `source`·`service` 그대로 두고, 공공 데이터의 `source_type` 에는
  같은 뜻(내용 유형 = 묶음 youth·life·books·speech)을 넣었습니다.
- '이용 확인 상태'(`usage_status`, 권리)와 '데이터 활용'(`usage_type`, 어디에 쓰였는지)은 다른 칸입니다.
- 예전 필드(`first_seen`·`first_caller`)는 그대로 남겨 다른 화면·MCP 가 깨지지 않습니다. DB 열 이름은 바꾸지 않았습니다.

| 데이터 활용 코드 | 화면 이름 | 언제 기록 |
|---|---|---|
| `quote_answer` | 오늘의 문장 - AI 답변 | 수집 문장이 추천 답으로 쓰일 때(글 + 같은 원문 주소의 공공데이터 항목) |
| `quote_pool` | 오늘의 문장 - 추천 후보 | 후보 문장 선별로 추천 후보에 등록될 때 |
| `quote_reference` | 오늘의 문장 - '참고' | 오늘의 문장 '참고' 카드에 보일 때 |
| `drawing_reference` | 무슨 그림일까? - '참고' | 그림 놀이 '참고' 카드에 보일 때 |
| `crawler_discovery` 등 | 웹크롤러 - 출처 찾기 · 연동 상태 - 점검 · Open API 조회 · MCP·AI 에이전트 · '참고' 예열 | 예전 항목은 처음 부른 곳으로 짐작(실제 서비스 기록이 생기면 그것만 보임) |

'무슨 그림일까? - AI 답변'은 예약만 했습니다(D32): 아이에게 보이는 그림 놀이 말은 아이 말투·해석 금지 규칙이 있어 인용문을
그대로 쓸 수 없고, 그림 '참고' 카드는 'Open API n번' 출처 표시라 수집 문장을 넣으려면 화면 변경이 필요합니다.

### 18.8 바뀐 것(범위: 웹크롤러·공공 데이터 + 그 데이터를 쓰는 '오늘의 문장' 추천 경로)

| 파일 | 바뀐 점 |
|---|---|
| `app/services/crawl_scheduler.py` | `DiscoveryPolicy`(BudgetedRefill·NightlyOnce), 재시도 대기 쪽은 막지 않음, 새 작업 `curate`, `discover_runs_since`·`last_discover_run`·`curation_backlog` |
| `crawler/curation/*` · `crawler/curate.py`(새) | 규칙 검사 · LLM-as-a-Judge(OpenAI·규칙) · 등록 · 사람 검토 CLI(list·approve·reject·export) |
| `app/db/schema.sql` | 새 표 3개(`candidate_reviews`·`data_usage`·`recommendation_gaps`) — 기존 표·열 변경 없음 |
| `app/db/data_usage.py`·`quote_pool.py`(새) · `store.py` | 데이터 활용 이름표·기록, 추천 후보 묶음·결과 없음 기록 SQL |
| `app/services/quote_service.py` · `app/rag/retriever.py` · `app/graphs/quote_graph.py` · `app/rag/context.py` | 추천 후보 묶음 스냅숏(바뀐 문장만 임베딩), 다시 보기, 결과 없음 코드 기록, 맥락 규칙 보강 |
| `app/services/crawler_dashboard.py` · `app/public_data/dashboard.py` · 두 라우터·스키마 | 공통 칸·데이터 활용 필터·선별 현황 |
| `app/graphs/reference_graph.py` · `app/public_data/repository.py` | '참고'에 보인 항목의 데이터 활용 기록(뒤에서) |
| `crawler/discover.py` · `discovery/suggesters.py`·`sources.py` | 부족 주제를 OpenAI 질문에 한 줄 더함 |
| `app/services/integration_check.py` | **이름표 두 줄만**(`curate` → '후보 문장 선별') — 새 작업이 「연동 상태」에 '원문 대조'로 잘못 보이지 않게. 다른 동작은 그대로 |
| 프런트 `CrawlerPage.tsx`·`PublicDataPage.tsx`·`components/DataUseCell.tsx`(새)·`api.ts`·`styles.css` | '데이터 활용' 칸·필터·드로어, 현황 줄 '오늘의 문장 추천 후보' |

### 18.9 운영 반영과 확인(Ubuntu, 한 줄씩)

```bash
./deploy/gcp/deploy.sh build
./deploy/gcp/deploy.sh deploy
./deploy/gcp/deploy.sh crawler
```

- 웹 서버·수집 Job 이 켜질 때 `schema.sql` 이 새 표 3개를 만듭니다(`CREATE TABLE IF NOT EXISTS`, ALTER 없음).
- 다음 날 아침 「웹크롤러」: 수집 시각이 01:30 이후에도 이어지고, 현황 줄 '오늘의 문장 추천 후보'가 0 보다 큽니다.
- 사람 검토(주 1회, `docs/templates/CURATION_REVIEW_SHEET.md`):

```bash
cd backend
python -m crawler.curate list --stage promoted
python -m crawler.curate export --stage promoted --out reports/curation_review.csv
python -m crawler.curate approve Q10003 --by 검토자이름
python -m crawler.curate reject Q10007 --by 검토자이름 --reason "맥락 없으면 오해"
```

- 되돌리기: `CRAWL_DISCOVERY_POLICY=nightly`(예전 하룻밤 1번) · `CURATION_ENABLED=false`(선별 끔) · `QUOTE_POOL=off`(추천은 quotes.json 만).

### 18.10 시험

| 시험 | 확인한 것 |
|---|---|
| `test_crawler_discovery.py` +9 | 01:30 에 다시 찾음(예전 정책은 20시간 쉼) · 3번 상한 · 0쪽·실패 30분 백오프 · 재시도 대기 쪽이 찾기를 막지 않음 · 빈 칸은 선별 · **36칸 시뮬레이션 쉼 0** |
| `test_curation.py`(30) | 규칙 검사 10종 · 이용 상태별 사람 확인 · LLM 출력 검증(모르는 코드 제거·점수 자르기·꺾쇠 제거) · Structured Outputs·호출 기록·실패 3종 · 키 없으면 규칙 판정 · CSV 수식 주입 · 데이터 활용 이름표·'웹크롤러 → AI 답변' |
| `test_quote_pool.py`(16) | error.png 재현 → 안전한 문장 · Q023·Q063 은 따돌림에 안 나옴 · 다시 보기 · 위기는 그대로 · 묶음 합치기·꺼짐·사람 승인만 · 바뀐 2건만 임베딩 · 활용·결과 없음 기록(학생 글 없음) |
| `test_curation_mysql.py`(6) | 실제 MySQL: 선별 → Q10001 등록(원문 그대로·태그·출처) · 운영은 LLM 없이 등록 안 함 · 추천 서비스가 묶음을 씀 · 승인·제외 · 두 게시판 같은 이름 · 스케줄러 대기 수·밤 횟수 |
| `test_crawl_scheduler_mysql.py`(수정) | 끝에서 끝까지: 수집 → 찾기 → 대기열 → **다시 찾기** → 원문 대조 → **선별(실제 자식 프로세스)** → 쉼 |

### 18.11 한계

- 운영 OpenAI(gpt-6-luna)로 판정한 결과는 아직 보지 못했습니다(작업 환경은 외부 연결 차단 — 형식은 가짜 응답으로 시험). 첫 주는 `list --stage promoted` 로 20건쯤 직접 읽어 기준(`CURATION_MIN_SCORE`)을 조정하세요.
- 수집 문장의 대부분(구텐베르크 영어 원문)은 '번역 필요'로 규칙에서 빠집니다. 영어 문장을 쓰려면 번역·검수 절차가 따로 필요합니다(로드맵).
- 결과 없음이 0 이 되지는 않습니다: 위기 신호와 정말 맞는 문장이 없는 경우는 남습니다(그때도 코드가 남아 밤에 보충).

## 19. 원문 대조·수집처·검토 기준 — E2E 3차 조치(2026-12-24)

| 바뀐 것 | 예전 | 지금 |
|---|---|---|
| 한문 고전 대조 | ctext.org(자동 접속 금지 → 본문 대신 보안 확인 화면 → '불일치' 21) | 중국어 위키문헌(`data/quotes/verify_pages.json`) |
| 한국 시·소설 대조 | 쪽을 정하지 않음(24) | 7문장은 한국어 위키문헌. 남은 17문장은 사람이 판본을 정함 |
| 막힌 화면 | '불일치' | '확인 못 함' |
| 수집처 `ctext_daodejing` | ctext.org(문장 0) | 중국어 위키문헌 도덕경(id 는 그대로 — 게시판의 같은 글을 고쳐 씀). 크롬(Selenium)으로 받아 크롬 경로도 함께 확인 |
| 문장 0개인 기본 수집처 | 한 번 '성공'이면 다시 받지 않음 | 3일 뒤 다시(시집 3편·도덕경) |
| 작품 확인 순서 | Gutendex → Wikidata | Wikidata → 모를 때만 Gutendex |
| 서비스에 나가는 수집 문장 | AI 1차 선별 통과(`screened`) | 사람이 승인한 것만(`reviewed`), 소설 속 장면은 뺌 |

**수집 이미지도 다시 만들어야 합니다.** 대조·수집 코드는 수집 Job 안에서 돌기 때문입니다: `./deploy/gcp/deploy.sh crawler`.

운영 DB 의 수집 문장 검토는 Cloud SQL 콘솔(Cloud SQL Studio)에서 할 수 있습니다. SQL 은 [검토 시트](templates/CURATION_REVIEW_SHEET.md) §2 에 있습니다.
