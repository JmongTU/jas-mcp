"""MCP 서버와 도구 정의.

원칙: 도구는 '조회'만 한다. LLM 은 추천만 하고, 최종 확정은 항상 관리자 승인.
표준사전은 프로젝트마다 다르므로 도구는 MCP 요청 헤더(X-Project-Id)의 프로젝트 기준으로 조회한다.
도구 인자가 아니라 헤더로 받아서 LLM 이 다른 프로젝트를 조회할 수 없다. (헤더는 추천 API 가 CLI 설정에 넣는다)
도구 호출마다 한 줄 로그를 남긴다. rid 는 추천 요청 ID(X-Request-Id)로, recommend.py 의 추천 · CLI 실행 로그와 이어진다.
"""

import hmac
import logging
import re
import time
from typing import Annotated, Any

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse

from jas_mcp import db, queries
from jas_mcp.config import Settings
from jas_mcp.recommend import PROJECT_HEADER, REQUEST_HEADER, TOKEN_HEADER, Recommender

log = logging.getLogger(__name__)

# 로그에 그대로 남겨도 되는 요청 ID 형식 (줄바꿈 등으로 로그를 꾸미지 못하게)
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,64}")

# 회의록 7회차 기준: 유사도 0.2 미만은 '참고'로만 표시
SIMILARITY_REFERENCE_THRESHOLD = 0.2

# 공공 표준 사용처(public_usage)는 참고용이라 몇 건만 보여준다
PUBLIC_USAGE_LIMIT = 5

mcp = MCPServer(
    name="jas-mcp",
    version="0.1.0",
    instructions=(
        "통합 데이터 표준사전의 표준 단어를 조회하는 도구 모음입니다. "
        "기후부(MCEE), 환경공단(KECO), 행정안전부(MOIS), 2차(HWIS2) 공통 표준과 프로젝트 자체 표준(JAS)을 이 우선순위로 조회합니다. "
        "새 용어를 추천할 때는 반드시 find_existing_words 로 기존 표준 단어 조합을 먼저 확인하고, "
        "새 약어를 만들었다면 check_abbr_duplicate 로 중복이 없는지 확인한 뒤 추천하세요."
    ),
)

_READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

KoName = Annotated[str, Field(min_length=1, max_length=100, description="한글명 (예: 고객번호)")]
ProjectId = Annotated[int, Field(ge=1, description="표준사전을 조회할 프로젝트 ID")]


class StdWord(BaseModel):
    word_id: str = Field(description="표준 단어 ID")
    word_nm: str = Field(description="한글 단어명")
    eng_nm: str = Field(description="영문명")
    eng_abbr_nm: str = Field(description="영문 약어명")


class RefWord(StdWord):
    sources: list[str] = Field(
        description="이 단어 · 약어를 쓰는 사전, 우선순위 순 (MCEE 기후부, KECO 환경공단, MOIS 행정안전부, HWIS2 2차, JAS 자체 표준)"
    )


class SimilarWord(RefWord):
    score: float = Field(description="pg_trgm 유사도 (0~1)")
    reference_only: bool = Field(description=f"유사도 {SIMILARITY_REFERENCE_THRESHOLD} 미만이면 참고용")


class AbbrCheckResult(BaseModel):
    abbr: str
    duplicated: bool = Field(description="자체 표준(JAS)에서 이미 쓰는 약어면 true")
    existing: list[StdWord] = Field(description="같은 약어를 쓰는 자체 표준 단어")
    public_usage: list[RefWord] = Field(
        description="같은 약어를 쓰는 공통 표준(기후부 · 환경공단 · 행정안전부 · 2차) 단어. 중복 판정에는 쓰지 않으며, 뜻이 같으면 재사용 근거가 된다"
    )


def fetch_ref_words(sql: str, params: dict, sources: tuple[str, ...] = queries.SOURCES) -> list[dict]:
    """여러 사전을 묶어 조회한다. sources 는 우선순위 순으로 정렬해 돌려준다."""
    rows = db.fetch_all(sql, {**params, "sources": list(sources)})
    for row in rows:
        row["sources"] = sorted(row["sources"], key=sources.index)
    return rows


def _header(ctx: Context, name: str) -> str:
    headers = ctx.headers or {}
    return next((v for k, v in headers.items() if k.lower() == name.lower()), "")


def _check_token(ctx: Context) -> None:
    """RECOMMEND_API_TOKEN 이 있으면 /mcp 도구도 같은 값의 X-Internal-Token 헤더가 있어야 한다 (CLI 는 --mcp-config 헤더로 싣는다)"""
    if _recommend_api_token is not None and not hmac.compare_digest(_header(ctx, TOKEN_HEADER), _recommend_api_token):
        raise ToolError("인증 실패")


def project_id_of(ctx: Context) -> int:
    """MCP 요청 헤더의 프로젝트 ID. 없으면 다른 프로젝트 표준이 섞이지 않도록 조회하지 않는다.
    모든 도구가 먼저 부르므로 내부 토큰도 여기서 확인한다."""
    _check_token(ctx)
    value = _header(ctx, PROJECT_HEADER)
    if not value.isdigit() or int(value) < 1:
        raise ToolError(f"{PROJECT_HEADER} 헤더에 프로젝트 ID 가 필요합니다.")
    return int(value)


def request_id_of(ctx: Context) -> str:
    """도구 로그를 추천 요청과 잇는 요청 ID. 없거나 형식이 맞지 않으면 '-'"""
    value = _header(ctx, REQUEST_HEADER)
    return value if _REQUEST_ID.fullmatch(value) else "-"


def _log_tool(tool: str, ctx: Context, project_id: int, started: float, **fields: Any) -> None:
    """도구 호출 한 줄 로그. 인자는 신청 한글명 · 약어 정도라 그대로 남긴다 (문자열은 repr 로 줄바꿈 방지)"""
    detail = " ".join(f"{k}={v!r}" if isinstance(v, str) else f"{k}={v}" for k, v in fields.items())
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    log.info("tool=%s rid=%s project=%s %s %dms", tool, request_id_of(ctx), project_id, detail, elapsed_ms)


@mcp.tool(title="기존 표준 단어 조회", annotations=_READ_ONLY)
def find_existing_words(ko_name: KoName, ctx: Context, limit: Annotated[int, Field(ge=1, le=20)] = 10) -> list[RefWord]:
    """신청 한글명을 구성하는 기존 표준 단어를 공통 표준 · 자체 표준 사전에서 조회한다.

    예: '고객번호' → '고객(CUST)', '번호(NO)'.
    추천 시에는 여기서 나온 기존 단어 조합을 새 단어보다 우선한다.
    같은 단어가 사전마다 다른 약어로 나오면 sources 우선순위가 높은 쪽을 쓴다.
    """
    started = time.perf_counter()
    project_id = project_id_of(ctx)
    rows = fetch_ref_words(queries.FIND_WORDS_IN_NAME, {"ko_name": ko_name, "limit": limit, "project_id": project_id})
    _log_tool("find_existing_words", ctx, project_id, started, ko_name=ko_name, rows=len(rows))
    return [RefWord(**row) for row in rows]


@mcp.tool(title="약어 중복 확인", annotations=_READ_ONLY)
def check_abbr_duplicate(
    abbr: Annotated[str, Field(min_length=1, max_length=50, description="검사할 영문 약어 (예: CUST_NO)")],
    ctx: Context,
) -> AbbrCheckResult:
    """새로 만든 영문 약어가 이 프로젝트 자체 표준 단어의 약어와 겹치는지 확인한다 (대소문자 무시).

    duplicated 가 true 인 약어는 추천 결과에 넣지 않는다.
    public_usage 에 뜻이 다른 단어가 있으면 혼동을 피하도록 다른 약어를 고려한다.
    """
    started = time.perf_counter()
    project_id = project_id_of(ctx)
    rows = db.fetch_all(queries.FIND_JAS_BY_ABBR, {"abbr": abbr, "project_id": project_id})
    public = fetch_ref_words(
        queries.FIND_ACTIVE_BY_ABBR,
        {"abbr": abbr, "limit": PUBLIC_USAGE_LIMIT, "project_id": project_id},
        queries.PUBLIC_SOURCES,
    )
    _log_tool("check_abbr_duplicate", ctx, project_id, started, abbr=abbr, duplicated=bool(rows), public=len(public))
    return AbbrCheckResult(
        abbr=abbr,
        duplicated=bool(rows),
        existing=[StdWord(**row) for row in rows],
        public_usage=[RefWord(**row) for row in public],
    )


@mcp.tool(title="유사어 조회", annotations=_READ_ONLY)
def find_similar_words(keyword: KoName, ctx: Context, limit: Annotated[int, Field(ge=1, le=20)] = 5) -> list[SimilarWord]:
    """pg_trgm 유사도 기준으로 비슷한 기존 표준 단어를 공통 표준 · 자체 표준 사전에서 상위 N건 조회한다.

    reference_only 가 true 인 결과는 유사도가 낮으므로 참고로만 쓴다.
    """
    started = time.perf_counter()
    project_id = project_id_of(ctx)
    rows = fetch_ref_words(queries.FIND_SIMILAR, {"keyword": keyword, "limit": limit, "project_id": project_id})
    _log_tool("find_similar_words", ctx, project_id, started, keyword=keyword, rows=len(rows))
    return [
        SimilarWord(**row, reference_only=row["score"] < SIMILARITY_REFERENCE_THRESHOLD)
        for row in rows
    ]


class RecommendRequest(BaseModel):
    koName: KoName
    projectId: ProjectId


_recommender: Recommender | None = None
_recommend_api_token: str | None = None


async def lookup_jas_abbr(abbr: str, project_id: int) -> list[dict]:
    """약어 중복 판정용 : 약어를 쓰는 이 프로젝트 자체 표준 단어, 폐기예정 포함 (check_abbr_duplicate 도구와 같은 쿼리)"""
    params = {"abbr": abbr, "project_id": project_id}
    return await anyio.to_thread.run_sync(db.fetch_all, queries.FIND_JAS_BY_ABBR, params)


async def lookup_basis_abbr(abbr: str, project_id: int) -> list[dict]:
    """basedOn 검증용 : 약어를 쓰는 공통 표준 · 이 프로젝트 자체 표준 단어, 폐기예정 · 폐기 제외"""
    params = {"abbr": abbr, "limit": 1, "project_id": project_id}
    return await anyio.to_thread.run_sync(fetch_ref_words, queries.FIND_ACTIVE_BY_ABBR, params)


def setup_recommender(settings: Settings) -> None:
    global _recommender, _recommend_api_token
    _recommender = Recommender(
        mcp_url=settings.mcp_server_url,
        jas_abbr_lookup=lookup_jas_abbr,
        basis_abbr_lookup=lookup_basis_abbr,
        model=settings.claude_model,
        effort=settings.claude_effort,
        deadline_sec=settings.recommend_deadline_sec,
        auth=settings.claude_auth,
        cli_path=settings.claude_cli_path,
        max_concurrency=settings.recommend_max_concurrency,
        internal_token=settings.recommend_api_token,
    )
    _recommend_api_token = settings.recommend_api_token
    if _recommend_api_token is None:
        log.warning("RECOMMEND_API_TOKEN 이 없어 /recommend 와 /mcp 를 인증 없이 엽니다. 이 PC(127.0.0.1)에서만 쓰세요.")
    if settings.claude_auth == "subscription":
        log.warning(
            "CLAUDE_AUTH=subscription : 이 PC 에 로그인된 Claude 구독으로 추천합니다. "
            "본인 개발 · 테스트 전용이며, 다른 사용자가 쓰는 서버에서는 api_key 로 실행하세요."
        )
    log.info("AI 추천 : Claude Code CLI(%s) auth=%s mcp=%s", settings.claude_cli_path, settings.claude_auth, settings.mcp_server_url)


@mcp.custom_route("/recommend", methods=["POST"], include_in_schema=False)
async def recommend(request: Request) -> JSONResponse:
    """BE 가 호출하는 AI 추천 API. 성공·실패 모두 200 으로 응답하고 status 로 구분한다."""
    if _recommender is None:
        return JSONResponse({"message": "추천 기능이 초기화되지 않았습니다."}, status_code=503)
    if _recommend_api_token is not None and not hmac.compare_digest(
        request.headers.get("X-Internal-Token", ""), _recommend_api_token
    ):
        return JSONResponse({"message": "인증 실패"}, status_code=401)

    try:
        body = RecommendRequest.model_validate_json(await request.body())
    except ValidationError as e:
        # input · ctx 는 빼고 돌려준다 (깨진 JSON 이면 input 이 bytes 라 응답을 만들 수 없다)
        errors = e.errors(include_url=False, include_input=False, include_context=False)
        return JSONResponse({"message": "요청 형식이 올바르지 않습니다.", "errors": errors}, status_code=400)

    result = await _recommender.recommend(body.koName, body.projectId)
    return JSONResponse(result.model_dump(mode="json"))


@mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
async def health(_: Request) -> JSONResponse:
    try:
        await anyio.to_thread.run_sync(db.fetch_all, "SELECT 1", {})
    except Exception:  # noqa: BLE001 - 원인(접속 주소 · 계정이 들어 있을 수 있음)은 로그에만 남긴다
        log.exception("헬스체크 : DB 연결 실패")
        return JSONResponse({"status": "down", "db": "error"}, status_code=503)
    return JSONResponse({"status": "ok"})
