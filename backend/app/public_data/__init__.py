"""공공 데이터(공공 Open API 18종) 저장·참고·조회 패키지.

한 줄 요약: 모든 Open API 호출이 ``OpenApiGateway`` 한 곳을 지나가며 호출 기록(openapi_calls)을 남기고,
응답 항목은 중복 검사 후 새 항목·바뀐 항목만 MySQL(openapi_items)에 저장합니다. 저장된 데이터는
오늘의 문장·무슨 그림일까?의 '참고' 카드와 「공공 데이터」 탭(대시보드)에서 씁니다.

    catalog    : 18개 소스의 서비스 이름·기관·묶음·쓰는 곳·중복 키·저장 정책·하루 상한(데이터만, 코드 없음)
    repository : MySQL 저장소(Repository) — 호출 기록·항목 upsert(중복 검사)·질의 캐시
    gateway    : 관문(Facade) — 검증 → 질의 캐시 → 하루 상한 → 호출(기존 레지스트리) → 기록 → 저장
    references : '참고' 규칙(오늘의 문장·그림 놀이) — 실제 검증·조립은 app/graphs/reference_graph.py(LangGraph)
    dashboard  : 「공공 데이터」 탭 집계(읽기 전용)
"""
