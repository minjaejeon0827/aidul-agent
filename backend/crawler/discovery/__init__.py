"""웹크롤러 자동 발견 — '아직 수집하지 않은 저작권 만료 작품'을 찾아 수집 대기열에 넣습니다.

개선된 실행 순서(docs/CRAWLER_AUTOMATION.md §5, docs/ARCHITECTURE.md §5.8):

1단계 추천(Strategy)   OpenAI Structured Outputs 로 대한민국 10 + 영어권 10 작품을 자동으로 물어봄
                      (키가 없거나 실패하면 seed_works.yaml 기본 목록). LLM 답은 '후보'일 뿐 그대로 믿지 않습니다.
2단계 확인(Adapter)    MediaWiki Action API(위키문헌 검색·하위 문서) · Wikidata(작가 사망 연도) ·
                      Gutendex(영어권: 미국 퍼블릭 도메인 여부·사망 연도)로 실제 있는 페이지 URL 과 근거를 받음.
                      대한민국 저작권법 기준(사망 1962년 이전 → 보호기간 만료)을 코드로 판정(rights.py).
3단계 중복 제외        완료 목록·대기열·기본 수집처(crawler/sources.yaml)·최근 제외 작품과 비교해 새것만 대기열에 넣음.
4단계 수집             기존 수집기(run_crawl: robots.txt → httpx/Selenium → BS4 → CandidatePipeline)를 그대로 사용.
5단계 완료             저장이 끝난 페이지를 완료 목록으로 옮기고 대기열을 비움(registry.py).

원본은 MySQL(crawl_works · crawl_work_pages · crawl_api_calls)이고, data/crawler/sources.yaml(대기열)과
completed_sources.yaml(완료 목록)은 DB 에서 매번 다시 만드는 사람이 읽기 쉬운 사본입니다.
서버 여러 대·Cloud Run Job(파일이 사라지는 컨테이너)에서도 목록이 어긋나지 않게 하려는 설계입니다.
"""
