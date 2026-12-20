# 수집 데이터 활용 일일 점검 — YYYY-MM-DD(지난밤 00:00~06:00)

> 매일 아침 5분. 「웹크롤러」·「공공 데이터」 탭과 아래 SQL(읽기만)로 채웁니다. 근거: docs/CRAWLER_AUTOMATION.md §18

| 항목 | 내용 |
|---|---|
| 점검자 · 시각 | |
| 환경 | 로컬 PC / 스테이징 / 운영(Cloud Run Job) |

## 1. 지난밤 36칸을 어떻게 썼나

```sql
SELECT task, status, COUNT(*) AS n FROM crawl_runs
WHERE started_at_utc >= UTC_TIMESTAMP() - INTERVAL 12 HOUR GROUP BY task, status;
```

| 지표 | 값 | 기준 |
|---|---|---|
| 작품 찾기(discover) 횟수 | | 1~3(`CRAWL_DISCOVERY_PER_NIGHT`). 0 이면 「연동 상태」 '마지막 자동 확인'의 쉼 이유 |
| 수집(crawl) 칸 | | 찾기에서 올린 쪽 수 ÷ 2 안팎 |
| 원문 대조(verify) | | 1 |
| 후보 문장 선별(curate) 칸 | | 남는 칸(0 이면 선별할 문장이 없거나 꺼짐) |
| 마지막 수집 시각(「웹크롤러」 수집한 글) | | 01:30 이후에도 있음(예전 문제: 01:20~01:30 에서 멈춤) |

## 2. 모은 문장이 서비스에 쓰였나

```sql
SELECT stage, COUNT(*) AS n FROM candidate_reviews GROUP BY stage;
SELECT usage_type, target_kind, COUNT(*) AS targets, SUM(use_count) AS uses FROM data_usage GROUP BY usage_type, target_kind;
```

| 지표 | 어제 | 오늘 | 기준 |
|---|---|---|---|
| 「웹크롤러」 현황 줄 '오늘의 문장 추천 후보' | | | 늘거나 같음, 300(상한) 넘지 않음 |
| 선별 전 문장(현황 줄 아래 작은 글씨) | | | 줄어듦 |
| '오늘의 문장 - AI 답변'으로 쓰인 글 수 | | | 0 보다 큼(사용자가 있을 때) |
| OpenAI 후보 문장 선별 호출 실패(「웹크롤러」 하루 장부) | | | 0. 실패면 사유(요청 제한·시간 초과) |

## 3. 결과 없음 — 어떤 고민에 문장이 모자란가(학생 글 없음, 코드만)

```sql
SELECT kind, topics, COUNT(*) AS n FROM recommendation_gaps
WHERE created_at_utc >= UTC_TIMESTAMP() - INTERVAL 7 DAY GROUP BY kind, topics ORDER BY n DESC LIMIT 10;
```

| 상위 주제 | 건수 | 조치 |
|---|---|---|
| | | 다음 작품 찾기가 자동으로 이 주제를 먼저 찾음 — 1주 뒤에도 같으면 콘텐츠 검토자에게 직접 수집 요청 |

## 4. 두 게시판 '데이터 활용' 칸

| 확인 | ○ / × |
|---|---|
| 「웹크롤러」 글에 '오늘의 문장 - 추천 후보'·'오늘의 문장 - AI 답변'이 보임(필터 '데이터 활용') | |
| 「공공 데이터」 항목에 '오늘의 문장 - '참고''·'무슨 그림일까? - '참고''가 보임(예전 '화면 참고' 대신) | |
| 같은 원문 주소의 국회·외교부 연설 항목이 '오늘의 문장 - AI 답변'으로 바뀜(답으로 쓰였을 때) | |

## 5. 이상하면

| 증상 | 먼저 볼 곳 |
|---|---|
| 01:30 이후 수집 없음 | 「연동 상태」 마지막 자동 확인 이유, `CRAWL_DISCOVERY_POLICY`(nightly 면 예전 동작) |
| 추천 후보가 늘지 않음 | `crawl_runs` 의 curate 메시지 — '운영에서는 AI 판정(LLM)으로만…'이면 OpenAI 키·`LLM_PROVIDER` |
| 이상한 문장이 답으로 나옴 | 바로 `python -m crawler.curate reject Q1____ --by 이름 --reason "…"`(5분 안에 서비스에서 빠짐), 검토 시트에 기록 |
