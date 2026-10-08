"""AI 추천 (MCP 호스트).

Claude API 를 호출하고, Claude 가 요청한 도구는 MCP 클라이언트로 이 서버(또는 MCP_SERVER_URL)에서 실행한다.

외부(Claude API)로 나가는 데이터는 신청 한글명과 도구가 조회한 표준 단어 목록뿐이다.
사용자 정보·업무 데이터는 보내지 않는다.
"""

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import anthropic
import anyio
from mcp import Client
from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field, ValidationError

log = logging.getLogger(__name__)

# 한 번의 추천에서 Claude 가 도구를 부를 수 있는 최대 왕복 횟수
MAX_TOOL_ROUNDS = 6
# 형식/규칙 위반 시 재시도 횟수 (회의록: 1회)
MAX_RETRIES = 1

SYSTEM_PROMPT = """\
당신은 통합 데이터 표준사전의 표준 단어·용어 추천 도우미입니다.
사용자가 한글명을 주면 영문명과 영문 약어를 하나 추천합니다.

규칙:
1. 먼저 find_existing_words 로 한글명을 구성하는 기존 표준 단어를 확인합니다. 기존 단어의 약어를 조합할 수 있으면 반드시 그 조합을 씁니다. (예: 고객(CUST) + 번호(NO) → CUST_NO)
2. 기존 단어로 표현할 수 없는 부분만 새 약어를 만듭니다. 새 약어를 만들었으면 check_abbr_duplicate 로 중복이 아닌지 확인하고, 중복이면 다른 약어를 만듭니다.
3. 약어는 영문 대문자로 시작하고 영문 대문자, 숫자, 밑줄(_)만 씁니다.
4. basedOn 에는 근거로 쓴 기존 표준 단어의 약어만 넣습니다. 새로 만든 약어는 넣지 않습니다.
5. reason 은 한국어 한두 문장으로 어떤 기존 단어를 근거로 했는지 설명합니다.
"""

# Claude 응답 형식 (output_config.format 으로 강제)
RECOMMENDATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "koName": {"type": "string", "description": "신청 한글명"},
        "enName": {"type": "string", "description": "영문명"},
        "abbr": {"type": "string", "description": "영문 약어"},
        "reason": {"type": "string", "description": "추천 근거 (한국어)"},
        "basedOn": {"type": "array", "items": {"type": "string"}, "description": "근거로 쓴 기존 표준 단어 약어"},
    },
    "required": ["koName", "enName", "abbr", "reason", "basedOn"],
    "additionalProperties": False,
}

FailReason = Literal["TIMEOUT", "INVALID_RESPONSE", "REFUSED", "API_ERROR"]


class Recommendation(BaseModel):
    koName: str = Field(min_length=1, max_length=100)
    enName: str = Field(min_length=1, max_length=200)
    abbr: str = Field(min_length=1, max_length=50, pattern=r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
    reason: str = Field(min_length=1, max_length=500)
    basedOn: list[str] = Field(max_length=10)


class RecommendMeta(BaseModel):
    """BE 호출 로그 테이블에 남길 정보."""

    model: str
    attempts: int
    toolCalls: list[str]
    inputTokens: int
    outputTokens: int
    elapsedMs: int


class RecommendResult(BaseModel):
    status: Literal["OK", "FAILED"]
    recommendation: Recommendation | None = None
    failReason: FailReason | None = None
    message: str | None = None
    meta: RecommendMeta


class _Failed(Exception):
    def __init__(self, reason: FailReason, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message


class _RuleViolation(Exception):
    pass


@dataclass
class _Stats:
    attempts: int = 0
    tool_calls: list[str] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class Recommender:
    def __init__(
        self,
        mcp_target: MCPServer | str,
        *,
        model: str,
        effort: str,
        deadline_sec: float,
        client: anthropic.AsyncAnthropic | None = None,
    ):
        # mcp_target: 같은 프로세스의 MCPServer 면 in-memory 로, URL 이면 streamable-http 로 붙는다.
        self._mcp_target = mcp_target
        self._model = model
        self._effort = effort
        self._deadline_sec = deadline_sec
        # 전체 시간은 deadline 으로 자르므로 SDK 재시도는 1회만
        self._client = client or anthropic.AsyncAnthropic(max_retries=1)

    async def recommend(self, ko_name: str) -> RecommendResult:
        started = time.monotonic()
        stats = _Stats()
        try:
            with anyio.fail_after(self._deadline_sec):
                rec = await self._run(ko_name, stats)
            return RecommendResult(status="OK", recommendation=rec, meta=self._meta(stats, started))
        except TimeoutError:
            failure = _Failed("TIMEOUT", f"AI 추천이 {self._deadline_sec:g}초 안에 끝나지 않았습니다.")
        except _Failed as e:
            failure = e
        except anthropic.RateLimitError:
            log.warning("Claude API 요청 한도 초과")
            failure = _Failed("API_ERROR", "AI 요청이 많아 잠시 후 다시 시도해 주세요.")
        except anthropic.APIStatusError as e:
            log.error("Claude API 오류 status=%s request_id=%s: %s", e.status_code, e.request_id, e.message)
            failure = _Failed("API_ERROR", "AI 서비스 호출에 실패했습니다.")
        except anthropic.APIConnectionError as e:
            log.error("Claude API 연결 실패: %s", e)
            failure = _Failed("API_ERROR", "AI 서비스에 연결하지 못했습니다.")

        log.info("추천 실패 ko_name=%s reason=%s attempts=%d", ko_name, failure.reason, stats.attempts)
        return RecommendResult(
            status="FAILED", failReason=failure.reason, message=failure.message, meta=self._meta(stats, started)
        )

    async def _run(self, ko_name: str, stats: _Stats) -> Recommendation:
        error: Exception
        async with Client(self._mcp_target) as mcp_client:
            try:
                return await self._recommend_with(mcp_client, ko_name, stats)
            except Exception as e:  # noqa: BLE001
                # Client 안에서 던지면 TaskGroup 이 ExceptionGroup 으로 감싸므로, 블록을 나간 뒤 다시 던진다
                error = e
        raise error

    async def _recommend_with(self, mcp_client: Client, ko_name: str, stats: _Stats) -> Recommendation:
        tools = [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
            for t in (await mcp_client.list_tools()).tools
        ]
        messages: list[dict[str, Any]] = [{"role": "user", "content": f"신청 한글명: {ko_name}"}]

        for attempt in range(1, MAX_RETRIES + 2):
            stats.attempts = attempt
            text = await self._converse(mcp_client, tools, messages, stats)
            try:
                rec = Recommendation.model_validate_json(text)
                rec = rec.model_copy(update={"koName": ko_name})
                await self._check_rules(mcp_client, rec, ko_name)
                return rec
            except (ValidationError, _RuleViolation) as e:
                problem = _describe(e)
                log.info("추천 응답 검증 실패 attempt=%d: %s", attempt, problem)
                if attempt > MAX_RETRIES:
                    raise _Failed("INVALID_RESPONSE", f"AI 추천 결과가 규칙에 맞지 않습니다: {problem}") from e
                messages.append(
                    {"role": "user", "content": f"응답이 규칙에 맞지 않습니다: {problem}\n규칙을 지켜 다시 추천하세요."}
                )

        raise AssertionError("unreachable")

    async def _converse(
        self, mcp_client: Client, tools: list[dict[str, Any]], messages: list[dict[str, Any]], stats: _Stats
    ) -> str:
        """Claude 가 도구 호출을 끝내고 최종 JSON 을 낼 때까지 대화를 이어간다."""
        for _ in range(MAX_TOOL_ROUNDS):
            response = await self._client.beta.messages.create(
                model=self._model,
                max_tokens=16000,
                system=SYSTEM_PROMPT,
                tools=tools,
                messages=messages,
                output_config={
                    "effort": self._effort,
                    "format": {"type": "json_schema", "schema": RECOMMENDATION_SCHEMA},
                },
                # 정책상 거절되면 서버가 권장 모델로 자동 재시도
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            stats.input_tokens += response.usage.input_tokens
            stats.output_tokens += response.usage.output_tokens

            if response.stop_reason == "refusal":
                raise _Failed("REFUSED", "AI 가 이 요청에 대한 추천을 거절했습니다.")
            if response.stop_reason == "max_tokens":
                raise _Failed("INVALID_RESPONSE", "AI 응답이 너무 길어 중단되었습니다.")

            # thinking 블록 등을 포함한 content 를 그대로 이어 붙여야 다음 요청이 유효하다
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "tool_use":
                results = []
                for block in response.content:
                    if block.type == "tool_use":
                        stats.tool_calls.append(block.name)
                        results.append(await _call_tool(mcp_client, block.id, block.name, block.input))
                messages.append({"role": "user", "content": results})
                continue

            return "".join(b.text for b in response.content if b.type == "text")

        raise _Failed("INVALID_RESPONSE", "AI 가 도구를 너무 많이 호출했습니다.")

    async def _check_rules(self, mcp_client: Client, rec: Recommendation, ko_name: str) -> None:
        """LLM 이 기존 표준을 어기지 않았는지 서버에서 한 번 더 확인한다."""
        dup = await _call_tool_json(mcp_client, "check_abbr_duplicate", {"abbr": rec.abbr})
        others = [w["word_nm"] for w in dup["existing"] if w["word_nm"] != ko_name]
        if others:
            raise _RuleViolation(f"약어 {rec.abbr} 는 이미 '{others[0]}' 의 약어입니다.")

        for abbr in rec.basedOn:
            found = await _call_tool_json(mcp_client, "check_abbr_duplicate", {"abbr": abbr})
            if not found["duplicated"]:
                raise _RuleViolation(f"basedOn 의 {abbr} 는 기존 표준 단어 약어가 아닙니다.")

    def _meta(self, stats: _Stats, started: float) -> RecommendMeta:
        return RecommendMeta(
            model=self._model,
            attempts=stats.attempts,
            toolCalls=stats.tool_calls,
            inputTokens=stats.input_tokens,
            outputTokens=stats.output_tokens,
            elapsedMs=int((time.monotonic() - started) * 1000),
        )


async def _call_tool(mcp_client: Client, tool_use_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await mcp_client.call_tool(name, arguments)
    if result.structured_content is not None:
        content = json.dumps(result.structured_content, ensure_ascii=False)
    else:
        content = "\n".join(c.text for c in result.content if c.type == "text")
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": content, "is_error": result.is_error}


async def _call_tool_json(mcp_client: Client, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = await mcp_client.call_tool(name, arguments)
    if result.is_error or result.structured_content is None:
        raise _Failed("INVALID_RESPONSE", f"규칙 검증용 도구 {name} 호출에 실패했습니다.")
    return result.structured_content


def _describe(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(f"{'.'.join(map(str, err['loc'])) or 'JSON'}: {err['msg']}" for err in e.errors())
    return str(e)
