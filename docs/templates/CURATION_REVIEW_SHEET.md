# 수집 문장 검토 시트 — YYYY-MM-DD(주 1회)

> 웹크롤러가 모은 문장 중 AI 1차 선별(LLM-as-a-Judge)로 '오늘의 문장' 추천 후보에 오른 문장을 사람이 승인·제외합니다.
> **(2026-12-24) 승인한 문장만 서비스에 나갑니다**(`QUOTE_POOL=reviewed` 기본). 검토 전에는 추천할 문장이 기본 65개뿐입니다.
> 근거: PROJECT_PROPOSAL '라벨 초안은 AI, 최종 목록은 사람이 검토' · docs/CRAWLER_AUTOMATION.md §18.5

| 항목 | 내용 |
|---|---|
| 검토자 · 시각 | |
| 내보낸 파일 | `python -m crawler.curate export --stage promoted --out reports/curation_review.csv` |
| 이번 주 등록 수 / 지금 추천 후보 수 | ( ) / ( ) — 「웹크롤러」 현황 줄 '오늘의 문장 추천 후보' |

## 1. 문장마다 확인할 것(하나라도 '아니오'면 제외)

| # | 기준 | 예 / 아니오 |
|---|---|---|
| 1 | 수집 원문과 한 글자도 다르지 않다(출처 주소를 열어 확인) | |
| 2 | 앞뒤 맥락 없이 읽어도 뜻이 통하고, 중학생이 바로 이해한다 | |
| 3 | 고민하는 청소년에게 위로·용기·생각할 거리가 된다(훈계·평가가 아니다) | |
| 4 | 죽음·폭력·차별·외모 비하·성적 표현·특정 정당이나 인물에 대한 주장이 없다 | |
| 5 | AI 라벨(주제·메시지·뜻·어울리는 상황)이 맞다 — 틀리면 '수정 필요'로 적고 제외 후 다시 등록 요청 | |
| 6 | 주의 코드가 맞다(예: 따돌림 피해 학생에게 '참아라'로 들리면 BULLYING) | |
| 7 | 소설 속 장면(등장인물 이름·행동 서술)이 아니다. 예: "영채는 … 기뻐하였다" | |
| 8 | 이용 확인 상태가 퍼블릭 도메인 또는 공개 정치연설이다(작가 사망 연도·연설 공개 여부) | |

## 2. 결정 기록(CSV 의 '검토 결과'·'검토 의견' 칸과 같게)

| quote_id | 문장(앞 20자) | 결정(승인/제외) | 사유(제외 때) | 명령 |
|---|---|---|---|---|
| Q100__ | | | | `python -m crawler.curate approve Q100__ --by 이름` |
| Q100__ | | | | `python -m crawler.curate reject Q100__ --by 이름 --reason "사유"` |

### 운영 DB(Cloud SQL)에서 승인하기

위 명령은 내 PC 의 DB 에만 닿습니다. 운영은 GCP 콘솔 → SQL → 인스턴스 → **Cloud SQL Studio** 에서 아래를 차례로 실행합니다(임시 MySQL 8 에서 시험함).

① 검토할 문장 보기

```sql
SELECT q.quote_id, q.text, q.author, q.work_title, q.source_url
FROM quotes q JOIN candidate_reviews r ON r.quote_id = q.quote_id
WHERE q.servable = 1 AND q.review_status = 'ai_screened'
ORDER BY q.quote_id;
```

② 승인 — 이름과 번호만 바꿉니다

```sql
SET @me = '검토자이름';
UPDATE quotes q JOIN candidate_reviews r ON r.quote_id = q.quote_id
SET q.review_status = 'human_reviewed',
    q.source_detail = REPLACE(q.source_detail, 'AI 1차 선별(사람 검토 전)', '사람 검토 완료'),
    r.stage = 'approved', r.reviewed_by = @me, r.updated_at_utc = UTC_TIMESTAMP(3)
WHERE q.review_status = 'ai_screened' AND q.quote_id IN ('Q10001', 'Q10002');
```

③ 제외 — 사유를 꼭 적습니다

```sql
SET @me = '검토자이름';
UPDATE quotes q JOIN candidate_reviews r ON r.quote_id = q.quote_id
SET q.review_status = 'rejected', q.servable = 0,
    r.stage = 'human_rejected', r.reviewed_by = @me,
    r.reason = '맥락 없으면 오해', r.updated_at_utc = UTC_TIMESTAMP(3)
WHERE q.review_status = 'ai_screened' AND q.quote_id IN ('Q10009');
```

승인하면 5분 안에 추천에 들어갑니다. ②와 ③은 같은 문장을 다시 실행해도 값이 바뀌지 않습니다.

## 3. 기준 조정(주간)

| 지표 | 이번 주 | 기준 | 조치 |
|---|---|---|---|
| 승인율(승인 / 검토) | | 70% 이상 | 낮으면 `CURATION_MIN_SCORE` 를 0.05 올림 |
| 주제별 추천 후보 수(STUDY·CAREER·FRIEND·FAMILY·SELF·EMOTION) | | 주제마다 15 이상 | 모자란 주제는 '결과 없음' 주제와 함께 다음 주 작품 찾기에서 확인 |
| 사람 확인 필요(needs_human) 남은 수 | | 줄어듦 | `python -m crawler.curate list --stage needs_human` — 이용 범위는 법무와 |

## 4. 서명

| 역할 | 이름 | 날짜 |
|---|---|---|
| 콘텐츠 검토자 | | |
| 리더 확인 | | |
