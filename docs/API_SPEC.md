# API 명세 v1

- 기준 URL: 로컬 `http://127.0.0.1:8000`, 운영 `https://<cloud-run-url>`
- 기계가 읽는 명세: [`docs/api/openapi.json`](api/openapi.json) (운영에서는 `/docs`·`/openapi.json` 을 끄므로 문서로 배포)
- 모든 응답에는 `X-Request-ID` 헤더가 붙습니다. 문의할 때 이 값을 알려 주세요.

## 1. 인증

| 방식 | 헤더 | 용도 |
|---|---|---|
| 서비스 API 키 | `X-API-Key: <키>` | 서버 간 호출(MCP 서버, 챗봇 백엔드). 키는 Secret Manager 에서 주입 |
| JWT | `Authorization: Bearer <access_token>` | 웹 화면 사용자. `POST /api/v1/auth/token` 으로 발급(기본 60분) |

인증 정보가 없으면 `401`, API 키가 틀리면 `403` 입니다. 로그인은 분당 5회로 제한되고, 5회 연속 실패하면 10분 잠깁니다.

로그인 응답(2026-12-15 데모 계정): `200` 토큰 · `401` 아이디·비밀번호가 틀리거나 꺼진 계정 · `423` 5번 실패로 10분 잠김(그 계정만) · `403` 데모 계정 사용 기한이 지남(비밀번호가 맞을 때만 알려 줌, `detail` 에 안내) · `429` 로그인 속도 제한(IP 당, 운영 10/분 — Cloud Run 은 `X-Forwarded-For` 맨 오른쪽 실제 IP 기준). 데모 계정(demo·demo1~3 등)은 설정이 관리합니다([DEMO_ACCOUNTS.md](DEMO_ACCOUNTS.md)).

## 2. 공통 오류 형식

```json
{ "detail": "사람이 읽는 설명", "code": "NOT_FOUND", "request_id": "cb30762c36384b6e" }
```

| 상태 | 의미 | 비고 |
|---|---|---|
| 400 | 허용되지 않은 Host | TrustedHostMiddleware |
| 401 / 403 | 인증 없음 / 권한 없음 | |
| 404 | 대상 없음(세션 만료 포함) | |
| 409 | 그림 놀이: 지금 단계에서 할 수 없는 행동 `ACTION_NOT_ALLOWED` / 같은 세션 요청이 처리 중 `SESSION_BUSY` | 화면은 `allowed_actions` 대로 버튼을 그리고 처리 중엔 버튼을 막음 |
| 413 | 본문 6MB 초과(그림 업로드 경로만 12MB+64KB 초과) | 12MB 를 넘는 그림 파일 자체는 400 `INVALID_IMAGE` |
| 415 · 422 | 형식 오류 | 422 응답은 입력값을 되돌려 주지 않고 필드 이름만 알려 줌. 글이 너무 길면 '1,000자까지 쓸 수 있어요'처럼 이유를 함께(2026-12-24) |
| 423 | 로그인: 5번 실패로 잠김(10분, 그 계정만) | |
| 429 | 속도 제한 | 추천 30/분, 그림 40/분, 로그인 5/분(운영 배포는 10/분), 연동 점검 6/분, 기본 120/분 |
| 502 · 503 | 외부 Open API 오류 / 설정 누락 | `UPSTREAM_AUTH`(인증키·활용신청 오류, 공공데이터포털 오류코드 20·30·31·32), `UPSTREAM_HTTP`(사유 포함, 키는 가림), `API_KEY_MISSING`·`OP_NOT_CONFIGURED`(503). 내부 스택 정보는 노출하지 않음 |

## 3. 엔드포인트

| 메서드 | 경로 | 설명 | 인증 |
|---|---|---|---|
| GET | `/healthz` | 상태·버전·저장소 종류(`components.store`·`session_store`)만 — 2026-12-22 부터 모델 이름·문구 수는 공개하지 않음(「연동 상태」에서 봄) | 없음 |
| GET | `/health` | `/healthz` 와 같은 응답 — GCP Cloud Run 공개 주소용(Cloud Run 은 z 로 끝나는 일부 경로를 예약해 `/healthz` 가 앱에 닿지 않음, 2026-12-18 오후) | 없음 |
| POST | `/api/v1/auth/token` | 로그인(OAuth2 password form) → JWT | 없음 |
| GET | `/api/v1/auth/me` | 현재 호출자 + `can_check_integrations`(「연동 상태」 탭 표시 여부) | 필요 |
| POST | `/api/v1/quotes/recommend` | 상황 맞춤 문구 추천 | 필요 |
| GET | `/api/v1/recommendations/{recommendation_id}` | 저장된 추천 다시 보기(재추천 없음) | 필요 |
| POST | `/api/v1/recommendations/{recommendation_id}/report` | 추천을 리포트에 연결 | 필요 |
| GET | `/api/v1/reports/{report_id}` | 리포트 미리보기 | 필요 |
| GET | `/api/v1/quotes/{quote_id}` | 문구 단건 | 필요 |
| GET | `/api/v1/quotes?keyword=&topic=&limit=` | 문구 검색(관리·MCP) | 필요 |
| POST | `/api/v1/drawing/sessions` | 그림 업로드(multipart `image`) → 첫 추측 | 필요 |
| POST | `/api/v1/drawing/sessions/{id}/feedback` | 맞았어·아니야·힌트·힌트 없이 다시 | 필요 |
| POST | `/api/v1/drawing/sessions/{id}/reveal` | 정답 알려 주기 | 필요 |
| POST | `/api/v1/drawing/sessions/{id}/reflect` | 마무리 질문 대답·다음에 말할래(2026-12-14) | 필요 |
| POST | `/api/v1/drawing/sessions/{id}/end` | 그만하기 | 필요 |
| DELETE | `/api/v1/drawing/sessions/{id}` | 세션 삭제 | 필요 |
| POST | `/api/v1/jobs/card` | 카드 이미지 작업(202) | 필요 |
| POST | `/api/v1/jobs/evaluation` | 평가 실행 작업(202) | 필요 |
| GET | `/api/v1/jobs/{job_id}` | 작업 상태 | 필요 |
| GET | `/api/v1/jobs/{job_id}/download` | 작업 결과 파일 | 필요 |
| GET | `/api/v1/openapi/sources` | 연동 Open API 13종 목록 | 필요 |
| GET | `/api/v1/openapi/{source}?…` | Open API 조회(XML→JSON) | 필요 |
| GET | `/api/v1/integrations/status?probe_openapi=true` | 연동 상태 점검(FastAPI·MySQL·Redis·Celery·Open API 키) | 필요(운영은 서비스 키·`OPS_USERNAMES`) |
| GET | `/api/v1/crawler/dashboard?date=YYYY-MM-DD` | 「웹크롤러」 탭 통계: 하루·이번 달·올해(검색 API 유형·성공·실패·실패 사유), 최근 12개월 추이, 게시판 현황 | 필요(연동 상태와 같은 권한, MySQL) |
| GET | `/api/v1/crawler/posts?page=&size=&q=&language=&origin=` | 수집 완료 게시판 | 같음 |
| GET | `/api/v1/crawler/posts/{id}` | 게시글 상세(원문·권리 근거·뽑은 문장) | 같음 |
| GET | `/api/v1/public-data/dashboard?date=YYYY-MM-DD` | 「공공 데이터」 탭: 하루·이번 달·올해(API 유형·성공·실패·실패 사유·호출 경로·새/바뀜/중복), 12개월 추이, 저장 현황, 오늘 상한, 18종 목록 | 필요(연동 상태와 같은 권한, MySQL) |
| GET | `/api/v1/public-data/items?page=&size=&q=&group=&source=` | 저장한 공공 데이터 게시판 | 같음 |
| GET | `/api/v1/public-data/items/{id}` | 항목 원본(필드·출처·이용 조건·처음/마지막 확인) | 같음 |
| GET | `/api/v1/public-data/references/recommendation/{recommendation_id}` | 오늘의 문장 '참고'(공공 데이터 카드) | 필요 |
| POST | `/api/v1/public-data/references/drawing` | 무슨 그림일까? '참고' `{"words": [...]}`(1~6개, 저장·외부 전송 안 함) | 필요 |
| GET | `/api/v1/public-data/youth-centers?region=서울` | 지역 청소년상담복지센터 | 필요 |
| GET | `/api/v1/voice/info` | 음성 기능을 쓸 수 있는 화면·모델 이름(2026-12-23, §11) | 필요 |
| WS | `/api/v1/voice/transcribe` | 받아쓰기(말하는 동안 글이 이어서 옴) | 첫 메시지의 JWT |
| POST | `/api/v1/voice/speech` | AI 글 낭독(응답의 `speech_ticket` 만 받음) | JWT(이용권을 받은 사용자) |

ID 형식(경로에서 정규식 검사): 문구 `^Q\d{3,5}$`, 추천 `^rec_[a-f0-9]{16}$`, 그림 세션 `^drw_[a-f0-9]{16}$`, 대화 `^[A-Za-z0-9_-]{4,40}$`.

## 4. 오늘의 문장

### 4.1 요청 `POST /api/v1/quotes/recommend`

| 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `summary` | string(2~1000) | ✔ | 고민·대화 요약. 개인정보는 서버가 마스킹 |
| `recent_quote_ids` | string[] (≤30) | | 최근 보여 준 문구 ID. 추천에서 제외 |
| `topic_tags` | `STUDY`·`CAREER`·`FRIEND`·`FAMILY`·`SELF`·`EMOTION` | | 알고 있는 주제(가중치) |
| `conversation_id` | string | | 같은 대화·같은 요약이면 저장된 결과 재사용 |
| `force_new` | bool | | `true` 면 재사용하지 않고 새로 추천 |

정의되지 않은 필드가 오면 `422` 입니다(`extra=forbid`).

### 4.2 응답

| 필드 | 설명 |
|---|---|
| `status` | `ok` · `no_result`(맞는 문구 없음·범위 밖·위기) · `blocked`(인젝션 등) |
| `recommendation_id` | 카드·리포트·재조회에 쓰는 ID |
| `quote` | `quote_id`, `text`(원문 그대로), `author`, `work_title`, `source_type`, `source`, `source_url`, `translator`, `translation_type`(`none`/`self`/`published`), `original_text` |
| `reason` | 선정 이유(120자 이하, 진단·감정 단정·가짜 인용 없음) |
| `matched_topics` · `matched_messages` | 연결된 태그 라벨 |
| `safety_notice` | 위기 신호일 때 안내 문구와 기관(`109`, `1388`, `117/112`, `112/119`) |
| `engine` | 사용한 LLM·임베딩·검색 방식 |
| `reused` | 저장된 결과를 다시 준 경우 `true` |
| `latency_ms` | 서버 처리 시간 |
| `speech_ticket` | 음성 모드에서 '고른 이유'를 읽어 줄 이용권 또는 `null`(2026-12-23, §11). 인용문은 들어 있지 않음 |
| `reason_tone` | '이 문장을 고른 이유' 말투 `playful`(발랄) · `calm`(차분, 둘 다 또래 반말) · `null`(결과 없음·저장된 결과 다시 보기). **`quote.text` 는 말투와 상관없이 저장 원문 그대로**(2026-12-22, DESIGN D34) |

## 5. 무슨 그림일까?

2026-12-14 부터 '말 주고받기 놀이'입니다. 흐름·말투 기준: [DRAWING_DIALOGUE.md](DRAWING_DIALOGUE.md).

- 업로드: `multipart/form-data`, 필드 `image`(PNG/JPG, 12MB·한 변 8192px 이하 — 휴대폰 원본 사진 허용), 선택 필드 `consent_dialogue`(`true`/`false`, 기본 `false` — 보호자가 대화 글자 저장에 동의했는지). 확장자가 아닌 파일 시그니처로 판별하고, EXIF 방향을 적용한 뒤 재인코딩해 메타데이터(EXIF·위치)를 지웁니다. 파일 이름은 AI 에 보내지 않습니다.
- 단계(`status`): `guessing` → (아니야) `awaiting_hint` → `guessing` … (3번째도 아니야) `awaiting_reveal` → (맞았어·정답) `reflecting` → (대답·다음에 말할래·그만하기) `closed`
- 결과(`outcome`): `correct`(AI 가 맞힘) · `revealed`(아이가 알려 줌) · `ended`(그만하기) · `safety`(걱정되는 말 → 믿을 수 있는 어른·1388 안내)
- 피드백: `{"feedback": "correct" | "wrong" | "hint" | "retry", "hint_text": "≤100자"}` — `wrong` 은 다시 맞히지 않고 힌트를 부탁합니다(LLM 호출 없음). `retry` 는 '힌트 없이 다시 맞혀 봐'. 힌트도 입력 가드를 거칩니다.
- 공개: `{"answer_text": "≤100자"}` → 정답과 그림을 이어 주는 말 + 마무리 질문, 서버의 그림은 이때 지웁니다(`image_deleted: true`).
- 마무리: `POST …/reflect` `{"answer_text": "≤100자"}` 또는 `{"skip": true}` → 되받는 말 + "다음에 또 그려줘. 내가 맞춰볼게!"
- 응답 필드: `session_id`, `status`, `outcome`, `round`, `max_rounds`(3), `message`(AI 가 지금 하는 말), `question`(마무리 질문), `guesses[]`(round·guess·subject·clues·hint_used), `turns[]`(speaker·kind·text — 화면 대화 목록, 최근 24개), `answer`(정답을 그림 이름으로 다듬은 것), `elements`(정답과 이은 그림 속 단서), `allowed_actions`(지금 누를 수 있는 행동), `can_hint`, `engine`, `image_stored`(항상 `false`), `image_deleted`, `latency_ms`
- 다른 사용자의 세션은 '없음'과 같은 404 입니다.

## 6. 비동기 작업

`POST /api/v1/jobs/card {"recommendation_id": "rec_…"}` → `202 {"job_id","status":"queued","message":"카드 이미지를 만드는 중이에요. 잠시 후 내려받을 수 있어요.","status_url"}` → `GET /api/v1/jobs/{job_id}` 를 폴링 → `done` 이면 `download_url` 로 PNG 를 받습니다. 다운로드도 인증이 필요하고, 경로는 작업 ID 로만 찾습니다(경로 조작 불가).

## 7. 공공 Open API 프록시

`GET /api/v1/openapi/{source}` — 소스별 허용 파라미터만 받습니다(그 밖은 `422`). 서비스 키는 서버가 붙이고 응답에는 넣지 않습니다. XML 응답은 `defusedxml` 로 파싱해(DTD·외부 엔티티 금지) JSON 으로 바꿉니다.

```json
{ "source": "youth_center", "title": "청소년상담복지센터", "items": [ { "cnterNm": "…", "telno": "…" } ],
  "total": 2, "raw_format": "xml", "license_note": "무료, 개발·운영 자동승인", "fetched_at": 1764572400.1, "cached": false }
```

각 기관 활용명세(사용자 제공 문서: 공공데이터포털 GW 개발가이드, KOSIS 개발가이드, 국가법령정보 GW 활용가이드 2022-10-19,
커리어넷 이용매뉴얼 V4.1.2, 생활법령검색조회 명세)대로 호출합니다.

| source | 데이터 | 호출 주소(상세기능) | 인증키 | 주요 파라미터 |
|---|---|---|---|---|
| `kosis_list` | KOSIS 통계목록 | `kosis.kr/openapi/statisticsList.do?method=getList` | KOSIS(`apiKey`) | `vwCd`(기본 MT_ZTITLE), `parentListId`(필수, 기본 A) |
| `kcps_survey` | 한국아동패널 설문 응답 | `B552655/KorKcpsSurveyResp/getKorKcpsSurveyResp` | data.go.kr | `srvyId`(필수, 예 `KPS00001`), `lclsfCd`(예 3002), `ctgryCd`(예 slp) — 결과형식 `_type=json` |
| `kececp_stats` | 영유아교육·보육패널 주요 통계 | `B552655/KorKececpStats/{heightStats…kdstStats}` | data.go.kr | `stat`=height·weight·income·expense·father_work·mother_work·kdst |
| `youth_mental` | 청소년 상담 정신건강 문제 현황 | `1383000/yhis/getYouthCnslCohortSttsMtlService/getYouthCnslCohortSttsMtlList` | data.go.kr | `xIdx`, `yIdx` — `type=json` |
| `youth_goal` | 청소년 상담 학업·진로 문제 현황 | `…/getYouthCnslCohortSttsGoalService/getYouthCnslCohortSttsGoalList` | data.go.kr | `xIdx`, `yIdx` |
| `youth_center` | 청소년상담복지센터 | `1383000/gmis/teenDscsnSrcnServiceV2/getTeenDscsnSrcnListV2` | data.go.kr | `cnterNm`, `ctpvNm`, `sggNm` |
| `youth1388` | 청소년1388 이용자 문제상태 현황 | `api.odcloud.kr/api/15153570/v1/uddi:…` | data.go.kr | `page`, `perPage` |
| `copyright_expired` | 공유(만료)저작물 목록 | `B552546/ShrWrtgService/get{Txt,Img,Mtmd}ExpWrtgList` | data.go.kr | `kind`=text·image·multimedia, `authorNameKor`, `writingName`, `icnNo` — **XML 전용** |
| `careernet` | 커리어넷 진로정보 | `jobs.json`·`juniorjobsinfo.json`·`getOpenApi`(SCHOOL·MAJOR·COUNSEL·COSE)·`inspct/openapi/v2/tests` | 커리어넷(`apiKey`, 심리검사는 `apikey`) | `kind`=jobs·junior_jobs·school·major·counsel·edu_material·psych_tests, `searchJobNm`, `gubun` |
| `law_search` | 국가법령정보 목록 | `1170000/law/{law,admrul,ordin,trty,expc,detc,licbyl,lstrm}SearchList.do` | data.go.kr | `target`(기본 law), `query`(기본 *) — **XML**, 루트 `<LawSearch>` |
| `easylaw_search` | 생활법령 키워드통합검색·검색분류목록 | `open.easylaw.go.kr/api/lifelawsearch/getSearchAllKeywordList.do` 외 | 생활법령(**요청 헤더 `SERVICE-KEY`**) | `kind`=keyword(기본)·group, `txtQuery`(group 외 필수), `chkClsno1~17` |
| `lifelaw_qna` | 생활법령 백문백답 법령명 검색 | `…/getMaskMAnswerLawNameList.do` | 생활법령(헤더) | `txtQuery`(필수) |
| `lifelaw_info` | 생활법령 분류검색 목록 | `…/getSearchGroupAreaList.do` | 생활법령(헤더) | `txtQuery`(필수) |

상세기능 경로는 기본값으로 들어 있고, 기관이 경로를 바꾸면 `OPENAPI_OPERATIONS`(JSON, 키 `kcps_survey`·`kececp_stats`·
`youth_mental`·`youth_goal`·`youth_center`·`copyright_text_list`·`law_search`)로 덮어쓸 수 있습니다. `null` 을 넣으면 그 API 는
`503 OP_NOT_CONFIGURED` 로 막힙니다.

**결과코드 해석.** 같은 코드라도 기관마다 뜻이 달라(공공데이터포털 표준 `03`=데이터 없음, 국가법령정보 GW `02`·`03`=인증실패,
육아정책연구소 `0000`=정상·`100`·`101`=접근금지·인증실패, KOSIS `10`·`11`=인증키 누락·기간만료) 코드와 메시지를 함께 읽어 아래로 나눕니다.
`0`·`00`·`000`·`0000` 처럼 0 으로만 된 코드는 모두 정상입니다.

| 오류 코드 | 뜻 | 「연동 상태」 표시 |
|---|---|---|
| `UPSTREAM_AUTH` | 인증키 오류·활용신청 미승인(HTTP 401·403 포함) | × 문제 있음 |
| `UPSTREAM_PARAM` | 인증은 통과, 요청변수 부족(HTTP 400 포함) | ○ 인증 통과 |
| `UPSTREAM_QUOTA` | 호출 한도 초과(HTTP 429, 게이트웨이 22·23, KOSIS 31·40~42) | △ 확인 필요 |
| `UPSTREAM_FORMAT` | JSON·XML 대신 웹페이지(HTML) 등 | × |
| `UPSTREAM_HTTP`·`UPSTREAM_ERROR`·`UPSTREAM_TIMEOUT`·`UPSTREAM_FAILED` | 주소·기관 서버·네트워크(프록시 차단, 연결 실패, TLS) | × |
| 데이터 없음(`NODATA`, KOSIS `30`) | 오류 아님 → 0건 | ○ |

## 8. 연동 상태 점검

`GET /api/v1/integrations/status` — React 「연동 상태」 탭이 부르는 API 입니다. 버튼 한 번에 아래를 점검합니다.

| 항목 | 무엇을 보나 | 판정 예 |
|---|---|---|
| FastAPI | 응답 자체 + 추천할 수 있는 문장 수·엔진 | 문장 0개면 `error` |
| MySQL | 시작할 때 고른 저장소 + 지금 `SELECT 1` | 메모리 저장소로 떨어졌으면 `error`, `USE_MYSQL=false` 면 `off` |
| Redis | 그림 세션 저장소 + 스레드에서 동기 `PING`(3초) | 꺼짐·이름 못 찾음·비밀번호 오류·시간 초과를 구분해 고치는 방법 안내 |
| Celery | 워커와 같은 브로커 설정으로 `PING` + 새 연결로 워커 `ping` | 워커가 응답하면 **FastAPI 재시작 없이 Celery 로 전환**, 없으면 `error`(OS 에 맞는 워커 실행 명령) |
| MCP 서버 | ① `AIDUL_MCP_API_KEY`(또는 `AIDUL_MCP_API_KEY`)가 `API_KEYS` 에 있는지 ② stdio 로 잠깐 실행해 `tools/list`(12개, 2026-12-14 그림 놀이 `drawing_reflect` 추가) + `openapi_sources` 호출로 MCP → FastAPI 왕복 ③ HTTP 모드(`127.0.0.1:8765/mcp`)가 켜져 있으면 `tools/list` | 키 불일치·실행 실패는 `error`, HTTP 모드가 꺼져 있으면 그 줄만 `off` |
| 웹크롤러 | `reports/crawler_status.json`(run_crawl·verify_sources 실행 기록) + MySQL `quote_candidates` 건수 + bs4·lxml·Selenium·크롬드라이버 준비 | 실행 전 `off`, Selenium 실패는 `error` |
| Open API 키 6개 | 키 설정 여부 + 소스마다 **캐시 없이** 1건 호출. 2026-12-10 추가: `NL_CERT_KEY`(14 국립중앙도서관 ISBN, `title=토지`) · `ASSEMBLY_API_KEY`(15·17·18 국회 회의록, `ERACO=제21대&pSize=1`) · 16 외교부 연설문은 `DATA_GO_KR_SERVICE_KEY` 묶음 | 일부만 `UPSTREAM_AUTH` 면 `warn`, `UPSTREAM_PARAM` 은 인증 통과로 봄. 국회 `INFO-200`(데이터 없음)은 정상 0건 |

- `status`: `ok`(정상) · `warn`(확인 필요) · `error`(문제 있음) · `off`(사용 안 함·설정 전). `overall` 은 `error` > `warn` > `ok` 순으로 정합니다(`off` 는 문제로 세지 않음).
- 문제가 있는 항목은 `hint` 에 고치는 방법을 한국어 문장으로 줍니다.
- `probe_openapi=false` 면 Open API 를 부르지 않고 키 설정 여부만 봅니다.
- 응답에는 키·비밀번호·접속 URL 을 넣지 않습니다. 오류 메시지 안의 키는 `***` 로 가립니다.
- 구성 요소마다 `checks`(세부 점검 목록: label·status·summary)가 있어 화면에 작은 ○△×로 표시됩니다.
- MCP stdio 실행 점검은 개발 환경에서만 합니다(`MCP_CHECK=true|false` 로 바꿀 수 있음, 시간 제한 `MCP_CHECK_TIMEOUT_S` 기본 25초).
- 권한: 개발·테스트는 로그인한 모든 계정, 운영(`ENV=production`)은 서비스 API 키 또는 `OPS_USERNAMES` 에 적은 계정만(그 밖은 `403`).

```json
{ "overall": "warn", "checked_at": "2026-12-03T08:04:44Z", "duration_ms": 1293.1, "openapi_probed": true,
  "counts": { "ok": 5, "warn": 1, "error": 0, "off": 2 },
  "components": [ { "id": "celery", "name": "Celery 작업 워커", "status": "warn",
                    "summary": "워커 1개는 켜져 있지만, FastAPI가 워커보다 먼저 켜져서 FastAPI 안에서 처리하고 있어요.",
                    "hint": "FastAPI만 다시 시작하세요(워커 → FastAPI 순서).", "latency_ms": null, "facts": { "runner": "background", "workers": 1 } } ],
  "openapi": [ { "env": "DATA_GO_KR_SERVICE_KEY", "name": "공공데이터포털 인증키", "configured": true, "status": "ok",
                 "summary": "호출한 5개가 모두 응답해요. 5개는 경로 설정 전이에요.", "hint": "…OPENAPI_OPERATIONS…",
                 "sources": [ { "source": "youth_center", "title": "청소년상담복지센터", "status": "ok",
                                "summary": "응답 1건을 받았어요.", "code": null, "items": 1, "latency_ms": 412.0 } ] } ] }
```

## 9. 웹크롤러 수집 조회(「웹크롤러」 탭)

읽기 전용입니다. 자동 발견·수집이 남긴 `crawl_api_calls`·`crawl_work_pages`·`crawl_works`·`quote_candidates` 를 읽습니다([CRAWLER_AUTOMATION §14](CRAWLER_AUTOMATION.md#14-자동-발견--새-작품-찾기와-웹크롤러-탭2026-12-09-개선)).

| 상태 코드 | 언제 |
|---|---|
| 401 | 로그인하지 않음 |
| 403 | 운영 환경에서 `OPS_USERNAMES` 계정·서비스 키가 아님 |
| 422 | 날짜 형식이 틀리거나 2020-01-01 이전·미래, `size` 5~50 밖, `language`(ko·en·zh)·`origin`(discovered·curated)·`source_type`(literature·speech·interview·publisher_intro·institution_record)·`usage`(public_domain·licensed·political_speech·needs_review) 값이 아님 |
| 429 | `RATE_LIMIT_CRAWLER`(기본 분당 60회) 초과 |
| 503 | MySQL 저장소가 아님(수집 기록의 원본이 MySQL) |

### 9.1 `GET /api/v1/crawler/dashboard`

| 필드 | 설명 |
|---|---|
| `date`·`timezone` | 기준 날짜(기본 오늘)와 시간대(`CRAWL_TIMEZONE`). 하루·달·해는 이 시간대로 나눔 |
| `periods[]` | `key`(day·month·year), `label`(12월 9일·2026년 12월·2026년), `search`(검색 API: `total`·`success`·`failure`·`skipped`·`xml_converted`·`by_api[]`·`reasons[]`·`skipped_reasons[]`), `collect`(페이지 수집: `success`·`failure`·`reasons[]`) |
| `trend` | 조회 날짜가 속한 달까지 12개월: `months`(YYYY-MM), `apis[]`(API 별 월 호출 수), `collect_success[]`·`collect_failure[]` |
| `periods[].search.by_api[]` | 검색 API **14종 모두**(0건 포함, 2026-12-20 openai_judge 추가): openai·openai_search·openai_judge·mediawiki·wikidata·wikiquote·gutendex·nl_isbn(14)·copyright_expired(8)·assembly_guest(15)·mofa_speech(16)·assembly_inaugural(17)·assembly_policy(18)·page_check |
| `periods[].search.groups[]` | 파이용 4개 묶음 `group`(llm·wiki·catalog·public)·`label`·합계·`apis[]`(묶음 안 API 별 줄) |
| `trend.groups[]` | 묶음별 월 호출 수(선 그래프), `trend.apis[]` 는 API 별(표) |
| `board` | 수집 완료·대기열·포기 페이지 수, 작품 상태별 수 |
| `sources` | 출처 유형·이용 확인 상태 집계: `by_type[]`·`by_usage[]`(pages·collected·queued·candidates, usage 는 `servable`), `matrix[]`(type×usage 페이지 수), `servable_candidates`·`review_candidates`(후보 문장 수), `held`(승인 대기 출처), `domains`(approved·pending·blocked 수) |
| `labels` | API·사유·묶음·출처 유형·이용 상태 코드 → 화면 이름 |

```json
{"date": "2026-12-09", "timezone": "Asia/Seoul",
 "periods": [{"key": "day", "label": "12월 9일",
   "search": {"total": 34, "success": 29, "failure": 4, "skipped": 1, "xml_converted": 1,
     "by_api": [{"api": "mediawiki", "label": "MediaWiki Action API(위키문헌)", "total": 20, "success": 18, "failure": 2, "skipped": 0}],
     "reasons": [{"reason": "timeout", "label": "시간 초과", "count": 2}],
     "skipped_reasons": [{"reason": "llm_unavailable", "label": "LLM 키 없음(기본 목록 사용)", "count": 1}]},
   "collect": {"total": 6, "success": 5, "failure": 1, "reasons": [{"reason": "no_text", "label": "본문 없음·너무 짧음", "count": 1}]}}],
 "trend": {"months": ["2026-01", "…", "2026-12"], "apis": [{"api": "mediawiki", "values": [0, "…", 20]}],
           "collect_success": [0, "…", 5], "collect_failure": [0, "…", 1]},
 "board": {"collected": 8, "queued": 0, "failed": 1, "works": {"collected": 7, "failed": 1, "rejected": 3}}}
```

### 9.2 `GET /api/v1/crawler/posts` · `GET /api/v1/crawler/posts/{id}`

- 목록 쿼리: `page`·`size`·`q`·`language`·`origin`·**`source_type`·`usage`**(새).
- 목록: `items[]`(id·제목·작가·작품·언어·출처 discovered|curated·원문 URL(https 만)·문장 수·새로 저장 수·본문 글자 수·수집 시각·**`source_type`·`usage_status`·`servable`**), `total`·`page`·`size`. 검색어는 `LIKE` 의 `%`·`_` 를 글자로 처리하고 값은 모두 바인딩합니다.
- 상세: 목록 필드 + `body`(보관한 원문, 최대 `CRAWL_DISCOVERY_TEXT_MAX_CHARS` 자)·`body_truncated`·`rights`·`author_death_year`·`verified_by`·`evidence`(Q번호·Gutendex id·위키문헌 제목만)·`links[]`(Wikidata·Gutenberg, https 만)·`sentences[]`(뽑은 문장 후보 최대 30개) + **`source_type_label`·`usage_label`·`collect_mode`(full|minimal)·`organization`·`published_on`·`translation`·`translation_label`·`primary_score`·`domain`**. `evidence` 에는 라이선스 표시·ISBN(서지 번호·발행처)·공식 사이트(P856)·Open API 이름이 더 들어갈 수 있음(키·응답 본문은 없음). 수집 완료 전이면 404.

### 9.3 게시판 공통 칸·데이터 활용(2026-12-20)

두 게시판(`/crawler/posts`·`/public-data/items`)이 같은 이름의 필드를 씁니다(예전 필드는 그대로 — 호환).

| 필드 | 「웹크롤러」 | 「공공 데이터」 | 뜻 |
|---|---|---|---|
| `title` | 글 제목 | 항목 제목 | 글 |
| `collected_at` | 수집 완료 시각 | 처음 받은 시각(= `first_seen`) | 수집 |
| `usage_type[]` | 기록된 용도 | 기록 + 처음 부른 곳 짐작(실제 서비스 기록이 있으면 그것만) | 데이터 활용 코드 |
| `usage_labels[]` | 〃 | 〃 | 화면 이름(예: `오늘의 문장 - AI 답변`) |
| `source_type` | 문학·연설·인터뷰… | 묶음(youth·life·books·speech) | 내용 유형 |

- 쿼리 `usage_type` 으로 거름: 웹크롤러 `quote_answer`·`quote_pool`·`quote_reference`, 공공 데이터는 그 밖에 `drawing_reference`·`crawler_discovery`·`integration`·`proxy`·`agent`·`warmup`.
- `usage`(웹크롤러)는 **이용 확인 상태**(권리)라 `usage_type`(데이터 활용)과 다릅니다.
- `GET /crawler/posts/{id}` 에 `usage_type`·`usage_labels`·`curation{stages, quotes[]}`(이 글 문장의 선별 단계별 수·추천 후보 ID), `GET /public-data/items/{id}` 에 `usage_detail[]{usage_type,label,count,first_used,last_used}`.
- `GET /crawler/dashboard` 에 `curation{stages, pool, answered_pages, pending}`, `periods[].search.by_api[]` 는 **14종**(`openai_judge` = OpenAI 후보 문장 선별 추가).

```json
{"items": [{"id": 41, "title": "위키문헌 — 김소월 『진달래꽃』", "collected_at": "2026-12-20T01:10:03+09:00",
            "source_type": "literature", "usage_status": "public_domain",
            "usage_type": ["quote_answer", "quote_pool"], "usage_labels": ["오늘의 문장 - AI 답변", "오늘의 문장 - 추천 후보"]}],
 "total": 38, "page": 1, "size": 15}
```

'오늘의 문장' 추천 응답(`POST /api/v1/quotes/recommend`)은 형식이 같습니다. 수집 문장이 답이면 `quote.quote_id` 가 `Q10001` 부터이고
`quote.source` 끝에 `… · 웹크롤러 수집 · AI 1차 선별(사람 검토 전)`(사람 승인 뒤 `사람 검토 완료`)이 붙습니다.
'이번에 본 문장'만 맞을 때는 `reason` 이 `아까 본 문장인데, 지금 얘기에도 잘 맞아서 다시 가져왔어.` 로 시작합니다.

## 10. 공공 데이터(「공공 데이터」 탭·'참고')

설계: [PUBLIC_DATA.md](PUBLIC_DATA.md). Open API 프록시(§7) 응답에는 `service`(Open API 서비스 이름)·`stale`(기관 장애로 저장된 지난 데이터)·`stored{new,changed,duplicate}`(이번 응답의 중복 검사 결과)가 더해집니다.

| 상태 코드 | 언제 |
|---|---|
| 401 | 로그인하지 않음 |
| 403 | 탭 API(dashboard·items)에 운영 계정이 아님 |
| 404 | 추천·항목이 없음 |
| 422 | 날짜 범위 밖, `size` 5~50 밖, `group`(youth·life·books·speech)·`source`(18종 이름)·`region`(17개 시·도 짧은 이름) 값이 아님, 그림 단어 0개·7개 이상·100자 초과 |
| 429 | `RATE_LIMIT_PUBLIC_DATA`(분당 60)·`RATE_LIMIT_REFERENCES`(분당 30) 초과, 또는 `QUOTA_GUARD`(소스 하루 상한) |
| 503 | 탭 API 가 MySQL 저장소가 아님 · 센터 찾기에 청소년상담복지센터 키 없음(문구에 1388 안내) |

'참고' 카드(`cards[]`): `key`·`title`·`description`·`source`·`number`(1~18)·**`service`·`provider`(항상 있음)**·`license_note`·`as_of`·`stale`·`items[]{title,subtitle,url(https 만)}`·`finder{regions[]}`(지역 선택 카드만). 카드가 없으면 빈 목록(화면은 '참고' 칸을 숨김).

## 11. 음성(2026-12-23)

설계: [VOICE_AND_TONE.md](VOICE_AND_TONE.md) · 흐름: [ARCHITECTURE §9](ARCHITECTURE.md#9-음성--받아쓰기와-음성-모드2026-12-23)

추천(`POST /quotes/recommend`)과 그림(`/drawing/sessions…`) 응답에 `speech_ticket`(문자열 또는 `null`)이 더해집니다. JWT 로 로그인한 화면 사용자에게만 주고, 서비스 키(MCP)·위기 안내·결과 없음·음성 꺼짐이면 `null` 입니다.
오늘의 문장 이용권에는 '고른 이유'만, 그림 이용권에는 이번에 나온 AI 말 전부가 들어 있습니다.

### 11.1 `GET /api/v1/voice/info`

```json
{"features": {"quote": true, "drawing": true}, "stt_model": "gpt-live-transcribe", "tts_model": "gpt-realtime-2.1-mini",
 "sample_rate": 24000, "max_seconds": 50, "message": null}
```

### 11.2 `WS /api/v1/voice/transcribe`

| 방향 | 메시지 | 뜻 |
|---|---|---|
| 화면 → 서버 | `{"type":"start","token":"<JWT>","feature":"quote"}` | 첫 메시지(5초 안). 토큰을 주소에 넣지 않음 |
| | 바이너리 | PCM16 리틀 엔디언 모노 24kHz, 한 번에 64KB 이하 |
| | `{"type":"commit"}` · `{"type":"stop"}` | 한마디 끝 · 듣기 끝 |
| 서버 → 화면 | `{"type":"ready","max_seconds":50}` | 소리를 보내도 됨 |
| | `{"type":"delta","turn":1,"text":"기말고사를"}` | 지금까지의 글(조각이 아니라 전체) |
| | `{"type":"final","turn":1,"text":"기말고사를 망쳤어."}` | 확정. 실패한 한마디는 `failed:true` |
| | `{"type":"closed","reason":"done"}` | 끝. `limit`(50초)·`idle`(40초 조용)이면 새로 연결하면 됨 |
| | `{"type":"error","code":"…","message":"…"}` | 화면에 그대로 보여 줄 문장. 곧 닫힘 |

다른 사이트에서 연결하면(Origin 이 우리 주소도 `CORS_ORIGINS` 도 아님) 받지 않고 닫습니다.

### 11.3 `POST /api/v1/voice/speech`

요청 `{"ticket": "<speech_ticket>"}` → `200 application/x-ndjson`(한 줄에 JSON 하나)

```json
{"type": "audio", "pcm": "<base64 PCM16 24kHz>"}
{"type": "done"}
```

읽는 도중 문제가 생기면 마지막 줄이 `{"type":"error","code":"…","message":"…"}` 입니다.

| 상태 | 코드 | 언제 |
|---|---|---|
| 403 | `SPEECH_TICKET` | 이용권이 틀리거나 다른 사용자의 것 |
| 410 | `SPEECH_EXPIRED` | 30분이 지남 |
| 429 | `VOICE_BUSY` · `VOICE_DAILY_LIMIT` | 동시 사용 초과 · 하루 상한 |
| 502 | `SPEECH_MISMATCH` · `UPSTREAM_*` | 화면 글과 다르게 읽음 · OpenAI 오류(`AUTH`·`QUOTA`·`TIMEOUT`·`DOWN`) |
| 503 | `VOICE_OFF` | 키가 없거나 `VOICE_*` 로 끔 |

받아쓰기의 `error` 에는 위 `VOICE_*`·`UPSTREAM_*` 에 `UNAUTHORIZED`·`RATE_LIMITED`·`BAD_START`·`BAD_AUDIO`·`REPLACED` 가 더 있습니다.

### 11.4 2026-12-26 — 형식은 그대로, 그림 놀이의 동작만

- 요청·응답 형식은 바뀌지 않았습니다(`openapi.json` 같음). 예전 화면과 새 서버, 새 화면과 예전 서버를 섞어 써도 됩니다.
- 그림 놀이 이용권을 읽을 때 늘 같은 말은 만들어 둔 소리로 바로 보냅니다. 소리 조각(`audio`)의 순서와 끝 표시(`done`)는 같습니다.
