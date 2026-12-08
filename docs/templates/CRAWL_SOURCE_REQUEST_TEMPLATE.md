# 수집처 추가·변경 요청서 — <수집처 이름> (YYYY-MM-DD)

> `backend/crawler/sources.yaml` 에 수집처를 넣거나 URL·선택자를 바꾸기 전에 씁니다. 자동 수집은 이 파일의 소스를 매일 밤 돌기 때문에,
> 승인 없이 넣은 수집처는 그대로 매일 요청을 보내게 됩니다. 권리 판단은 [라벨 기준서 §2](../LABEL_GUIDELINE.md) 기준이며 법률 자문이 아닙니다.

| 항목 | 내용 |
|---|---|
| 요청자 · 검토자 · 승인자 | 리더 / 콘텐츠 검토자 / 멘토(권리 불확실하면 법무) |
| 종류 | 새 수집처 / URL 변경 / 선택자 변경 / 삭제 |
| 이유 | 예: FAMILY+BE_YOURSELF 후보 부족(라벨 기준서 §3.2), 기존 URL 404 |

## 1. 수집처 정보(sources.yaml 에 들어갈 값)

```yaml
- id: <영문 소문자_숫자>            # 바꾸면 수집 기록(crawl_source_state)이 새로 시작됨
  name: <사이트 — 작가 『작품』>
  url: <https://…>
  language: ko | en | zh
  author: <저자>
  work: <작품>
  rights: "<한 줄 권리 근거 — 예: 저작자 1942년 사망 → 국내 보호기간 만료>"
  mode: static | selenium            # JS 로 본문을 그리는 페이지만 selenium(느리고 무거움)
  selector: "<본문 문단 CSS 선택자>"
```

## 2. 수집해도 되는지(모두 예여야 승인)

| 확인 | 예/아니오 | 근거(링크·캡처) |
|---|---|---|
| robots.txt 가 이 경로를 허용한다(`User-agent: *` 또는 `AideulQuoteCollector`) | | |
| 이용약관이 자동 수집을 금지하지 않는다 | | |
| 저작권 만료·공유 저작물이다(작가 사망 연도, 번역문이면 번역자 권리 별도 — 출간 번역문은 쓰지 않음) | | |
| 책 전문·개인 상담글·로그인 뒤 페이지가 아니다 | | |
| 허용 호스트 목록(`allowed_hosts`)에 추가할 도메인이 이 사이트 하나뿐이다 | | |
| 하룻밤 1회·3초 간격이면 사이트에 부담이 없다(페이지 수: __쪽) | | |

## 3. 시험 수집 결과(승인 전에 개발 PC 에서)

```bash
cd backend
python -m crawler.run_crawl --only <id> --out data/candidates_trial          # DB 저장 없이 CSV 로만
```

| 항목 | 결과 |
|---|---|
| 후보 수(collected / duplicate / excluded) | |
| 무작위 10개 중 본문 문장 비율 | __/10(메뉴·안내문이 섞이면 선택자 수정) |
| 민감 표현 표시(`review_flags`) 건수 | |
| 소요 시간 · 사용 수집기(static·selenium) | |

## 4. 승인 후 반영

- [ ] `sources.yaml` 수정(PR 에 이 요청서 첨부)
- [ ] `python -m crawler.auto_run --force` 로 자동 수집 한 칸 실행 → 「연동 상태」 '최근 자동 수집' ○ 확인
- [ ] 다음 날 [일일 점검표](CRAWL_DAILY_CHECK_TEMPLATE.md)에서 이 소스 `last_status=ok` 확인
- [ ] 삭제한 수집처라면 그 소스에서 온 후보의 처리(유지/제외)를 콘텐츠 검토자와 결정
