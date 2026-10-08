"""MCP 서버와 도구 정의.

원칙: 도구는 '조회'만 한다. LLM 은 추천만 하고, 최종 확정은 항상 관리자 승인.
"""

import hmac
import logging
from typing import Annotated

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse

from jas_mcp import db, queries
from jas_mcp.config import Settings
from jas_mcp.recommend import Recommender

log = logging.getLogger(__name__)

# 회의록 7회차 기준: 유사도 0.2 미만은 '참고'로만 표시
SIMILARITY_REFERENCE_THRESHOLD = 0.2

mcp = MCPServer(
    name="jas-mcp",
    version="0.1.0",
    instructions=(
        "통합 데이터 표준사전의 표준 단어를 조회하는 도구 모음입니다. "
        "새 용어를 추천할 때는 반드시 find_existing_words 로 기존 표준 단어 조합을 먼저 확인하고, "
        "새 약어를 만들었다면 check_abbr_duplicate 로 중복이 없는지 확인한 뒤 추천하세요."
    ),
)

_READ_ONLY = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

KoName = Annotated[str, Field(min_length=1, max_length=100, description="한글명 (예: 고객번호)")]


class StdWord(BaseModel):
    word_id: str = Field(description="표준 단어 ID")
    word_nm: str = Field(description="한글 단어명")
    eng_nm: str = Field(description="영문명")
    eng_abbr_nm: str = Field(description="영문 약어명")


class SimilarWord(StdWord):
    score: float = Field(description="pg_trgm 유사도 (0~1)")
    reference_only: bool = Field(description=f"유사도 {SIMILARITY_REFERENCE_THRESHOLD} 미만이면 참고용")


class AbbrCheckResult(BaseModel):
    abbr: str
    duplicated: bool = Field(description="이미 사용 중인 약어면 true")
    existing: list[StdWord] = Field(description="같은 약어를 쓰는 기존 표준 단어")


@mcp.tool(title="기존 표준 단어 조회", annotations=_READ_ONLY)
def find_existing_words(ko_name: KoName, limit: Annotated[int, Field(ge=1, le=20)] = 10) -> list[StdWord]:
    """신청 한글명을 구성하는 기존 표준 단어를 조회한다.

    예: '고객번호' → '고객(CUST)', '번호(NO)'.
    추천 시에는 여기서 나온 기존 단어 조합을 새 단어보다 우선한다.
    """
    rows = db.fetch_all(queries.FIND_WORDS_IN_NAME, {"ko_name": ko_name, "limit": limit})
    return [StdWord(**row) for row in rows]


@mcp.tool(title="약어 중복 확인", annotations=_READ_ONLY)
def check_abbr_duplicate(
    abbr: Annotated[str, Field(min_length=1, max_length=50, description="검사할 영문 약어 (예: CUST_NO)")],
) -> AbbrCheckResult:
    """새로 만든 영문 약어가 기존 표준 단어의 약어와 겹치는지 확인한다 (대소문자 무시).

    duplicated 가 true 인 약어는 추천 결과에 넣지 않는다.
    """
    rows = db.fetch_all(queries.FIND_BY_ABBR, {"abbr": abbr})
    return AbbrCheckResult(abbr=abbr, duplicated=bool(rows), existing=[StdWord(**row) for row in rows])


@mcp.tool(title="유사어 조회", annotations=_READ_ONLY)
def find_similar_words(keyword: KoName, limit: Annotated[int, Field(ge=1, le=20)] = 5) -> list[SimilarWord]:
    """pg_trgm 유사도 기준으로 비슷한 기존 표준 단어를 상위 N건 조회한다.

    reference_only 가 true 인 결과는 유사도가 낮으므로 참고로만 쓴다.
    """
    rows = db.fetch_all(queries.FIND_SIMILAR, {"keyword": keyword, "limit": limit})
    return [
        SimilarWord(**row, reference_only=row["score"] < SIMILARITY_REFERENCE_THRESHOLD)
        for row in rows
    ]


class RecommendRequest(BaseModel):
    koName: KoName


_recommender: Recommender | None = None
_recommend_api_token: str | None = None


def setup_recommender(settings: Settings) -> None:
    global _recommender, _recommend_api_token
    _recommender = Recommender(
        settings.mcp_server_url or mcp,
        model=settings.claude_model,
        effort=settings.claude_effort,
        deadline_sec=settings.recommend_deadline_sec,
    )
    _recommend_api_token = settings.recommend_api_token
    if _recommend_api_token is None:
        log.warning("RECOMMEND_API_TOKEN 이 없어 /recommend 를 인증 없이 엽니다. 내부망에서만 쓰세요.")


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
        return JSONResponse({"message": "요청 형식이 올바르지 않습니다.", "errors": e.errors(include_url=False)}, status_code=400)

    result = await _recommender.recommend(body.koName)
    return JSONResponse(result.model_dump(mode="json"))


@mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
async def health(_: Request) -> JSONResponse:
    try:
        await anyio.to_thread.run_sync(db.fetch_all, "SELECT 1", {})
    except Exception as e:  # noqa: BLE001 - 헬스체크는 원인만 알려주면 된다
        return JSONResponse({"status": "down", "db": str(e)}, status_code=503)
    return JSONResponse({"status": "ok"})
