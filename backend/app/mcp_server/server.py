"""아이들 에이전트 MCP 서버.

Claude Desktop·Claude Code·사내 챗봇 같은 MCP 클라이언트가 '오늘의 문장'과 '무슨 그림일까?'를
도구(tool)로 쓸 수 있게 합니다. 서버는 백엔드 REST API 를 대리 호출만 하므로
(입력 가드 → LangGraph → 출력 검증)이 웹 화면과 동일하게 적용됩니다.

실행:
    python -m app.mcp_server.server                          # stdio (Claude Desktop 등 로컬 클라이언트)
    python -m app.mcp_server.server --transport streamable-http --port 8765

설계 원칙
- 도구 이름·설명은 LLM 이 읽는 '계약'이므로 무엇을 하지 않는지도 적습니다(문구 생성 금지, 그림 평가 금지).
- 도구 입력은 MCP 쪽에서 한 번 더 검증합니다(형식·길이·화이트리스트). 최종 검증은 백엔드가 합니다.
- 그림 파일 경로 입력은 허용 디렉터리 안쪽만 받습니다(임의 파일 읽기·경로 조작 방지).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from app.mcp_server.backend_client import AidulApiClient, BackendError
from app.mcp_server.config import MCPSettings, get_mcp_settings
from app.rag.context import CRISIS_RESOURCES
from app.schemas.quotes import MESSAGE_LABELS, TOPIC_LABELS

logger = logging.getLogger("aidul.mcp")

QUOTE_ID = re.compile(r"^Q\d{3,5}$")
REC_ID = re.compile(r"^rec_[a-f0-9]{16}$")
SESSION_ID = re.compile(r"^drw_[a-f0-9]{16}$")
CONV_ID = re.compile(r"^[A-Za-z0-9_-]{4,40}$")
SOURCE_ID = re.compile(r"^[a-z0-9_]{3,30}$")
PARAM_KEY = re.compile(r"^[A-Za-z0-9_]{1,40}$")
IMAGE_MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}

INSTRUCTIONS = """아이들 에이전트 도구 모음입니다.
1) recommend_quote: 청소년 고민 요약을 넣으면 '등록된' 문장 1개와 선정 이유를 돌려줍니다. 문장을 새로 지어내지 마세요.
   결과 status 가 no_result 면 억지로 다른 문장을 붙이지 말고, safety_notice 가 있으면 그 안내를 먼저 전하세요.
   '다른 문장 보기'는 recent_quote_ids 에 이미 보여 준 ID 를 넣어 다시 호출하세요.
2) '무슨 그림일까?'는 말놀이입니다: drawing_start(첫 추측) → drawing_feedback(correct/wrong/hint/retry)
   → wrong 이면 AI 가 힌트를 부탁하니 아이 힌트를 hint 로, 힌트가 없으면 retry → (최대 3번) → drawing_reveal(아이가 정답)
   → AI 가 정답과 그림 속 단서를 이어 주고 마무리 질문(question)을 하면 아이 대답을 drawing_reflect 로 → 마무리.
   응답의 allowed_actions 에 있는 행동만 부르세요. 정답 여부는 아이가 정합니다. AI 말(message·question)을 그대로 전하고,
   그림 실력 평가나 심리·발달 해석은 하지 마세요. 그림 원본·파일명은 서버에 저장되지 않습니다.
3) openapi_* 도구는 공공 Open API(청소년·진로·법령 등)를 조회하며 XML 응답도 JSON 으로 돌려줍니다."""


class StaticTokenVerifier:
    """streamable-http 노출 시 사용하는 정적 Bearer 토큰 검증기(상수 시간 비교)."""

    def __init__(self, tokens: list[str], resource: str) -> None:
        """허용 토큰 목록을 받습니다."""
        self._tokens = [t.encode() for t in tokens]
        self._resource = resource

    async def verify_token(self, token: str) -> AccessToken | None:
        """토큰이 허용 목록에 있으면 AccessToken 을 반환합니다."""
        try:
            candidate = token.encode()
            ok = False
            for allowed in self._tokens:
                ok |= hmac.compare_digest(candidate, allowed)  # 조기 종료 없이 모두 비교
            if not ok:
                logger.warning("MCP Bearer 토큰 불일치")
                return None
            return AccessToken(token=token, client_id="aidul-mcp-client", scopes=["aidul"],
                               resource=self._resource)
        except Exception:
            logger.exception("MCP 토큰 검증 오류")
            return None


def _err(exc: BackendError) -> ToolError:
    """백엔드 오류를 MCP 도구 오류로 변환합니다."""
    return ToolError(f"[{exc.code}] {exc.message}")


def _check(pattern: re.Pattern[str], value: str, name: str) -> str:
    """식별자 형식을 검증합니다."""
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ToolError(f"{name} 형식이 올바르지 않아요.")
    return value


def _sniff_image(data: bytes) -> str:
    """매직 바이트로 PNG/JPEG 여부를 확인하고 MIME 타입을 돌려줍니다."""
    for magic, mime in IMAGE_MAGIC.items():
        if data.startswith(magic):
            return mime
    raise ToolError("PNG 또는 JPG 그림만 올릴 수 있어요.")


def load_image(settings: MCPSettings, image_base64: str | None, image_path: str | None) -> tuple[str, bytes, str]:
    """도구 입력에서 그림 바이트를 안전하게 꺼냅니다.

    - base64: 디코딩 전 길이로 먼저 크기를 제한합니다(메모리 고갈 방지).
    - 경로: AIDUL_MCP_IMAGE_DIR 안쪽 파일만 허용합니다(심볼릭 링크 해제 후 비교).
    """
    try:
        if bool(image_base64) == bool(image_path):
            raise ToolError("image_base64 와 image_path 중 하나만 넣어 주세요.")
        if image_base64:
            raw = image_base64.split(",", 1)[1] if image_base64.startswith("data:") else image_base64
            if len(raw) > settings.max_image_bytes * 4 // 3 + 8:
                raise ToolError(f"그림 파일이 너무 커요(최대 {settings.max_image_bytes // (1024 * 1024)}MB).")
            try:
                data = base64.b64decode(raw, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ToolError("base64 형식이 올바르지 않아요.") from exc
            mime = _sniff_image(data)
            return ("drawing.png" if mime == "image/png" else "drawing.jpg"), data, mime
        if settings.image_dir is None:
            raise ToolError("이 서버는 경로 입력을 허용하지 않아요. image_base64 로 보내 주세요.")
        base = settings.image_dir.resolve()
        target = (base / str(image_path)).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            raise ToolError("허용된 폴더 안의 그림 파일만 열 수 있어요.")
        if target.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
            raise ToolError("PNG 또는 JPG 그림만 올릴 수 있어요.")
        if target.stat().st_size > settings.max_image_bytes:
            raise ToolError(f"그림 파일이 너무 커요(최대 {settings.max_image_bytes // (1024 * 1024)}MB).")
        data = target.read_bytes()
        return target.name, data, _sniff_image(data)
    finally:
        logger.debug("그림 입력 처리 완료")


def build_server(settings: MCPSettings | None = None, api: AidulApiClient | None = None) -> MCPServer:
    """MCP 서버를 조립합니다(Factory Method). 테스트에서는 api 를 주입합니다."""
    settings = settings or get_mcp_settings()
    api = api or AidulApiClient(settings)

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[dict[str, Any]]:
        """서버 수명 동안 httpx 연결을 재사용하고 종료 시 닫습니다."""
        logger.info("MCP 서버 시작 — backend=%s", settings.api_base_url)
        try:
            yield {"api": api}
        finally:
            await api.aclose()
            logger.info("MCP 서버 종료")

    auth_kwargs: dict[str, Any] = {}
    tokens = settings.token_list()
    if settings.transport == "streamable-http" and tokens:
        auth_kwargs = {
            "token_verifier": StaticTokenVerifier(tokens, settings.public_url),
            "auth": AuthSettings(issuer_url=settings.public_url, resource_server_url=settings.public_url,
                                 required_scopes=["aidul"]),
        }

    mcp = MCPServer(name="aidul-agent", title="아이들 에이전트", version="1.0.0",
                    instructions=INSTRUCTIONS, lifespan=lifespan, **auth_kwargs)

    read_only = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                open_world_hint=False)
    stateful = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                               open_world_hint=False)

    # ── 오늘의 문장 ─────────────────────────────────────────
    @mcp.tool(title="오늘의 문장 추천", annotations=stateful)
    async def recommend_quote(
        summary: str,
        recent_quote_ids: list[str] | None = None,
        topic_tags: list[Literal["STUDY", "CAREER", "FRIEND", "FAMILY", "SELF", "EMOTION"]] | None = None,
        conversation_id: str | None = None,
    ) -> dict[str, Any]:
        """청소년의 고민·대화 요약에 맞는 '등록된' 문장 1개를 추천합니다.

        Args:
            summary: 고민 또는 대화 요약(2~1000자). 이름·연락처 같은 개인정보는 빼 주세요(넣어도 서버가 가립니다).
            recent_quote_ids: 최근에 이미 보여 준 문구 ID 목록(예: ["Q060"]). 같은 문장 반복을 막습니다.
            topic_tags: 선택 주제 태그(학업 STUDY·진로 CAREER·친구 FRIEND·가족 FAMILY·자기 이해 SELF·감정 EMOTION).
            conversation_id: 같은 대화에서 다시 열 때 재추천 없이 결과를 재사용하기 위한 ID.

        Returns:
            status(ok/no_result/blocked), quote(ID·원문·저자·작품·출처·번역 표기), reason(선정 이유),
            safety_notice(위기 신호 시 도움 기관), recommendation_id.
        """
        try:
            text = (summary or "").strip()
            if not 2 <= len(text) <= 1000:
                raise ToolError("summary 는 2~1000자로 넣어 주세요.")
            ids = [_check(QUOTE_ID, q, "recent_quote_ids") for q in (recent_quote_ids or [])][:30]
            payload: dict[str, Any] = {"summary": text, "recent_quote_ids": ids}
            if topic_tags:
                payload["topic_tags"] = list(dict.fromkeys(topic_tags))
            if conversation_id:
                payload["conversation_id"] = _check(CONV_ID, conversation_id, "conversation_id")
            return await api.recommend(payload)
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool recommend_quote 호출")

    @mcp.tool(title="저장된 추천 다시 보기", annotations=read_only)
    async def get_recommendation(recommendation_id: str) -> dict[str, Any]:
        """이미 만든 추천 결과를 재추천 없이 그대로 돌려줍니다(카드·리포트 재사용용).

        Args:
            recommendation_id: recommend_quote 결과의 recommendation_id(rec_로 시작).
        """
        try:
            return await api.get_recommendation(_check(REC_ID, recommendation_id, "recommendation_id"))
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool get_recommendation 호출")

    @mcp.tool(title="리포트에 연결", annotations=stateful)
    async def attach_to_report(recommendation_id: str) -> dict[str, Any]:
        """추천 결과를 리포트 미리보기에 연결합니다(같은 문장을 다시 고르지 않음).

        Args:
            recommendation_id: recommend_quote 결과의 recommendation_id.
        """
        try:
            return await api.create_report(_check(REC_ID, recommendation_id, "recommendation_id"))
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool attach_to_report 호출")

    @mcp.tool(title="문구 조회", annotations=read_only)
    async def get_quote(quote_id: str) -> dict[str, Any]:
        """등록 문구 1건(원문·저자·작품·출처·태그)을 조회합니다.

        Args:
            quote_id: 문구 ID(예: Q001).
        """
        try:
            return await api.get_quote(_check(QUOTE_ID, quote_id, "quote_id"))
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool get_quote 호출")

    @mcp.tool(title="문구 검색", annotations=read_only)
    async def search_quotes(
        keyword: str | None = None,
        topic: Literal["STUDY", "CAREER", "FRIEND", "FAMILY", "SELF", "EMOTION"] | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """키워드·주제로 등록 문구를 찾습니다. 추천이 아니라 목록 조회입니다.

        Args:
            keyword: 한글·영문·숫자 20자 이내 검색어.
            topic: 주제 코드.
            limit: 1~50.
        """
        try:
            if keyword is not None and not re.fullmatch(r"[0-9A-Za-z가-힣\s]{1,20}", keyword):
                raise ToolError("keyword 는 한글·영문·숫자 20자 이내로 넣어 주세요.")
            return await api.search_quotes(keyword, topic, max(1, min(int(limit), 50)))
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool search_quotes 호출")

    # ── 무슨 그림일까 ───────────────────────────────────────
    @mcp.tool(title="그림 놀이 시작", annotations=stateful)
    async def drawing_start(image_base64: str | None = None, image_path: str | None = None) -> dict[str, Any]:
        """아이 그림(PNG/JPG, 12MB 이하)을 보고 AI 가 첫 추측을 짧게 말합니다("와, 뭘 그린 걸까? …").

        그림 실력 평가·심리 해석은 하지 않으며, 그림 원본·파일명은 서버에 저장되지 않습니다.

        Args:
            image_base64: 그림 파일의 base64(또는 data:image/...;base64, URL).
            image_path: 서버에 설정된 허용 폴더(AIDUL_MCP_IMAGE_DIR) 안의 파일 이름.

        Returns:
            session_id, status(guessing/awaiting_hint/awaiting_reveal/reflecting/closed), message(AI 말),
            question(마무리 질문), allowed_actions(지금 부를 수 있는 행동), round/max_rounds(최대 3번).
        """
        try:
            filename, data, mime = load_image(settings, image_base64, image_path)
            return await api.drawing_start(filename, data, mime)
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool drawing_start 호출")

    @mcp.tool(title="그림 놀이 반응", annotations=stateful)
    async def drawing_feedback(session_id: str, feedback: Literal["correct", "wrong", "hint", "retry"],
                               hint_text: str | None = None) -> dict[str, Any]:
        """아이의 반응을 전달합니다: 맞았어 correct / 아니야 wrong(→ AI 가 힌트를 부탁) / 힌트 hint / 힌트 없이 다시 retry.

        Args:
            session_id: drawing_start 결과의 session_id.
            feedback: correct·wrong·hint·retry 중 하나(응답의 allowed_actions 안에서). 정답 여부는 아이가 정합니다.
            hint_text: feedback 이 hint 일 때 아이가 준 힌트(100자 이내).
        """
        try:
            if feedback == "hint" and not (hint_text or "").strip():
                raise ToolError("힌트 내용을 hint_text 에 넣어 주세요.")
            if hint_text and len(hint_text) > 100:
                raise ToolError("힌트는 100자 이내로 넣어 주세요.")
            return await api.drawing_feedback(_check(SESSION_ID, session_id, "session_id"), feedback, hint_text)
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool drawing_feedback 호출")

    @mcp.tool(title="정답 알려 주기", annotations=stateful)
    async def drawing_reveal(session_id: str, answer_text: str) -> dict[str, Any]:
        """아이가 그린 것을 알려 줍니다. AI 가 그림 속 단서와 이어 주고("아~ ○○를 그린 거였구나! …") 마무리 질문을 합니다.

        Args:
            session_id: 놀이 세션 ID.
            answer_text: 아이가 알려 준 정답(100자 이내, 대상·장면·상상 이야기 모두 그대로).
        """
        try:
            answer = (answer_text or "").strip()
            if not 1 <= len(answer) <= 100:
                raise ToolError("정답은 1~100자로 넣어 주세요.")
            return await api.drawing_reveal(_check(SESSION_ID, session_id, "session_id"), answer)
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool drawing_reveal 호출")

    @mcp.tool(title="마무리 질문 대답", annotations=stateful)
    async def drawing_reflect(session_id: str, answer_text: str | None = None, skip: bool = False) -> dict[str, Any]:
        """마무리 질문(마음에 드는 부분 / 그릴 때 기분)에 대한 아이의 대답을 전합니다. 말하기 싫으면 skip=True.

        Args:
            session_id: 놀이 세션 ID.
            answer_text: 아이의 대답(100자 이내).
            skip: '다음에 말할래'.
        """
        try:
            answer = (answer_text or "").strip()
            if len(answer) > 100:
                raise ToolError("대답은 100자 이내로 넣어 주세요.")
            return await api.drawing_reflect(_check(SESSION_ID, session_id, "session_id"), answer or None, skip or not answer)
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool drawing_reflect 호출")

    @mcp.tool(title="그림 놀이 끝내기", annotations=stateful)
    async def drawing_end(session_id: str) -> dict[str, Any]:
        """놀이를 마무리 말과 함께 끝내고 세션 정보를 정리합니다.

        Args:
            session_id: 놀이 세션 ID.
        """
        try:
            return await api.drawing_end(_check(SESSION_ID, session_id, "session_id"))
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool drawing_end 호출")

    # ── 공공 Open API ──────────────────────────────────────
    @mcp.tool(title="공공 Open API 목록", annotations=read_only)
    async def openapi_sources() -> dict[str, Any]:
        """연동된 공공 Open API 13종의 이름·설명·허용 파라미터를 돌려줍니다."""
        try:
            return await api.openapi_sources()
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool openapi_sources 호출")

    @mcp.tool(title="공공 Open API 조회",
              annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                                          open_world_hint=True))
    async def openapi_query(source: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """공공 Open API 를 조회합니다. XML 응답도 JSON 으로 변환해 돌려줍니다.

        Args:
            source: openapi_sources 의 source 값(예: youth_center, careernet, law_search, lifelaw_qna).
            params: 소스별 허용 파라미터. 예) youth_center {"ctpvNm": "서울", "numOfRows": "3"},
                law_search {"target": "law", "query": "청소년보호법"}, kosis_list {"vwCd": "MT_ZTITLE", "parentListId": "A"},
                careernet {"kind": "jobs", "searchJobNm": "간호사"}, easylaw_search {"kind": "keyword", "txtQuery": "청소년"},
                kececp_stats {"stat": "height"}. 서비스 키는 서버가 넣습니다.
        """
        try:
            clean: dict[str, str] = {}
            for key, value in (params or {}).items():
                if not PARAM_KEY.fullmatch(str(key)) or len(str(value)) > 200:
                    raise ToolError(f"허용되지 않는 파라미터예요: {str(key)[:40]}")
                if key.lower() in {"servicekey", "apikey", "oc", "authkey"}:
                    raise ToolError("인증 키는 넣지 마세요. 서버가 안전하게 붙입니다.")
                clean[str(key)] = str(value)
            return await api.openapi_fetch(_check(SOURCE_ID, source, "source"), clean)
        except BackendError as exc:
            raise _err(exc) from exc
        finally:
            logger.info("tool openapi_query 호출 source=%s", source)

    # ── 리소스·프롬프트 ────────────────────────────────────
    @mcp.resource("aidul://labels", name="labels", title="태그 라벨", mime_type="application/json")
    def labels() -> dict[str, Any]:
        """주제·메시지 태그 코드와 한글 라벨."""
        return {"topics": TOPIC_LABELS, "messages": MESSAGE_LABELS}

    @mcp.resource("aidul://safety/resources", name="safety_resources", title="도움 기관 안내",
                  mime_type="application/json")
    def safety_resources() -> list[dict[str, str]]:
        """위기 신호가 있을 때 먼저 안내할 상담·신고 기관."""
        return CRISIS_RESOURCES

    @mcp.prompt(title="오늘의 문장 전달 방법")
    def deliver_quote(student_name_hidden: str = "학생") -> str:
        """추천 결과를 아이에게 전할 때 지킬 말투 지침."""
        return (f"{student_name_hidden}에게 recommend_quote 결과를 전할 때: 1) 원문을 고치지 말고 저자·작품을 함께 적기, "
                "2) 선정 이유는 1~2문장으로 공감 먼저, 3) no_result 면 '지금 고민에 딱 맞는 문장을 찾지 못했어'라고 솔직히 말하기, "
                "4) safety_notice 가 있으면 문장보다 도움 기관 안내를 먼저 하기, 5) 훈계·진단하지 않기.")

    return mcp


def main(argv: list[str] | None = None) -> None:
    """CLI 진입점."""
    parser = argparse.ArgumentParser(description="아이들 에이전트 MCP 서버")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    settings = get_mcp_settings()
    overrides = {k: v for k, v in {"transport": args.transport, "host": args.host, "port": args.port}.items() if v}
    if overrides:
        settings = settings.model_copy(update=overrides)
    # stdio 에서는 stdout 이 프로토콜 채널이므로 로그는 반드시 stderr 로 보냅니다.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        if settings.transport == "streamable-http":
            if settings.host not in {"127.0.0.1", "localhost"} and not settings.token_list():
                raise SystemExit("외부에 열려면 AIDUL_MCP_ACCESS_TOKENS 를 설정해야 합니다.")
            build_server(settings).run("streamable-http", host=settings.host, port=settings.port)
        else:
            build_server(settings).run("stdio")
    except KeyboardInterrupt:
        logger.info("사용자 중단")
    finally:
        logger.info("MCP 서버 프로세스 종료")


if __name__ == "__main__":
    main()
