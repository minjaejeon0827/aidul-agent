# 웹크롤러 자동 수집 일일 점검 — YYYY-MM-DD(지난밤 00:00~06:00)

> 매일 아침 5분. 「연동 상태」 → 연동 점검하기 → '웹크롤러' 줄을 보고 채웁니다. 모두 ○ 면 1·2만 적고 끝.
> 숫자가 이상하면 아래 SQL 로 확인하고, 조치는 [런북](../CRAWLER_AUTOMATION.md#10-장애-대응-런북)을 따릅니다.

| 항목 | 내용 |
|---|---|
| 점검자 · 시각 | |
| 환경 | 로컬 PC / 스테이징 / 운영(Cloud Run Job) |

## 1. 「연동 상태」 세 줄

| 줄 | 표시(○ △ × –) | 내용 그대로 옮기기 |
|---|---|---|
| 자동 수집 스케줄러 | | 예: 켜짐 · 00:00~06:00 · 다음 확인 12-10 00:00 |
| 최근 자동 수집 | | 예: 12-09 00:30 · 소스 1/1곳 · 후보 3건 · 새로 저장 3건 · 소스 7/7곳 최근 성공 |
| 최근 자동 원문 대조 | | 예: 12-09 00:40 · verified 39, no_source 24, mismatch 2 |
| (2026-12-18) 마지막 자동 확인 | | 예: 12-19 05:50 · 쉼 — 할 일 없음 · 다음 작품 찾기 12-19 20:40 이후. △ 'N분 동안 확인 기록이 없어요'면 `crawler_job.sh status` |
| (2026-12-18) 「웹크롤러」 하루 검색 API 호출 | | 0 이고 작품 찾기 기록도 없으면 '마지막 자동 확인'의 쉼 이유부터 |

## 2. 숫자(어제와 비교)

| 지표 | 어제 | 오늘 | 차이 | 기준 |
|---|---|---|---|---|
| `quote_candidates` 전체(collected) | | | | 늘거나 같음(같으면 새 문장 없음 — 정상일 수 있음) |
| 지난밤 자동 실행 수(crawl / verify / skipped / failed) | | | | failed 0, skipped 0 |
| 최근 성공 소스 수 / 전체 | | | | 전체와 같음 |
| 원문 대조 mismatch | | | | 늘면 3번 |
| 원문 대조 unreachable | | | | 늘면 사이트 장애 의심 |

```sql
-- 지난밤 자동 실행(UTC 저장 → 한국 시각은 +9시간)
SELECT run_id, trigger_type, task, status, candidates, saved, duration_ms,
       CONVERT_TZ(started_at_utc, '+00:00', '+09:00') AS started_kst, message
FROM crawl_runs WHERE started_at_utc >= UTC_TIMESTAMP() - INTERVAL 1 DAY ORDER BY run_id;
-- 실패 중인 소스
SELECT source_id, last_status, consecutive_failures, last_error,
       CONVERT_TZ(next_due_at_utc, '+00:00', '+09:00') AS next_due_kst
FROM crawl_source_state WHERE consecutive_failures > 0 OR last_status <> 'ok';
-- 원문 대조 불일치 문구
SELECT quote_id, score, url FROM quote_source_checks WHERE status = 'mismatch' ORDER BY score;
```

## 3. 이상 항목과 조치

| 무엇이 | 원인(추정) | 조치 | 담당 | 끝낸 날 |
|---|---|---|---|---|
| 예: gutenberg_walden 3회 연속 failed | URL 변경(404) | 브라우저로 새 URL 확인 → 수집처 추가 요청서로 `sources.yaml` 수정 → `crawler.auto_run --force` | | |
| 예: Q041 mismatch(점수 72) | 출처 판본이 달라짐 | 콘텐츠 검토자 확인 전까지 `servable=0` 검토(사고 대응 §4.5) | | |

## 4. 체크

- [ ] 스케줄러가 켜져 있고 '다음 확인'이 오늘 밤 00:00 이다(꺼져 있으면 사유 문구대로 `.env` 수정)
- [ ] failed·timeout 소스는 원인을 적었다(사이트 장애면 다음 날 자동 재시도 결과까지 확인)
- [ ] mismatch 가 늘었으면 해당 문구를 콘텐츠 검토자에게 넘겼다
- [ ] 새 후보가 쌓였으면 라벨 검토 시트로 옮길 일정을 잡았다(자동 수집은 후보까지만, 서비스 반영은 사람)
