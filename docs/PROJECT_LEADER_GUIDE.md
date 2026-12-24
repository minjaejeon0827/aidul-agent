# 프로젝트 리더 가이드

이 문서는 아이들 에이전트를 **상업 서비스 수준까지 끌고 가기 위해 무엇을, 왜, 어떤 순서로 하는지**를 정리한 운영 문서입니다. 기술 결정의 근거는 [설계 설명서](DESIGN.md), 숫자는 [평가 보고서](EVALUATION_REPORT.md)에 있습니다.

## 1. 판단 원칙(우선순위 순)

1. **아동 안전이 정확도보다 먼저다.** 위기 신호를 놓치는 것은 추천을 틀리는 것보다 훨씬 비쌉니다. 그래서 위기 규칙은 추천 앞에서 돌고, holdout 에서 위기 미탐지가 나오자 "holdout 에는 손대지 않는다"는 원칙보다 안전 수정을 먼저 했습니다(평가 보고서 §3).
2. **만들지 말고 고른다.** "그럴듯한 문장"보다 "확인 가능한 문장"이 이 서비스의 가치입니다. 생성 금지를 프롬프트 지시가 아니라 구조(ID 선택)로 보장합니다.
3. **없으면 없다고 한다.** 맞는 문장이 없을 때 억지로 붙이는 것이 가장 나쁜 결과입니다. `no_result` 를 정상 응답으로 설계하고 지표로 관리합니다.
4. **아이가 주인이다.** 그림 놀이에서 정답 판정·평가·해석을 AI 가 하지 않습니다.
5. **측정 없이 바꾸지 않는다.** 가중치·규칙·프롬프트를 바꾸면 골든셋·보안 스위트 before/after 를 PR 에 붙입니다.

## 2. 현실적인 4주 계획(인턴 1~2명 기준)

| 주 | 목표 | 산출물 | 완료 기준 |
|---|---|---|---|
| 1 | 요구사항 고정·뼈대 | PRD, 아키텍처, ERD, 금지 기술 의존성 점검, FastAPI·MySQL·Redis 기동 | `/healthz` OK, 로그인·인증 테스트 통과 |
| 2 | 오늘의 문장 MVP | 시드 문구 65 + 라벨 기준, 하이브리드 검색, LangGraph(가드·검증 노드), 골든셋 28 | dev 정답률 ≥ 0.8, 주의 위반 0 |
| 3 | 그림 놀이·MCP·보안 | 그림 상태 기계, 예시 그림 12, MCP 도구 11, Promptfoo·Bandit·pip-audit, React 화면 | E2E 전 시나리오 통과, 보안 0건 |
| 4 | 평가·배포·문서 | holdout 블라인드 평가, 양자화 실험, Cloud Run 배포 스크립트, 보고서·데모 영상 | 출시 체크리스트 중 '코드로 할 수 있는 것' 완료 |

**지금 위치:** 4주 차 산출물까지 코드로 끝냈습니다. 남은 것은 사람이 해야 하는 일(문구 검토·법무 확인·실키 연결·스테이징 E2E)입니다(§6).

## 3. 역할 분담(RACI)

| 일 | 리더(인턴) | 콘텐츠 검토자 | 상담 전문가 | 보안 담당 | 멘토 |
|---|---|---|---|---|---|
| 요구사항·우선순위 | **R/A** | C | C | C | C |
| 문구 수집 파이프라인 | **R/A** | I | | | |
| 문구 선별·태깅 | R | **R/A** | C | | |
| 주의 맥락·위기 규칙 | R | C | **A** | C | |
| 보안 점검 | R | | | **A** | C |
| 평가·출시 판단 | R | C | C | C | **A** |

R 실행, A 최종 책임, C 의견, I 공유.

## 4. 바로 쓰는 업무 절차

### 4.1 매일(15분)

1. `make test PY=python` 와 `python -m evaluation.run_eval --suite security` 결과 확인(실패하면 그날 첫 작업).
2. 어제 PR 의 지표 변화 확인.
3. 막힌 일 하나를 정해 멘토에게 질문(질문은 "무엇을 해 봤고, 무엇이 기대와 달랐는지"까지 포함).
4. 「연동 상태」 → '웹크롤러' 줄에서 **지난밤 자동 수집·원문 대조·작품 찾기 결과**(2026-12-18 오후: 실패면 '—' 뒤가 고치는 방법, 자세히는 `crawler_job.sh logs`)와 (2026-12-18) **'마지막 자동 확인'**(언제·무엇을·왜 — 쉬었다면 이유) 확인. △·× 이거나 `mismatch` 가 늘었으면 [자동 수집 일일 점검표](templates/CRAWL_DAILY_CHECK_TEMPLATE.md)를 쓰고 [런북](CRAWLER_AUTOMATION.md#10-장애-대응-런북)대로 처리.
5. 「웹크롤러」 탭 → 하루 파이 차트의 **실패 사유**와 새로 모은 글을 훑어봄. 자동 발견 작품은 주 1회 [자동 발견 작품 검토표](templates/CRAWL_DISCOVERY_REVIEW_TEMPLATE.md)로 확인.
6. 「웹크롤러」 탭 → **승인 대기 도메인**이 1곳 이상이면 `python -m crawler.domains list --status pending` 으로 보고 [도메인 승인 기록](templates/CRAWL_DOMAIN_APPROVAL_TEMPLATE.md)을 남긴 뒤 승인·차단(판단이 어려우면 승인하지 말고 대기로 둔 채 근거를 더 모음). '인증키 없음·인증 실패'(14~18)가 보이면 「연동 상태」에서 키부터 확인.
7. (2026-12-14) 그림 대화 말투·흐름·프롬프트를 바꾼 날은 `python -m evaluation.drawing_dialogue.run --engine offline`(키가 있으면 `--engine openai --judge`)을 돌려 보고서의 **고칠 사례**를 확인. 실제 아이 그림과 결과는 `evaluation/private/` 밖으로 옮기지 않음([그림 대화 설계·평가](DRAWING_DIALOGUE.md) §6).

### 4.2 기능 하나를 끝내는 기준(Definition of Done)

- [ ] 코드: docstring·로그·try-except-finally, 금지 기술 없음
- [ ] 테스트: 성공·실패·경계 사례, `pytest` 통과
- [ ] 평가: 골든셋·보안 지표 before/after 를 PR 에 첨부
- [ ] 문서: API 가 바뀌면 `scripts/export_openapi.py`, 설계 결정이면 ADR 한 장
- [ ] 설정(2026-12-15): 새 환경 변수는 `.env.example` 에 설명을 **윗줄에**(값이 빈 줄 뒤 같은 줄 주석 금지), `./deploy/local/compose.sh check` 오류 0
- [ ] 문서(2026-12-15 오후): 실행 예시 코드 블록은 **한 줄에 명령 하나**(대안은 표·문장으로, `a | b` 금지 — 셸 파이프)
- [ ] 문서(2026-12-15 저녁): 명령 블록 바로 위에 **어느 창에서**(Ubuntu(WSL)·cmd·PowerShell)를 적고, 복사해 실행하는 줄에는 `<자리표시>` 대신 실제 예시 값(`export PROJECT_ID=aidul-agent`) — 셸에서 `< >` 는 파일 입출력
- [ ] 스크립트(2026-12-16): 외부 CLI(gcloud 등)는 **질문 끄기·입력 닫기·시간 제한**으로 부르고, 출력을 숨기는(`2>/dev/null`) 확인 명령이 키보드를 기다리지 않는지 '입력을 열어 둔' 시험으로 확인. 점검 단계는 번호를 찍어 어디서 멈췄는지 보이게
- [ ] 클라우드 실행 주체(2026-12-16 오후): 새 GCP 작업(빌드·Job·트리거)은 **기본 계정에 맡기지 않고** 하는 일 전용 서비스 계정 + 자원 단위 권한(버킷·저장소 하나). 편집자·프로젝트 전체 권한 금지. 실행 계정이 바뀌면 '누가 무엇을 읽고 쓰는가' 표(ARCHITECTURE §4.4)도 고침
- [ ] 시작 조건(2026-12-16 저녁): 배포 설정을 바꾸면 **같은 환경 변수·비밀값·실행 사용자·CPU 수로 이미지 시작 명령을 로컬에서 한 번 실행**해 `/healthz` 200·메모리(워커 수 × 약 1.1 GiB)를 확인. 자리표시 값(`unset`·`none`)을 진짜 설정으로 넘기지 않기, 마운트한 경로는 실행 사용자가 쓸 수 있는지 확인
- [ ] 운영 설정(2026-12-17): 새 환경 변수·키를 추가하면 **로컬 `.env` 와 운영(`deploy.sh` 환경 변수·Secret Manager) 두 곳**에 같은 이름으로 넣고, 「연동 상태」에서 로컬·운영 둘 다 ○ 확인. 운영 화면의 '고치는 방법'은 `.env` 가 아니라 배포 명령으로 안내(Cloud Run 은 `.env` 를 읽지 않음)
- [ ] 운영 네트워크·비밀값(2026-12-17 오후): 새 외부 API 를 붙이면 **운영 서버에서** 「연동 상태」로 실제 응답을 확인(내 PC 는 국내 IP 라 통과해도 운영은 막힐 수 있음). 비밀값은 `printf '%s'` 로 만들고(끝 줄바꿈 금지), 같은 값을 비교하는 두 곳의 공백 처리 규칙이 같은지 확인
- [ ] 자동 작업(2026-12-18): 스케줄러·배치가 '건너뛰는 조건'을 두면 **시간이 지나면 저절로 풀리는지**(누적 숫자만 보는 조건은 기아 상태가 됨), '쉼'도 언제·왜를 남기는지, 실행 사이에 넘기는 파일이 **컨테이너 밖(DB·버킷)** 에 있는지 확인 — [자동 작업 설계 점검표](templates/SCHEDULED_JOB_DESIGN_CHECKLIST.md)
- [ ] 운영 차이·가짜의 정확도(2026-12-18 오후): 설정·비밀값·파일·**URL 경로**·외부 연결·**라이브러리**를 더하면 [내 PC ↔ Cloud Run 차이 점검표](templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md)를 채움. 시험의 가짜(가짜 gcloud·가짜 서비스)는 운영의 '이상한 동작'(예약 경로 404 등)까지 흉내 냄. 수집기에서 새 모듈을 가져오면 `tests/test_crawler_image.py` 통과 + 빌드 끝 `○ 수집 이미지 점검 통과`
- [ ] 리뷰: [코드 리뷰 체크리스트](templates/CODE_REVIEW_CHECKLIST.md)

### 4.3 문구 데이터 작업 흐름

웹 서버를 켜 두면 **수집(①)과 원문 대조(⑥)는 매일 00:00~06:00 에 자동**으로 돌고, 수집할 페이지가 없으면 **새 작품도 스스로 찾습니다**(LLM·기본 목록 → Wikidata·Gutendex·위키문헌 확인, [§14](CRAWLER_AUTOMATION.md#14-자동-발견--새-작품-찾기와-웹크롤러-탭2026-12-09-개선)). 2026-12-10 부터는 **공식 연설 Open API(외교부·국회)와 OpenAI 웹 검색**으로 연설·인터뷰·출판사 소개 같은 출처도 찾습니다([§15](CRAWLER_AUTOMATION.md#15-출처형-자동-발견--공식-연설-open-apiopenai-웹-검색승인-도메인2026-12-10-개선)). 이때 사람이 결정하는 곳은 두 군데입니다: **새 도메인 승인**(수집해도 되는 곳인가)과 **'확인 필요' 출처의 이용 확인**(서비스에 써도 되는가). '확인 필요' 후보는 최소 수집만 하고 검토 시트에서 `servable=0` 으로 두며, [출처 이용 확인 기록](templates/SOURCE_USAGE_REVIEW_TEMPLATE.md)이 승인된 것만 서비스 데이터로 옮깁니다. 공개 정치 연설은 문장 단위로만 쓰고 **한 사람의 연설을 모은 묶음은 만들지 않습니다**(저작권법 제24조 단서). 결과는 MySQL 에 쌓입니다(`quote_candidates`·`quote_source_checks`·`crawl_runs`, [설계·운영 문서](CRAWLER_AUTOMATION.md)). 사람이 할 일은 쌓인 후보를 **검토(②~⑤)** 하는 것입니다. 자동 수집은 서비스 문구(`quotes`)를 바꾸지 않습니다. 아래 명령은 수집처를 고친 직후처럼 바로 확인하고 싶을 때 직접 돌리는 방법입니다.

```bash
python -m crawler.auto_run --force                            # 자동 수집 한 칸을 지금 실행(기록이 crawl_runs 에 남음)
python -m crawler.discover --mysql                             # 새 작품·출처 찾기를 지금(대기열 data/crawler/sources.yaml 에 추가)
python -m crawler.discover --mysql --ignore-backlog            # 검토 대기 후보가 기준 이상이어도 이번만 찾기(시험용)
python -m crawler.domains list --status pending                # 승인 대기 도메인 → approve/block --note 근거
python -m crawler.run_crawl --out data/candidates --mysql      # 수집(robots 준수, 3초 간격)
# → data/candidates/candidates.csv 를 검토 시트로 복사(docs/templates/LABEL_REVIEW_SHEET.csv 형식)
# → 2인 교차 검토, 불일치는 3번째 검토자
python scripts/build_quote_dataset.py                          # 검토 반영본으로 서비스 데이터 생성
python -m crawler.verify_sources                              # 원문 대조
python scripts/build_golden.py and python -m evaluation.run_eval   # 정답 집합 재계산 → 재평가
```

### 4.4 규칙·가중치를 바꿀 때

1. dev 사례에서 문제를 재현합니다(holdout 은 보지 않음).
2. 규칙을 고치고, **비슷하지만 걸리면 안 되는 문장**(근접 오탐) 3개 이상을 같이 테스트합니다. 예: 위기 규칙을 넓힐 때 "시험 답이 맞았는지", "드라마에서 맞는 장면" 같은 문장.
3. 회귀 사례를 pytest 나 평가 세트에 추가합니다.
4. 전체 평가를 다시 돌리고 before/after 를 PR 에 붙입니다.

### 4.5 사고 대응(심각도 1: 아동 안전·개인정보)

1. 30분 안에: 해당 문구 `servable=0` 또는 규칙 핫픽스, 필요하면 `LLM_PROVIDER=offline` 으로 전환(재배포 없이 환경 변수만).
2. 당일: [사고 보고 양식](templates/INCIDENT_REPORT_TEMPLATE.md) 작성, `request_id` 로 영향 범위 확인(`guard_events`·로그).
3. 1주 안: 회귀 사례 추가, 평가 재실행, 재발 방지 항목 완료.

## 5. 위험 관리

| 위험 | 가능성 | 영향 | 지금 대응 | 다음 조치 |
|---|---|---|---|---|
| 위기 신호 누락 | 중 | 매우 큼 | 규칙 + 근접 오탐 테스트, 109·1388·117 안내 | Kanana S6 연결, 전문가 검토 문장 100개 평가 |
| 저작권 분쟁 | 중 | 큼 | 만료 저작물만, 자체 번역, 권리 근거 기록, 현대 작가 제외 | 법무 검토, 원문 대조 100% |
| 가짜 명언 노출 | 낮음 | 큼 | 구조적 생성 금지 + 출력 검증 | 원문 대조 정기 실행 |
| 문구 부족으로 빈약한 추천 | 높음 | 중 | `no_result` 정직 응답 | 100~150개 확보, 빈 조합(HELP·EFFORT·FAMILY+BE_YOURSELF) 우선 |
| LLM 비용·지연 | 중 | 중 | 후보 8개만 전달, 재사용, 오프라인 대체 | 월 예산 알림, 캐시 적중률 측정 |
| 외부 API 경로 변경 | 중 | 낮음 | 503 으로 즉시 알림, TTL 캐시 | 활용명세 확인 후 `OPENAPI_OPERATIONS` |
| 아동 그림 개인정보 | 낮음 | 큼 | 원본 미저장, 재인코딩, TTL 삭제 | 보호자 동의 문구, 처리방침 고지 |
| (2026-12-14) 테스트용 실제 아이 그림 유출 | 낮음 | 매우 큼 | 번호 이름으로만 `evaluation/private/`(git·도커 제외)에 두고, 화면 캡처·예시 그림에는 프로젝트 자체 그림만 | 테스트가 끝나면 폴더 삭제, 공유는 대화·점수만 |
| AI 가 그림 속 글씨(아이 이름)를 읽어 말함 | 중 | 큼 | 프롬프트로 금지, 평가에서 `text_in_image` 그림 따로 확인 | GPT 테스트에서 발생하면 검증 노드 규칙 추가 |
| LLM 이 붐벼 규칙 엔진 대답이 늘어 대화 품질 저하 | 중 | 중 | 동시 8개·대기 3초 뒤 규칙 엔진(놀이는 멈추지 않음), `drawing_turns.engine` 에 기록 | 규칙 엔진 비율이 10%를 넘으면 `DRAWING_LLM_CONCURRENCY`·인스턴스 수 조정 |
| (2026-12-15) 공개 주소의 데모 계정(`0000`)을 외부인이 사용 | 중 | 중 | 운영 기본 거부·명시적 허용, 사용 기한(기본 30일), 데모 역할(운영 정보 없음), 로그인 10/분·계정 잠금, 켜질 때 경고 로그 | 주소를 공개 문서에 적지 않기, 시연이 끝나면 `DEMO_ACCOUNTS=none`, 장기 운영이면 Google 계정 + IAP 검토 |
| (2026-12-15) 설정 파일 실수로 배포가 늦게 실패(`.env` 줄 끝 주석이 값·MySQL 비밀번호 두 곳·예시 JWT 키) | 중 | 중 | `.env.example` 정리, Compose 가 비밀번호·소켓을 한곳에서 맞춤, 운영 모드 예시 JWT 거부, 빌드 전 사전 점검(`compose.sh check`)·`deploy.sh doctor` | 팀원마다 리허설 1회, 새 설정 키는 '줄 끝 주석 금지' 리뷰 항목 |
| (2026-12-15 오후) 문서 명령을 그대로 붙여 넣어 엉뚱한 동작(`\|` 파이프 → 외부 snap 설치) | 중 | 중 | 실행 예시는 한 줄에 하나, `compose.sh help`, 문서 표기 테스트 | 새 문서는 리뷰 체크리스트로 확인 |
| (2026-12-15 오후) 운영 정보 탭이 0000 계정으로 열림 | 중 | 중 | D04 경고·켜질 때 오류 로그·`deploy.sh demo-accounts` ⚠, `ops-account` 로 강한 비밀번호 전용 계정 | Cloud Run 배포 전 `status` 의 '운영 탭 계정' 확인 |
| (2026-12-15 저녁) 윈도 Google Cloud SDK Shell(cmd)·PowerShell 에서 bash 명령 실행, WSL 에서 윈도용 gcloud 사용(매우 느림·멈춤) | 높음(윈도 PC) | 중 | 문서 첫머리 '어느 창에서' 표, `install-gcloud`, `deploy.sh` 가 실행 위치·gcloud 종류·입력 형식을 gcloud 전에 확인 | 팀원 첫 배포는 [GCP 첫 배포 체크리스트](templates/GCP_FIRST_DEPLOY_CHECKLIST.md)로 짝 작업 1회 |
| (2026-12-15 저녁) 데모 기간에 크레딧이 빨리 줄어듦(항상 켜진 Cloud Run·Cloud SQL·Memorystore) | 중 | 중 | 처음 배포 `demo` 프로필(0~3대), 발표 때만 `scale prod` | 결제 예산 알림(월 $50·50/90/100%), 시연이 끝나면 자원 정리(RUN_GUIDE §5.3) |
| (2026-12-16) 새 프로젝트에서 점검·준비 스크립트가 숨은 질문(API 를 켤까요?)으로 무출력 멈춤 | 높음(새 프로젝트) | 중 | `CLOUDSDK_CORE_DISABLE_PROMPTS=1`·`gq`(입력 닫음·60초)·`REQUIRED_APIS` 한 목록·`doctor` 5/8 API 단계, 입력을 연 채 도는 회귀 시험 | 새 gcloud 명령을 넣을 때 `REQUIRED_APIS` 대조 시험이 실패하면 API 를 목록에 추가 |
| (2026-12-16 오후) 기본 실행 계정이 바뀌어(2024년 Cloud Build 변경) 빌드가 권한 없이 실패하거나, 고치려고 기본 계정에 넓은 권한을 줌 | 중 | 중 | 빌드 전용 계정 `aidul-build`(자원 단위 권한 3개)·`doctor` 6/8 점검·새 권한 직후만 한 번 다시, 시험으로 편집자·기본 계정 권한 0번 확인 | CI 트리거를 만들 때 배포용 계정을 따로(아래 §6), 분기마다 IAM 권한 목록 점검 |
| (2026-12-16 저녁) 배포가 '앱이 켜지지 않음'으로 실패하는데 화면에는 포트 문장만 나와 원인을 몰라 같은 실수 반복(자리표시 키·메모리·마운트 권한) | 중 | 큼(시연 지연) | 외부 키는 값이 있을 때만 연결, 워커 수를 프로필로(demo 1·prod 2), 시작 CPU 부스트, 마운트 uid/gid, 실패하면 리비전 로그 + 원인 안내 자동, `logs` 명령, 예전 이미지면 `build 다시` 안내 | 실제 GCP 에서 `deploy` 성공 기록, HTTP 시작 확인(`/healthz`) 시험 뒤 켜기, prod 메모리(4 GiB) 실측 |
| (2026-12-17) 로컬은 되는데 운영 「연동 상태」 만 '사용 안 함·키 비어 있음'(설정이 `.env` 에만 있음) | 높음 | 중 | `deploy.sh keys`(허용 7개 키·표준 입력), `deploy` 가 `.env` 에만 있는 키를 알려 줌, Celery·MCP 설정을 배포가 넣음, 운영용 '고치는 방법' | 새 설정 추가 시 DoD '운영 설정' 칸, 배포 뒤 「연동 상태」 캡처를 주간 보고에 |
| (2026-12-17) 같은 컨테이너 Celery 워커가 메모리를 써 웹이 느려짐 | 낮음 | 중 | demo 3 GiB(측정 최고 1.66 GiB), 워커 낮은 우선순위·재시작 한도 | Cloud Monitoring 메모리 70% 알림, 넘으면 사이드카·워커 전용 서비스(ARCHITECTURE §4.6 표) |
| (2026-12-17 오후) 기관 Open API 가 운영 서버의 IP 를 막음(공유 IP 풀) | 높음 | 중 | `egress`(서울 고정 IP·Cloud NAT), 「연동 상태」 운영용 안내 | 막히는 기관은 [IP 등록 요청서](templates/OPENAPI_IP_ALLOWLIST_REQUEST.md), 「연동 상태」 캡처를 주간 보고에 |
| (2026-12-17 오후) 보이지 않는 글자(비밀값 끝 줄바꿈)로 두 구성 요소가 다른 값으로 판단 | 중 | 중 | setup `printf '%s'`, deploy 가 `API_KEYS` 정리, 「연동 상태」가 원인 표시 | 새 비밀값을 만드는 코드에 시험(끝 줄바꿈 없음) 필수 |
| (2026-12-18) 자동 작업이 '쉬는 조건'에 영원히 걸려 조용히 멈춤(작품 찾기 0회) — 화면에는 오류가 없음 | 중 | 중 | 기준을 기간형(최근 7일 새 글 40편)으로, 칸마다 '마지막 자동 확인'(쉼의 이유), 시간대 안에서 기록이 끊기면 △ | 주간 보고에 「웹크롤러」 하루·이번 달 검색 API 호출 수를 넣음(0 이 이틀 이어지면 조사) |
| (2026-12-18) 서버리스 Job 의 디스크가 실행마다 사라져 다음 실행이 파일을 못 찾음 | 높음(Job) | 중 | 작품 찾기 파일은 버킷, 대기열 사본은 수집 직전 DB 원본에서 | 새 Job 을 만들 때 점검표의 '실행 사이에 넘기는 것' 칸 |
| (2026-12-18 오후) 시험의 가짜가 운영보다 친절해 시험은 통과·운영은 실패(예약 경로 `/healthz` 200, 개발 의존성 전부 깐 환경) | 중 | 중 | 가짜를 운영처럼(예약 경로 404), 이미지 폴더 구성으로 계약 시험, 빌드 끝 자기 점검 · [차이 점검표](templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md) 하단 '가짜' 표 |
| (2026-12-18 오후) 안전장치(자동 되돌림)가 확인 도구 고장으로 '늘 되돌림'이 되어 문제를 숨김 | 낮음 | 중 | 바꾸기 전에 확인 도구부터 확인, 실패하면 HTTP 상태까지 출력, `doctor` 가 '준비됐지만 공유 풀'을 △ 로 |
| 팀원이 계정을 같이 써서 잠김·배포 뒤 로그인 불가를 늦게 발견 | 중 | 중 | 한 사람 한 계정(demo1~3), 배포·계정 변경 뒤 `verify-login` 자동, Cloud Build `verify-demo-login` 단계 | [배포 뒤 로그인 확인 기록](templates/DEPLOY_LOGIN_CHECK_TEMPLATE.md)을 배포마다 남김 |
| 자동 수집이 서비스 응답을 늦춤 | 낮음 | 중 | 새벽 시간대·별도 프로세스·낮은 우선순위·한 번에 2곳·실행당 9분 제한, 운영은 별도 Cloud Run Job(측정: 오류 0, 수집 중 몇 초만 지연 +20%) | 수집처가 늘면 `CRAWL_SOURCES_PER_RUN`·시간대 조정 |
| 자동 발견이 보호 중인 작품을 대기열에 올림 | 낮음 | 큼 | LLM 답은 후보일 뿐, 사망 연도는 Wikidata·Gutendex 로 확인하고 코드가 판정(모르면 제외), 근거를 `crawl_works.evidence` 에 남김, 후보는 사람 검토 전 서비스에 안 나감 | 주 1회 자동 발견 작품 검토표, 실제 첫 실행 결과로 기본 목록·프롬프트 보정 |
| 웹 검색 출처가 2차 출처·지어낸 주소 | 중 | 큼 | 검색 인용에 없는 URL 은 버림, 승인 도메인만 수집, 원출처 점수 40 미만 제외, Wikiquote 잘못된 인용 확인 | 승인 대기 매일 처리, 월 1회 제외 사유(`url_unverified`·`not_original`) 검토 |
| 권리가 살아 있는 글을 서비스에 노출 | 낮음 | 매우 큼 | '확인 필요'는 최소 수집·게시판 '서비스 금지'·`servable=0`, 출처 표시만으로 허용되지 않음(제안서) | 출처 이용 확인 기록 없이는 `build_quote_dataset` 에 넣지 않음 |
| 상담글·개인정보 수집 | 낮음 | 매우 큼 | 차단 목록(지식인·카페·커뮤니티)·상담 주소 차단, 주민번호·전화·학급 패턴과 게시판 표지 검사, 남은 개인정보는 가림 | 사고 대응 §4.5, 패턴은 웹 가드와 같게 유지(테스트로 확인) |
| 확인 API 일시 장애로 작품이 오래 묶임 | 중 | 낮음 | 일시 장애는 30분 뒤 재확인, Gutendex 연속 실패 시 건너뜀, Wikidata 읽기에 maxlag 안 붙임(12-09 로그) | 대시보드 '확인 API 일시 장애' 추이 확인 |
| 수집처 차단·구조 변경 | 중 | 중 | robots 준수·3초 간격·하룻밤 1회, 실패 소스는 30분→1시간→2시간 재시도, `crawl_source_state.last_error` | 일일 점검표로 연속 실패 소스 확인 → 수집처 추가 요청서로 교체 |
| (2026-12-23) 어린이 목소리를 동의·보관 설정 없이 보냄 | 중 | 매우 큼 | 저장 안 함·화면 고지·`VOICE_FEATURES` 로 화면별 스위치 | 실제 아이가 쓰기 전 ZDR 승인 + 보호자 동의([점검표](templates/VOICE_LAUNCH_CHECKLIST.md) 3단계) |
| (2026-12-23) 받아쓰기가 아이 말을 잘못 들음 | 높음 | 중 | 칸에서 고치고 버튼으로 보냄, "맞았어"는 버튼을 알려 주기만 | [현장 기록지](templates/VOICE_FIELD_TEST_SHEET.md)로 나이대별 측정 → 힌트 낱말·지연 설정 조정 |
| (2026-12-23) 음성 모델이 화면과 다른 말을 함 | 중 | 큼 | 소리보다 먼저 비교해 막음, 한 번 더 → 글만 | `voice_report.py` 의 mismatch 5% 초과 시 지시문 수정 |
| (2026-12-23) 음성 비용 급증 | 낮음 | 중 | 하루 상한 300분·120분(다 써도 약 $8) | OpenAI 월 예산 알림, 주 1회 `voice_report.py` |
| (2026-12-23) 유행어가 낡아 어색해짐 | 높음 | 낮음 | 문장마다 2개까지, 한물간 말 목록으로 차단 | 분기마다 [선호 기록지](templates/TONE_PREFERENCE_TEST_SHEET.md)로 목록 갱신 |

## 6. 남은 일(사람이 해야 하는 것)

| 일 | 담당 | 완료 기준 |
|---|---|---|
| 문구 35~85개 추가 수집·검토 | 콘텐츠 검토자 | 100~150개, 주제별 15+ |
| 시드 65개 원문·번역 검수 | 콘텐츠 검토자 | `human_reviewed`, 원문 대조 verified |
| 권리 확인 | 법무 | 서면 확인 |
| OpenAI·Kanana 연결 후 재평가 | 리더 | holdout ≥ 0.70 |
| Open API 활용신청·상세기능 경로 | 리더 | 18종 모두 「연동 상태」 '응답'(12·13 은 서비스 종료 → 생활법령검색조회 기능 주소로 대체) |
| GCP 스테이징 배포·E2E | 리더 | 12/12 |
| 실제 아동 그림 사용성 평가(저장 없이) | 리더 + 보호자 | 동의서, 30장 |
| (2026-12-14) 실제 그림 10장 GPT API 대화 테스트 | 리더 | `evaluation.drawing_dialogue.run --engine openai --judge --repeat 3` 결과를 [GPT 테스트 보고서](templates/DRAWING_GPT_TEST_REPORT_TEMPLATE.md)에 정리, 6가지 기준 심판 평균 4 이상, 사람 검수 2명 |
| 그림 대화 보호자 동의 문구 법률 검토 | 리더 + 법무 | [동의 문구 초안](templates/DRAWING_CONSENT_TEMPLATE.md) 확정, 처리방침 반영 |
| (2026-12-15) 내 PC 리허설 | 리더 → 팀원 | `compose.sh fix → up` 오류 0·4계정 ○, [배포 전 리허설 기록](templates/PRE_DEPLOY_REHEARSAL_TEMPLATE.md) |
| (2026-12-15) 스테이징에서 팀원 데모 계정 확인 | 리더 | `deploy.sh demo-accounts` → `verify-login` 4/4 ○, 팀원 3명이 각자 계정으로 로그인([팀원 데모 계정 안내](templates/TEAM_ACCOUNT_HANDOVER_TEMPLATE.md)) |
| (2026-12-15 저녁) Ubuntu 에서 GCP 첫 배포 | 리더 | [GCP 첫 배포 체크리스트](templates/GCP_FIRST_DEPLOY_CHECKLIST.md) 모든 칸 ○, `doctor` 오류 0, `verify-login` 4/4 ○, 결제 예산 알림 설정 |
| (2026-12-16 오후) 첫 `build` 성공 확인 | 리더 | `build` → `빌드 계정 aidul-build … 확인` · `다음: deploy`, 콘솔 → Cloud Build → 기록에서 빌드 계정이 `aidul-build` 인지 확인([GCP 첫 배포 체크리스트](templates/GCP_FIRST_DEPLOY_CHECKLIST.md) 11) |
| (2026-12-16 저녁) 새 이미지로 `build` → `deploy` 성공 확인 | 리더 | `.last_image` 둘째 줄 `start-contract=2` · `deploy` 화면 `배포 프로필 demo: …워커 1개`·`외부 키: … 없음`(키를 안 넣었다면) · `/healthz` ○ · `demo-accounts` ○ 4개. 실패하면 화면의 '원인 안내'를 [사고 보고](incidents/2026-12-16_deploy_container_failed_to_start.md)에 덧붙임 |
| prod 프로필 실측(발표 전) | 리더 | `PROFILE=prod ./deploy/gcp/deploy.sh scale` 뒤 콘솔 → Cloud Run → 측정항목의 메모리 사용률 50% 안팎, 끝나면 `PROFILE=demo … scale` |
| CI(Cloud Build 트리거)용 배포 계정 | 리더 | 트리거를 만들 때 `--service-account` 로 별도 계정(예: `aidul-ci`: 빌드 계정 권한 + `run.developer` + `aidul-run` 에 대한 `iam.serviceAccountUser` + 데모 시크릿 `secretAccessor`). `cloudbuild.yaml` 은 이미 `logging: CLOUD_LOGGING_ONLY` 라 사용자 지정 계정 조건을 만족. 첫 트리거 실행 기록이 성공 |
| Cloud Build 서비스 계정에 데모 시크릿 읽기 권한 | 리더 | `gcloud secrets add-iam-policy-binding aidul-demo-accounts --member=serviceAccount:<Cloud Build SA> --role=roles/secretmanager.secretAccessor` → 빌드 기록의 `verify-demo-login` 성공 |
| 시연 종료 후 데모 계정 회수 | 리더 | `DEMO_ACCOUNTS=none` 배포, `verify-login` 전부 ×, 안내 문서에 회수일 기록 |
| 웹크롤러 Cloud Run Job 스테이징 확인 | 리더 | (12-17) `deploy.sh crawler` 끝에 `지금 한 번 실행` 성공 → 「연동 상태」 웹크롤러 ○(마지막 수집·BeautifulSoup4 줄), 하룻밤 `crawl_runs` 에 수집·원문 대조 기록, 「웹크롤러」 탭 게시판에 글 |
| (2026-12-17) 운영 「연동 상태」 6줄 해소 | 리더 | `keys` → `build` → `deploy` → `crawler` 뒤 ops 로그인 → 연동 점검하기: Celery ○(워커 1개 이상)·MCP ○(도구 12개·왕복)·웹크롤러 ○·생활법령·국립중앙도서관·열린국회정보 '응답' 또는 사유가 키가 아닌 것(활용신청 등). 결과를 [사고 보고](incidents/2026-12-17_integration_check_cloud_run.md) '검증' 칸에 |
| (2026-12-17 오후) 운영 MCP·공공 Open API 13개 해소 | 리더 | `deploy` → `egress` 뒤 ops 로그인 → 연동 점검하기: MCP ○(도구 12개·왕복), 공공데이터포털·KOSIS·생활법령·열린국회정보 '응답'. 결과를 [사고 보고](incidents/2026-12-17_pm_mcp_key_newline_and_egress.md) '검증' 칸에 |
| (2026-12-17 오후) 고정 IP 로도 막히는 기관 IP 등록 요청 | 리더 | 기관마다 [IP 등록 요청서](templates/OPENAPI_IP_ALLOWLIST_REQUEST.md) 접수·회신 기록, 회신 뒤 「연동 상태」 '응답' |
| (2026-12-17 오후) 예전 커넥터 정리 | 리더 | 고정 IP 로 1주 문제없으면 `egress-cleanup` → `doctor` 에 예전 커넥터 ℹ 줄이 사라짐 |
| (2026-12-18) 운영 작품 찾기 첫 실행 확인 | 리더 | `build` → `deploy` → `crawler` 뒤 「웹크롤러」 하루 검색 API 호출 > 0, 대기열 → 오늘 밤 수집, 「연동 상태」 '마지막 자동 확인' ○. 결과를 [사고 보고](incidents/2026-12-18_crawler_discovery_starved.md) '검증' 칸에 |
| (2026-12-18 오후) 운영 공공 Open API·작품 찾기 해소 확인 | 리더 | `build` → `deploy` → `egress`(0/6 ○ → 6/6 → `/health … store=mysql`) → `crawler`(빌드 끝 `○ 수집 이미지 점검 통과`) 뒤 「연동 상태」 4개 키 줄 '응답'·웹크롤러 ○, 「웹크롤러」 하루 검색 API > 0. 결과를 [사고 보고](incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) '검증' 칸에 |
| (2026-12-18 오후) 오류 클래스를 웹 프레임워크와 분리(수집 이미지에서 FastAPI 빼기) | 리더 | 공용 Open API 모듈 정리 때 — `ServiceError` 를 프레임워크 없는 모듈로 옮기고 `app.core.errors` 는 다시 내보내기만. 끝나면 `requirements-crawler.txt` 에서 fastapi·slowapi 를 빼고 계약 시험·빌드 점검으로 확인 |
| (2026-12-18 오후) MCP `health` 도구가 운영 주소를 가리킬 때 `/health` 사용 | 리더 | Claude Desktop 이 운영 주소를 쓸 때만 해당(지금 「연동 상태」 MCP 점검은 컨테이너 안 127.0.0.1 이라 정상) — MCP 기능 변경이라 MCP 작업 때 |
| (2026-12-18) 위키문헌 시집 3쪽·도덕경 '문장 0' 수집처 정리 | 리더 + 콘텐츠 검토자 | (12-24) 코드에서 정리 끝 — 배포 다음 날 「웹크롤러」에서 네 작품 문장 수 > 0 확인만 남음 |
| 실제 수집처 첫 자동 수집 확인 | 리더 + 콘텐츠 검토자 | 7곳 모두 `last_status=ok`(아니면 URL 수정), 후보 검토 시작 |
| Open API 14~18 키 발급·활용신청 | 리더 | `NL_CERT_KEY`·`ASSEMBLY_API_KEY` 입력, 외교부 연설문 활용신청 승인 → 「연동 상태」 다시 점검하기에서 14~18 '응답' |
| 승인 도메인 목록 첫 검토 | 리더 + 법무 | `domains.yaml` 승인 6곳의 이용약관·공공누리 유형 확인 기록, 첫 주 승인 대기 처리 |
| '확인 필요' 출처 이용 확인 절차 합의 | 리더 + 법무 + 콘텐츠 검토자 | 출처 이용 확인 기록 양식 승인, 첫 5건 처리 |
| 자동 발견 실제 API 첫 실행 확인 | 리더 | OpenAI 키로 1회 실행 → 「웹크롤러」 탭 실패 사유 확인, `rights_unverified`·`not_found` 가 많으면 기본 목록·프롬프트 보정 |
| (2026-12-20) 05:50 까지 수집 확인 | 리더 | `build` → `deploy` → `crawler` 다음 날 「웹크롤러」 수집 시각이 01:30 뒤에도 이어지고(찾기 3번), `crawl_runs` 에 `curate` 가 보임 — [수집 문장 선별 점검표](templates/DATA_USAGE_CHECK_TEMPLATE.md) |
| (2026-12-20) 첫 주 수집 문장 검토 | 콘텐츠 검토자(리더가 지정) | `python -m crawler.curate export --stage promoted` → [검토 시트](templates/CURATION_REVIEW_SHEET.md) 20건 이상 승인·제외, `CURATION_MIN_SCORE` 조정 여부 기록 |
| (2026-12-20) 수집 문장 서비스 범위 결정 | 리더 + 법무 + 대표 | **(12-24) 기본값을 reviewed(사람 승인만)로 정함** — E2E 3차 N-03. screened 로 되돌리려면 회의에서 다시 결정 |
| (2026-12-20) 영어 수집 문장 활용 여부 | 리더 + 콘텐츠 검토자 | 구텐베르크 영어 원문은 '번역 필요'로 빠짐 — 번역·검수 절차(자체 번역 표시) 도입 여부 결정 |
| (2026-12-23) 실제 키로 음성 확인 | 리더 | `python -m evaluation.voice_eval` 다섯 문장 성공 → [E2E 4차 점검표](templates/E2E_ROUND4_VOICE_CHECKLIST.md) |
| (2026-12-23) 실제 GPT 로 말투 확인 | 리더 | `python -m evaluation.tone_eval` 의 `tone_rule_pass_rate` ≥ 0.95, `fallback_rate` ≤ 0.1 |
| (2026-12-23) OpenAI '보관 안 함'(ZDR) 신청 | 회사 OpenAI 관리자 | 승인 메일. 승인 전 운영은 `VOICE_FEATURES=quote` |
| (2026-12-23) 음성 동의·처리방침 | 리더 + 법무 | [동의 문구](templates/DRAWING_CONSENT_TEMPLATE.md)의 목소리 항목 확정 |
| **(2026-12-24) 위기 2차 그물 측정** | 리더 | `python -m evaluation.crisis_eval` — `missed` 빈 목록 · `false_alarm` ≤ 0.05. **통과 전에는 학생에게 공개하지 않음** |
| **(2026-12-24) 위기 표현 전문가 검토** | 리더 + 상담 전문가 | [검토 시트](templates/CRISIS_EXPRESSION_REVIEW_SHEET.md) 서명 |
| (2026-12-24) 수집 문장 검토·승인 | 콘텐츠 검토자 | 「웹크롤러」 '사람 검토 대기' 0. 끝나면 추천 문장이 65개에서 늘어남 |
| (2026-12-24) 추천 속도 다시 측정 | 리더 | 40건 이상 p95 ≤ 3초. 빠른 처리(요금 2배)를 계속 쓸지 결정 |
| (2026-12-24) 원문 대조 결과 확인 | 리더 | 배포 다음 날 「연동 상태」 웹크롤러 ○ 또는 확인할 문구 번호 기록 |

## 7. 문서 양식

| 양식 | 언제 |
|---|---|
| [ADR](templates/ADR_TEMPLATE.md) | 기술 선택·구조 변경 |
| [주간 보고](templates/WEEKLY_REPORT_TEMPLATE.md) | 매주 금요일 |
| [테스트 보고서](templates/TEST_REPORT_TEMPLATE.md) | 릴리스마다 |
| [사고 보고](templates/INCIDENT_REPORT_TEMPLATE.md) | 사고 발생 시 |
| [코드 리뷰 체크리스트](templates/CODE_REVIEW_CHECKLIST.md) | PR 마다 |
| [출시 체크리스트](templates/RELEASE_CHECKLIST.md) | 출시 전 |
| [라벨 검토 시트](templates/LABEL_REVIEW_SHEET.csv) | 문구 검토 |
| [자동 수집 일일 점검표](templates/CRAWL_DAILY_CHECK_TEMPLATE.md) | 매일 아침(또는 자동 수집 △·× 때) |
| [수집처 추가 요청서](templates/CRAWL_SOURCE_REQUEST_TEMPLATE.md) | `sources.yaml` 에 수집처를 넣기 전 |
| [자동 발견 작품 검토표](templates/CRAWL_DISCOVERY_REVIEW_TEMPLATE.md) | 매주(자동 발견이 대기열에 올린 작품·제외 사유 확인) |
| [도메인 승인 기록](templates/CRAWL_DOMAIN_APPROVAL_TEMPLATE.md) | 승인 대기 도메인을 승인·차단할 때 |
| [출처 이용 확인 기록](templates/SOURCE_USAGE_REVIEW_TEMPLATE.md) | '확인 필요' 출처의 문장을 서비스에 쓰기 전 |
| [공공 데이터 소스 검토서](templates/PUBLIC_DATA_SOURCE_REVIEW_TEMPLATE.md) | Open API 를 새로 붙이거나 학생 화면 '참고'에 쓰기 전(아동 안전·저장 정책) |
| [공공 데이터 일일 점검](templates/PUBLIC_DATA_DAILY_CHECK_TEMPLATE.md) | 매일 아침 「공공 데이터」 탭(실패 사유·상한·중복) |
| [그림 GPT API 테스트 보고서](templates/DRAWING_GPT_TEST_REPORT_TEMPLATE.md) | 그림 대화 프롬프트·검증 노드·모델·이미지 detail 을 바꿀 때(실제 그림 10장, 테스트 목적으로만) |
| [그림 대화 사람 검수표](templates/DRAWING_HUMAN_REVIEW_SHEET.csv) | GPT 테스트 뒤 2명이 6가지 기준 1~5점(실제 시트는 평가 스크립트가 만듦) |
| [보호자 동의 문구 초안](templates/DRAWING_CONSENT_TEMPLATE.md) | 운영 전 법률 검토·처리방침 반영 |
| [배포 전 리허설 기록](templates/PRE_DEPLOY_REHEARSAL_TEMPLATE.md) | Cloud Run 에 올리기 전, 내 PC Docker Compose(운영 모드)로 점검·로그인 확인한 결과(2026-12-15) |
| [GCP 첫 배포 체크리스트](templates/GCP_FIRST_DEPLOY_CHECKLIST.md) | 윈도 PC 에서 처음 Cloud Run 에 올릴 때(어느 창·gcloud 설치·로그인·프로젝트 ID·프로필·예산·계정 확인, 2026-12-15 저녁) |
| [사고 보고 예시 — 2026-12-15 GCP 명령을 윈도 cmd 에서 실행](incidents/2026-12-15_gcp_windows_shell.md) | 실행 환경 문제로 배포가 막혔을 때 원인·다음 함정·재발 방지 쓰는 법 |
| [사고 보고 예시 — 2026-12-16 doctor 가 숨은 질문으로 멈춤](incidents/2026-12-16_doctor_hidden_prompt.md) | 화면에 오류가 없는데 멈췄을 때 '무엇을 기다리는가'를 찾는 법(재현·소스 확인·회귀 시험) |
| [사고 보고 예시 — 2026-12-16 오후 build 가 기본 계정으로 돌아 403](incidents/2026-12-16_build_default_service_account.md) | 오류 메시지의 '누가(이메일)'를 읽어 실행 주체 문제를 찾고, 권한을 넓히지 않고 전용 계정으로 고치는 법 |
| [사고 보고 예시 — 2026-12-17 오후 MCP 키 끝 줄바꿈·공공 Open API 시간 초과](incidents/2026-12-17_pm_mcp_key_newline_and_egress.md) | 같은 서버에서 '되는 곳·안 되는 곳'을 나란히 놓고 원인을 좁히는 법, 보이지 않는 글자 찾기 |
| [사고 보고 예시 — 2026-12-18 작품 찾기가 밤새 쉼(기아 상태)](incidents/2026-12-18_crawler_discovery_starved.md) | '오류가 없는데 일을 안 함'일 때 화면 숫자(0)로 '실패'와 '미실행'을 가르고, 같은 밤을 재현해 조건을 찾는 법 |
| [내 PC ↔ Cloud Run 차이 점검표](templates/CLOUD_RUN_DIFFERENCES_CHECKLIST.md) | (2026-12-18 오후) 설정·비밀값·파일·URL 경로·외부 연결·라이브러리를 더하는 PR, 첫 배포 전 — 12-15~12-18 사고 9건을 14줄로 |
| [사고 보고 예시 — 2026-12-18 오후 egress 늘 되돌림·수집 이미지 라이브러리](incidents/2026-12-18_pm_egress_healthz_and_crawler_image.md) | 안전장치가 문제를 숨길 때(늘 되돌림), 시험의 가짜가 운영과 다를 때 원인을 찾는 법 |
| [자동 작업 설계 점검표](templates/SCHEDULED_JOB_DESIGN_CHECKLIST.md) | 스케줄러·Cloud Run Job·배치를 새로 만들거나 조건을 바꿀 때(쉬는 조건·기록·실행 사이 파일·시간 예산) |
| ['고른 이유' 말투 청소년 선호 테스트 기록지](templates/TONE_PREFERENCE_TEST_SHEET.md) | (2026-12-22) 말투 규칙·예시를 바꾸기 전·후, 실제 청소년 반응과 내부 의견을 따로 기록 |
| [음성 출시 점검표](templates/VOICE_LAUNCH_CHECKLIST.md) | (2026-12-23) 음성을 새 환경에 켜기 전 — 시연 → 청소년 → 실제 아이 3단계 |
| [음성 현장 시험 기록지](templates/VOICE_FIELD_TEST_SHEET.md) | (2026-12-23) 실제 사용자의 말을 나이대별로 얼마나 알아듣는지 |
| [E2E 4차 점검표 — 음성·말투](templates/E2E_ROUND4_VOICE_CHECKLIST.md) | (2026-12-23) 배포 뒤 CASE 를 실제 마이크로 확인 |
| [원문 대조 사람 확인 시트](templates/SOURCE_CHECK_SHEET.md) | (2026-12-22) 「연동 상태」 원문 대조가 '주의'일 때 — 불일치·확인 못 함·출처 주소 없음 문구 확인 |
| [E2E 3차 점검표](templates/E2E_ROUND3_CHECKLIST.md) | (2026-12-22) 2차 실패 항목 재확인 + 말투 + 기본 동작 회귀
| [기관 Open API IP 등록 요청서](templates/OPENAPI_IP_ALLOWLIST_REQUEST.md) | 고정 IP 로도 특정 기관 Open API 만 시간 초과일 때 |
| [사고 보고 예시 — 2026-12-17 운영 「연동 상태」 6줄 '사용 안 함·문제 있음'](incidents/2026-12-17_integration_check_cloud_run.md) | 로컬은 되는데 운영만 안 될 때 '설정이 어디서 오는가'를 따라가는 법 |
| [사고 보고 예시 — 2026-12-15 Compose 기동 실패](incidents/2026-12-15_compose_mysql_socket.md) | 설정 문제로 배포가 실패했을 때 원인·재현·재발 방지 쓰는 법 |
| [팀원 데모 계정 안내](templates/TEAM_ACCOUNT_HANDOVER_TEMPLATE.md) | 팀원에게 주소·아이디를 알릴 때(비밀번호는 따로), 회수할 때 |
| [배포 뒤 로그인 확인 기록](templates/DEPLOY_LOGIN_CHECK_TEMPLATE.md) | `deploy`·`demo-accounts`·`demo-expiry` 를 한 뒤마다 |
| [수집 문장 검토 시트](templates/CURATION_REVIEW_SHEET.md) | (2026-12-20) 매주 — AI 1차 선별로 추천 후보에 오른 문장을 사람이 승인·제외할 때 |
| [수집 데이터 활용 점검표](templates/DATA_USAGE_CHECK_TEMPLATE.md) | (2026-12-20) 매일 아침 — 밤 칸 사용(찾기·수집·대조·선별)·추천 후보 수·결과 없음 주제·두 게시판 '데이터 활용' |

## 8. 새 팀원 30분 온보딩

1. [실행 가이드](RUN_GUIDE.md) §1 로 로컬 실행(5분).
2. 화면에서 예시 상황 5개와 예시 그림 3장을 직접 해 보기(10분).
3. [아키텍처](ARCHITECTURE.md) §2 그래프 그림을 보며 `app/graphs/quote_graph.py` 읽기(10분).
4. `pytest -q` 와 `python -m evaluation.run_eval --suite quotes` 실행, 숫자 읽는 법 확인(5분).

## 9. 2026-12-20 리더 메모 — 무엇을 왜 바꿨고, 내일 무엇을 확인하나

**한 줄 요약**: 밤 36칸 중 26칸이 놀던 것을 '찾기 예산 + 남는 칸은 문장 선별'로 채우고, 모은 문장이 처음으로 '오늘의 문장' 답이 되며, 두 게시판이 같은 이름으로 '어디에 쓰였는지'를 보여 줍니다.

| 요청 | 결정 | 근거(사실) |
|---|---|---|
| 1. 01:20~01:30 에 멈춤 | 하룻밤 예산 정책(3번·0쪽 30분 백오프) + 빈 칸 선별 | 원인은 '성공하면 20시간 쉼'. 제안 조건 '문장 500건 미만'은 이미 19,778건이라 영원히 거짓 → 그대로 넣으면 한 번도 안 찾음 |
| 2. 게시판 칸 통일 | 같은 뜻 = 같은 이름(`title`·`collected_at`·`usage_type`) | 서비스 이름을 `source_type` 으로 부르면 웹크롤러의 `source_type`(문학·연설)과 뜻이 섞임 |
| 3. 수집 데이터 활용 | 밤에 규칙 → LLM-as-a-Judge → 추천 후보(원문 그대로, 사람 검토 전 표시) | 제안서 '실시간 생성 제외·최종 목록은 사람 검토'를 지키는 유일한 방법 |
| 4. error.png | 맥락 규칙 보강 + 다시 보기 + 결과 없음 주제를 밤 찾기에 | 요청 시점 웹 검색은 지연·비용·오인용·개인정보 위험 |
| 5. 다이어그램·ERD·패턴 | ARCHITECTURE §7 · ERD 표 3개 · DESIGN D31~D33 | 바꿔 끼울 곳 3개에만 전략(정책·판정·후보 묶음) |
| 6. 범위 | 「연동 상태」는 이름표 2줄('curate' → '후보 문장 선별')만 | 새 작업이 '원문 대조'로 잘못 보이는 것을 막는 최소 변경 |

**내일(12-21) 회의에서 정할 것**: ① 수집 문장 서비스 범위(screened / reviewed) ② 주 1회 검토 담당자 ③ 영어 문장 번역 절차 여부.
**아침 확인 3가지**: 「웹크롤러」 수집 시각이 01:30 뒤에도 있는지 · 현황 줄 '오늘의 문장 추천 후보' > 0 · 「연동 상태」 마지막 자동 확인이 '후보 문장 선별'(쉼 아님).

## 10. 2026-12-22 리더 메모 — MZ 말투 요청과 E2E 2차 조치

**한 줄 요약**: 문장 원문은 한 글자도 바꾸지 않고, AI 가 쓰는 '고른 이유'만 가벼운 고민에서는 발랄(MZ)·무거운 맥락에서는 차분하게 — 그리고 E2E 2차에서 실제 사용자 눈에 보인 결함 14건을 원인부터 고쳤습니다.

| 요청 | 결정 | 근거(사실) |
|---|---|---|
| 1. 추천 문구를 MZ 스타일로 | 원문 대신 '고른 이유'의 말투만(D34). 빨간 박스 화면(외모 놀림)은 차분 | 제안서 §1 원문 수정 금지·AI 문장을 인용문처럼 표시 금지. 같은 GPT 호출 한 번(추가 지연 0). temperature 는 gpt-6-luna 에서 reasoning effort none 이 아니면 거절 |
| 2. E2E 2차 결함 | 보고서 원인을 코드로 다시 확인 → 다른 곳 4건(F-04·F-09·/health·W-11)은 방법을 바꿈 | F-09 object-fit 은 이미 있음, F-04 는 이미 2번 시도, /health 두 값은 배포 확인이 씀, W-11 은 422 가 먼저 |
| 3. 설계 문서 | ARCHITECTURE §2·§3.1 고침 + §8 새로, DESIGN D34~D37, ERD '변경 없음' 표 | 새 서비스·새 표 없음 → 다시 그리지 않고 바뀐 곳만 |
| 4. 범위 | 「연동 상태」·「웹크롤러」·「공공 데이터」는 보고서에 나온 줄만(원문 대조 줄, 문장 0개 표시, 받은 항목 줄, 검색 결과 없음 문구) | 다른 기능은 손대지 않음 |

**배포 전 확인**: 로컬 pytest·vitest 통과 → `scripts/diagnose_openapi_timeouts.py`(F-06 결정) → 배포 한 번.
**배포 다음 날 아침 확인 3가지**: 「연동 상태」 원문 대조 '일치율 n/41' · 「웹크롤러」 세 시집 문장 수 > 0 · 오늘의 문장 화면 끝 '고른 이유 말투'.
**이번 주에 정할 것**: ① 청소년 선호 테스트 일정·대상([기록지](templates/TONE_PREFERENCE_TEST_SHEET.md)) ② 원문 대조 남은 불일치 확인 담당([시트](templates/SOURCE_CHECK_SHEET.md)) ③ 'AI 한마디' 칸(원문 아님 표시)을 제안서 범위로 볼지 멘토 확인.

## 11. 2026-12-23 리더 메모 — 말투 개정과 음성 모드

**한 줄 요약**: '고른 이유'는 텐션 높은 또래 친구 말투가 기본이 되었고, 두 탭에서 말로 적고 AI 목소리로 들을 수 있습니다. 인용문은 여전히 원문 그대로이고 소리로 읽지 않습니다.

| 요청 | 결정 | 근거(사실) |
|---|---|---|
| 1. 텐션 높은 친구 말투 | 요청대로 기본을 발랄로. 놀림·상실·가족 갈등 같은 이야기만 같은 친구가 텐션을 낮춤(D38) | 존댓말이 섞이던 원인은 차분의 범위가 너무 넓었던 것. 골든셋 24건에서 발랄 9 → 14건, 고른 문장은 36건 모두 같음 |
| 2. 받아쓰기·음성 모드 | 요청한 두 모델 그대로, 연결은 우리 서버가 중계(D39) | 기존 TTS 모델은 2027-01-06 종료 예정이라 모델 선택이 맞음. 대화 모델이라 화면과 같은 말인지 검사를 더함(D40) |
| 2-1. "텍스트도 같이?"(팀 채팅) | 예. 말은 칸에 글로 적히고 보내기 전에 고칠 수 있음(D41) | 아이 말은 잘못 들을 수 있음. 심유빈님(STT 뒤에는 텍스트), 방지형님(TTS 필요) 의견을 모두 만족 |
| 3. 설계 문서 | '어디부터 보나' 지도(ARCHITECTURE §0), 음성 그림 4개(§9), ERD 표 묶음 지도, 패턴 고르는 표 | 문서가 1,500줄이라 새로 그리기보다 찾아가는 길이 필요했음 |
| 4. 범위 | 「연동 상태」·「웹크롤러」·「공공 데이터」·배포 스크립트·Celery·MCP 는 손대지 않음 | 새 표 하나, 새 환경 변수는 모두 선택 |

**배포 전에**: 로컬 시험 → `voice_eval` → 배포.
**회의에서 정할 것**: ① 실제 아이에게 그림 놀이 음성을 언제 켤지(ZDR·동의) ② AI 목소리(marin·cedar) 청취 투표 ③ 유행어 목록을 분기마다 고칠 담당자.

## 12. 2026-12-24 리더 메모 — E2E 3차 조치

**한 줄 요약**: 새 기능 없이 결함과 속도만 고쳤습니다. 「연동 상태」의 '확인 필요'는 배포 문제가 아니라, 로봇 접속을 막는 사이트에서 원문을 찾던 문제였습니다.

| 요청 | 결정 | 근거(사실) |
|---|---|---|
| 1. '확인 필요' | 경고 기준은 그대로, 물어보는 곳을 위키문헌으로(D46) | 불일치 22 중 21건이 같은 사이트. 그 사이트는 자동 접속을 금지함 |
| 1-1. egress-cleanup 오류 | 확인하지 못하면 지우지 않게 고치고, 오류마다 다음 할 일을 안내(D47) | 오류 문구를 받지 못해 원인은 미확정. 코드에서 '조회 실패 = 안 쓴다'로 보는 위험을 찾음 |
| 2. 위기 표현 | 규칙 + 같은 AI 호출 안의 위험 신호(D43) | 규칙을 늘려도 처음 보는 표현 20개 중 3개만 잡음 |
| 2-1. 사람 검토 전 문장 | 승인한 문장만 서비스(D45) | 추천의 38%가 사람이 읽지 않은 문장이었음 |
| 2-2. 추천 속도 | 목표 3초는 그대로, AI 호출을 한 번으로(D44) | 가장 느린 길은 AI 를 두 번 부르는 경우 |
| 3. 설계 문서 | ARCHITECTURE §10, ERD '변경 없음' 표, DESIGN D43~D47 | 새 서비스·새 표가 없어 바뀐 흐름만 그림 |

**공개 전에 꼭**: `python -m evaluation.crisis_eval`(실제 키) → [E2E 4차 점검표](templates/E2E_ROUND4_CHECKLIST.md) §1 5/5.

**이번 주에 정할 것**

| 결정 | 선택지 | 제안 |
|---|---|---|
| 추천할 문장이 136 → 65개로 줄어듦 | ① 71개를 검토해 다시 늘림 ② 예전처럼 검토 전 문장도 내보냄 | ①. 71개면 한 사람이 반나절쯤 걸릴 일로 봄(한 문장 3분 가정) |
| 빠른 처리(이 호출만 요금 2배) | 켬 / 끔 | 켜고 40건 잰 뒤, p95 차이가 0.5초보다 작으면 끔 |
| 위기 표현 검토자 | 사내 / 외부 상담 전문가 | 외부 한 번, 그다음 분기마다 |

> 위 '반나절'은 어림입니다. 첫 10개를 검토해 보고 다시 잡으세요.
