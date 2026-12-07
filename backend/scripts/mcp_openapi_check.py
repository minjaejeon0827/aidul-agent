"""MCP 서버 ↔ 공공 Open API 인증키 연동 점검.

MCP 클라이언트와 같은 방식(stdio)으로 MCP 서버를 띄우고 openapi_sources · openapi_query 도구를 호출합니다.
호출 경로: 이 스크립트 → MCP 서버 → FastAPI 백엔드(.env 의 Open API 키 사용) → 공공 API

사용(백엔드가 실행 중이어야 함, backend 폴더에서):
    python scripts/mcp_openapi_check.py                 # 4개 키 전부
    python scripts/mcp_openapi_check.py --only kosis    # data_go_kr | kosis | careernet | easylaw

결과: 화면 표 + reports/openapi_key_check.json. 예상하지 못한 실패가 있으면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
logger = logging.getLogger("openapi-check")
ROOT = Path(__file__).resolve().parents[1]

# (키 묶음, 시나리오 ID, source, params, 사람이 물어볼 질문, 기대 결과 설명, 설정 전이면 정상인 오류 코드)
SCENARIOS: list[tuple[str, str, str, dict[str, str], str, str, set[str]]] = [
    ("data_go_kr", "D1", "youth_center", {"pageNo": "1", "numOfRows": "3"},
     "청소년상담복지센터 목록 3곳 알려 줘", "센터명·전화번호가 담긴 항목 1건 이상", set()),
    ("data_go_kr", "D2", "youth_mental", {"pageNo": "1", "numOfRows": "3"},
     "청소년 상담 정신건강 문제 현황 보여 줘", "통계 항목 1건 이상", set()),
    ("data_go_kr", "D3", "youth_goal", {"pageNo": "1", "numOfRows": "3"},
     "청소년 학업·진로 문제 상담 현황 보여 줘", "통계 항목 1건 이상", set()),
    ("data_go_kr", "D4", "youth1388", {"page": "1", "perPage": "3"},
     "청소년1388 이용자 문제상태 현황 3건", "odcloud 항목 1건 이상(같은 data.go.kr 키 사용)", set()),
    ("data_go_kr", "D5", "law_search", {"target": "law", "query": "청소년보호법", "numOfRows": "3"},
     "청소년보호법 법령 찾아 줘", "법령명한글이 담긴 항목 1건 이상(XML → JSON)", set()),
    ("data_go_kr", "D6", "kcps_survey", {"srvyId": "KPS00001", "numOfRows": "3"},
     "한국아동패널 설문(KPS00001) 응답 보여 줘", "설문 응답 항목 1건 이상(정상 코드 0000)", set()),
    ("data_go_kr", "D7", "copyright_expired", {"numOfRows": "3"},
     "저작권 만료 문학 작품 목록 보여 줘(XML 전용)", "항목 1건 이상, raw_format=xml", set()),
    ("data_go_kr", "D8", "kececp_stats", {"stat": "height", "numOfRows": "3"},
     "영유아 아동 신장 통계 보여 줘", "연도별 통계 항목 1건 이상", set()),
    ("kosis", "K1", "kosis_list", {"vwCd": "MT_ZTITLE", "parentListId": "A"},
     "KOSIS 국내통계 주제 목록 보여 줘", "주제(LIST_NM 등) 항목 1건 이상", set()),
    ("careernet", "C1", "careernet", {"kind": "jobs", "searchJobNm": "간호사"},
     "커리어넷에서 간호사 직업 정보 찾아 줘", "직업 항목 1건 이상", set()),
    ("careernet", "C2", "careernet", {"kind": "psych_tests"},
     "커리어넷 진로심리검사 종류 알려 줘", "검사 목록 1건 이상", set()),
    ("easylaw", "E1", "easylaw_search", {"kind": "keyword", "txtQuery": "청소년"},
     "생활법령에서 '청소년' 관련 항목 찾아 줘", "생활법령 항목 1건 이상(분류별로 펼쳐짐)", set()),
    ("easylaw", "E2", "easylaw_search", {"kind": "group"},
     "생활법령 검색 분류 목록 보여 줘", "분류 항목 1건 이상", set()),
    ("easylaw", "E3", "lifelaw_qna", {"txtQuery": "병역법"},
     "병역법 관련 백문백답 찾아 줘", "백문백답 항목 1건 이상", set()),
]
KEY_ENV = {"data_go_kr": "DATA_GO_KR_SERVICE_KEY", "kosis": "KOSIS_API_KEY",
           "careernet": "CAREERNET_API_KEY", "easylaw": "EASYLAW_API_KEY"}
FIX_HINTS = {
    "API_KEY_MISSING": "backend/.env 에 키가 없거나, 키를 넣은 뒤 FastAPI 를 다시 시작하지 않았습니다.",
    "UPSTREAM_AUTH": "키 값이 틀렸거나 이 API 의 활용신청이 승인되지 않았습니다(메시지의 오류 코드 참고).",
    "UPSTREAM_PARAM": "인증은 통과했고 요청변수가 부족합니다(활용명세의 필수 항목 확인).",
    "UPSTREAM_QUOTA": "호출 한도 초과 — 키는 정상입니다. 잠시 뒤 다시 호출하세요.",
    "UPSTREAM_FORMAT": "JSON·XML 대신 웹페이지가 왔습니다 — 호출 주소나 인증키를 확인하세요.",
    "PARAM_REQUIRED": "필수 파라미터(txtQuery 등)가 빠졌습니다.",
    "UPSTREAM_HTTP": "HTTP 오류 — 401/403 이면 키·권한, 404 면 주소, 5xx 면 기관 장애입니다.",
    "UPSTREAM_ERROR": "기관이 오류 코드를 돌려줬습니다(메시지 참고).",
    "UPSTREAM_TIMEOUT": "응답 시간 초과 — 네트워크·방화벽·기관 장애를 확인하세요.",
    "UPSTREAM_FAILED": "호출 실패 — PC 의 인터넷 연결·사내 프록시·방화벽을 확인하세요.",
    "OP_NOT_CONFIGURED": "상세기능 경로 설정 전(정상). 활용명세 확인 후 OPENAPI_OPERATIONS 에 넣으세요.",
    "PARAM_NOT_ALLOWED": "허용되지 않은 파라미터입니다.",
    "PARAM_INVALID": "파라미터 형식 오류입니다.",
    "MCP_AUTH": "MCP 서버가 백엔드에 못 들어갑니다. backend/.env 의 AIDEUL_MCP_API_KEY(또는 AIDUL_MCP_API_KEY)가 API_KEYS 중 하나인지 확인하세요.",
    "BACKEND_UNAVAILABLE": "MCP 서버가 백엔드에 연결하지 못했습니다. FastAPI 실행·AIDEUL_MCP_API_BASE_URL 을 확인하세요.",
}


@dataclass
class Row:
    """시나리오 결과 한 줄."""

    key: str
    sid: str
    source: str
    question: str
    expected: str
    verdict: str = ""          # OK | EXPECTED | FAIL
    code: str = ""
    items: int | None = None
    raw_format: str = ""
    cached: bool | None = None
    sample_keys: list[str] = field(default_factory=list)
    message: str = ""
    hint: str = ""


def _payload(result) -> dict:
    """도구 결과에서 dict 를 꺼냅니다."""
    if getattr(result, "structured_content", None):
        data = result.structured_content
        return data.get("result", data) if isinstance(data, dict) else {"result": data}
    text = "".join(getattr(c, "text", "") for c in result.content)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}


def _error(result) -> tuple[str, str]:
    """도구 오류 '[CODE] 메시지' 를 나눕니다."""
    text = "".join(getattr(c, "text", "") for c in result.content).strip()
    match = re.search(r"\[(\w+)\]\s*(.*)$", text, re.S)  # SDK 가 "Error executing tool …:" 을 앞에 붙임
    code, message = (match.group(1), match.group(2)) if match else ("TOOL_ERROR", text)
    if "API 키가 없거나 올바르지 않아요" in message:
        code = "MCP_AUTH"
    return code, message[:300]


async def run(only: str | None) -> int:
    """점검 실행."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server.server"], env=env, cwd=str(ROOT))
    rows: list[Row] = []
    try:
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            print("\n[0] openapi_sources — 백엔드가 키를 읽었는지(configured) 먼저 확인")
            src = await session.call_tool("openapi_sources", {})
            if src.is_error:
                code, message = _error(src)
                print(f"  ✘ {code}: {message}\n    → {FIX_HINTS.get(code, '')}")
                return 1
            data = _payload(src)
            sources = {s["source"]: s for s in data.get("sources", data.get("items", []))}
            for s in sources.values():
                print(f"  {'●' if s.get('configured') else '○'} {s['source']:<18} configured={s.get('configured')}")
            print("  (easylaw_search 는 키가 없어도 키 없이 호출하도록 되어 있어 항상 configured=True 로 보입니다)")

            for key, sid, source, query, question, expected, ok_codes in SCENARIOS:
                if only and key != only:
                    continue
                row = Row(KEY_ENV[key], sid, source, question, expected)
                res = await session.call_tool("openapi_query", {"source": source, "params": query})
                if res.is_error:
                    row.code, row.message = _error(res)
                    row.verdict = "EXPECTED" if row.code in ok_codes else "FAIL"
                    row.hint = FIX_HINTS.get(row.code, "")
                else:
                    body = _payload(res)
                    items = body.get("items") or []
                    row.items, row.raw_format, row.cached = len(items), body.get("raw_format", ""), body.get("cached")
                    row.sample_keys = sorted(items[0].keys())[:6] if items and isinstance(items[0], dict) else []
                    row.verdict = "OK" if items else "FAIL"
                    if not items:
                        row.code, row.hint = "EMPTY", "키는 통과했지만 결과가 0건입니다. 파라미터를 바꿔 다시 확인하세요."
                rows.append(row)
    except Exception:
        logger.exception("점검 실패 — 백엔드·MCP 설정을 확인하세요")
        return 1

    print("\n[1] 시나리오 결과")
    for r in rows:
        mark = {"OK": "✔", "EXPECTED": "△", "FAIL": "✘"}[r.verdict]
        detail = (f"{r.items}건 · {r.raw_format}{' · 캐시' if r.cached else ''} · 필드 {r.sample_keys}"
                  if r.verdict == "OK" else f"{r.code} {r.message}")
        print(f"  {mark} {r.sid} [{r.key}] {r.source:<17} {detail}")
        if r.hint and r.verdict != "OK":
            print(f"      → {r.hint}")
    print("\n[2] 키별 판정")
    for key in KEY_ENV.values():
        mine = [r for r in rows if r.key == key]
        if not mine:
            continue
        ok = any(r.verdict == "OK" for r in mine)
        print(f"  {'연동 확인' if ok else '연동 실패'} — {key} "
              f"(성공 {sum(r.verdict == 'PASS' for r in mine)} / 설정 전 {sum(r.verdict == 'EXPECTED' for r in mine)} "
              f"/ 실패 {sum(r.verdict == 'FAIL' for r in mine)})")
    out = ROOT / "reports" / "openapi_key_check.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps([asdict(r) for r in rows], ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n결과 저장: {out}")
    return 1 if any(r.verdict == "FAIL" for r in rows) else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="MCP ↔ Open API 키 연동 점검")
    parser.add_argument("--only", choices=sorted(KEY_ENV), default=None)
    raise SystemExit(asyncio.run(run(parser.parse_args().only)))
