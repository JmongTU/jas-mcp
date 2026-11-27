"""AI 추천 (Claude Code CLI 호출).

추천 1건마다 `claude -p` 를 하위 프로세스로 실행한다. 도구 호출 반복은 Claude Code 가 처리하고,
Claude Code 는 --mcp-config 로 이 서버의 MCP 엔드포인트(/mcp)에 붙어 표준 단어 도구 3종만 쓴다.
응답 형식은 --json-schema 로 강제하고(결과는 structured_output), 서버가 규칙을 한 번 더 검증한다.

인증 (CLAUDE_AUTH)
  api_key      : --bare 로 실행. ANTHROPIC_API_KEY 만 사용 (OAuth · 구독 로그인은 읽지 않음). 운영 · 팀 서버용
  subscription : --bare 없이 실행해 이 PC 에 로그인된 Claude 구독을 사용.
                 Anthropic 약관상 구독은 본인의 Claude Code 사용용이므로 **본인 PC 개발 · 테스트 전용**.
                 다른 사용자(신청자 · 관리자)가 쓰는 서버에서는 쓰지 않는다.

외부(Claude API)로 나가는 데이터는 신청 한글명, 도구가 조회한 표준 단어 목록, 추천 전용 시스템 프롬프트뿐이다.
기본 도구(Bash · 파일 읽기 등)는 --tools "" 로 모두 끄고, 빈 임시 폴더에서 실행한다.

추천은 신청 초안의 기본값으로만 쓰인다. 신청자가 제출하고 관리자가 승인해야 자체 표준으로 등록된다.
근거 사전은 공통 표준(기후부 · 환경공단 · 행정안전부 · 2차) · 자체 표준, 약어 중복 판정은 자체 표준만 본다. (queries.py)
자체 표준은 요청한 프로젝트 것만 본다. CLI 의 MCP 설정에 프로젝트 헤더(X-Project-Id)를 넣어 도구가 그 프로젝트로 조회하게 한다.

로그 : 추천 1건마다 요청 ID(rid)를 만들어 MCP 헤더(X-Request-Id)와 meta.requestId 에 넣는다.
       추천 결과 · CLI 실행 · 도구 호출(server.py) 로그가 같은 rid 로 이어지고, BE 호출 로그(t_rcmd_log.meta_json)에서도 찾을 수 있다.
"""

import json
import logging
import os
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import anyio
from pydantic import BaseModel, Field, ValidationError

log = logging.getLogger(__name__)

# Claude Code 가 한 번의 추천에서 쓸 수 있는 최대 턴 수 (도구 호출 무한 반복 방지)
MAX_TURNS = 6
# 형식/규칙 위반 시 재시도 횟수 (회의록: 1회)
MAX_RETRIES = 1
# MCP 서버 이름. Claude Code 에서 도구 이름은 mcp__{이름}__{도구} 가 된다
MCP_SERVER_NAME = "jas"
TOOL_NAMES = ["find_existing_words", "check_abbr_duplicate", "find_similar_words"]
# MCP 도구가 조회할 프로젝트를 알려주는 헤더 (server.py 의 도구가 읽는다)
PROJECT_HEADER = "X-Project-Id"
# 도구 호출 로그를 추천 요청과 잇는 헤더 (server.py 의 도구 로그에 rid 로 남는다)
REQUEST_HEADER = "X-Request-Id"
# 내부 토큰 헤더 : /recommend 와 /mcp 도구가 같은 값(RECOMMEND_API_TOKEN)을 확인한다 (server.py)
TOKEN_HEADER = "X-Internal-Token"

SYSTEM_PROMPT = """\
당신은 통합 데이터 표준사전의 표준 단어·용어 추천 도우미입니다.
사용자가 한글명을 주면 영문명과 영문 약어를 하나 추천합니다. 추천은 신청 초안에만 쓰이고, 최종 확정은 관리자가 승인합니다.

참고 사전은 우선순위 순으로 MCEE(기후부 표준), KECO(환경공단 표준), MOIS(행정안전부 공통표준), HWIS2(2차 표준), JAS(프로젝트 자체 표준)입니다.
도구 결과의 sources 는 그 단어·약어를 쓰는 사전입니다.

도구 호출 순서 (응답 시간 제한이 있으므로 정해진 횟수만 호출합니다):
- 첫 턴: find_existing_words(한글명 전체) 와 find_similar_words(한글명 전체) 를 함께 한 번씩 호출합니다.
  find_existing_words 는 한글명 안에 들어 있는 기존 단어를 이미 모두 찾아 줍니다. 결과가 없어도 한글명을 쪼개거나 다른 말로 바꿔 다시 호출하지 않습니다.
- 새 약어를 만들었으면 check_abbr_duplicate 를 한 번 호출합니다. 중복이면 다른 약어로 한 번만 더 확인합니다.
- 그 밖의 도구 호출은 하지 않고 바로 최종 답을 냅니다.

규칙:
1. find_existing_words 에서 나온 기존 단어의 약어를 조합할 수 있으면 반드시 그 조합을 씁니다. (예: 고객(CUST) + 번호(NO) → CUST_NO)
2. 같은 단어가 사전마다 다른 약어로 나오면 우선순위가 높은 사전의 약어를 씁니다.
3. 기존 단어로 표현할 수 없는 부분만 새 약어를 만듭니다. find_similar_words 결과는 약어를 지을 때 참고만 합니다. check_abbr_duplicate 결과 duplicated 가 true 이거나 public_usage 에 뜻이 다른 단어가 있으면 다른 약어를 만듭니다.
4. 약어는 영문 대문자로 시작하고 영문 대문자, 숫자, 밑줄(_)만 씁니다.
5. basedOn 에는 근거로 쓴 기존 표준 단어의 약어만 넣습니다. 새로 만든 약어는 넣지 않습니다.
6. reason 은 한국어 한두 문장으로 어느 사전의 어떤 단어를 근거로 했는지 설명합니다. (예: 행정안전부 '고객(CUST)' + 행정안전부 '번호(NO)' 조합)
"""

# 응답 형식 (--json-schema 로 강제)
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
AuthMode = Literal["api_key", "subscription"]

# (args, env, cwd) → (exit code, stdout, stderr). 테스트에서는 가짜 실행기로 바꾼다
CliRunner = Callable[[list[str], dict[str, str], str], Awaitable[tuple[int, str, str]]]
# (약어, 프로젝트 ID) → 그 약어를 쓰는 표준 단어 목록 (규칙 검증용, DB 조회)
AbbrLookup = Callable[[str, int], Awaitable[list[dict[str, Any]]]]


class Recommendation(BaseModel):
    koName: str = Field(min_length=1, max_length=100)
    enName: str = Field(min_length=1, max_length=200)
    abbr: str = Field(min_length=1, max_length=50, pattern=r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
    reason: str = Field(min_length=1, max_length=500)
    basedOn: list[str] = Field(max_length=10)


class RecommendMeta(BaseModel):
    """BE 호출 로그 테이블(t_rcmd_log.meta_json)에 남길 정보."""

    model: str
    auth: AuthMode
    attempts: int
    numTurns: int
    inputTokens: int
    outputTokens: int
    costUsd: float
    elapsedMs: int
    requestId: str = Field(description="jas-mcp 로그의 rid. 추천 · CLI 실행 · 도구 호출 로그를 이 값으로 찾는다")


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
    num_turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


async def run_cli(args: list[str], env: dict[str, str], cwd: str) -> tuple[int, str, str]:
    """CLI 를 실행하고 끝날 때까지 기다린다. 바깥에서 취소(타임아웃)되면 anyio 가 프로세스를 종료한다."""
    result = await anyio.run_process(args, env=env, cwd=cwd, check=False)
    return result.returncode, result.stdout.decode("utf-8", "replace"), result.stderr.decode("utf-8", "replace")


class Recommender:
    def __init__(
        self,
        *,
        mcp_url: str,
        jas_abbr_lookup: AbbrLookup,
        basis_abbr_lookup: AbbrLookup,
        model: str,
        effort: str,
        deadline_sec: float,
        auth: AuthMode = "api_key",
        cli_path: str = "claude",
        max_concurrency: int = 3,
        internal_token: str | None = None,
        runner: CliRunner = run_cli,
    ):
        self._mcp_url = mcp_url
        # CLI 가 /mcp 도구를 부를 때 실을 내부 토큰 (없으면 헤더 생략)
        self._internal_token = internal_token
        # 약어 중복 판정 : 자체 표준 (폐기예정 포함)
        self._jas_abbr_lookup = jas_abbr_lookup
        # basedOn 검증 : 공통 표준(기후부 · 환경공단 · 행정안전부 · 2차) · 자체 표준 (폐기예정 · 폐기 제외)
        self._basis_abbr_lookup = basis_abbr_lookup
        self._model = model
        self._effort = effort
        self._deadline_sec = deadline_sec
        self._auth = auth
        self._cli_path = cli_path
        self._runner = runner
        # 요청마다 프로세스가 하나씩 뜨므로 동시 실행 수를 제한한다. 초과분은 deadline 안에서 대기
        self._slots = anyio.Semaphore(max_concurrency)

    async def recommend(self, ko_name: str, project_id: int) -> RecommendResult:
        started = time.monotonic()
        request_id = uuid.uuid4().hex[:12]
        stats = _Stats()
        try:
            with anyio.fail_after(self._deadline_sec):
                async with self._slots:
                    rec = await self._recommend(ko_name, project_id, request_id, stats)
            meta = self._meta(request_id, stats, started)
            log.info(
                "추천 완료 rid=%s ko_name=%r project_id=%s abbr=%s attempts=%d turns=%d tokens=%d/%d cost=$%.4f %dms",
                request_id, ko_name, project_id, rec.abbr, meta.attempts, meta.numTurns,
                meta.inputTokens, meta.outputTokens, meta.costUsd, meta.elapsedMs,
            )
            return RecommendResult(status="OK", recommendation=rec, meta=meta)
        except TimeoutError:
            failure = _Failed("TIMEOUT", f"AI 추천이 {self._deadline_sec:g}초 안에 끝나지 않았습니다.")
        except _Failed as e:
            failure = e

        meta = self._meta(request_id, stats, started)
        log.info(
            "추천 실패 rid=%s ko_name=%r project_id=%s reason=%s attempts=%d %dms",
            request_id, ko_name, project_id, failure.reason, meta.attempts, meta.elapsedMs,
        )
        return RecommendResult(status="FAILED", failReason=failure.reason, message=failure.message, meta=meta)

    async def _recommend(self, ko_name: str, project_id: int, request_id: str, stats: _Stats) -> Recommendation:
        prompt = f"신청 한글명: {ko_name}"
        for attempt in range(1, MAX_RETRIES + 2):
            stats.attempts = attempt
            output = await self._run_once(prompt, project_id, request_id, stats)
            try:
                rec = Recommendation.model_validate(output)
                rec = rec.model_copy(update={"koName": ko_name})
                await self._check_rules(rec, ko_name, project_id)
                return rec
            except (ValidationError, _RuleViolation) as e:
                problem = _describe(e)
                log.info("추천 응답 검증 실패 rid=%s attempt=%d: %s", request_id, attempt, problem)
                if attempt > MAX_RETRIES:
                    raise _Failed("INVALID_RESPONSE", f"AI 추천 결과가 규칙에 맞지 않습니다: {problem}") from e
                # CLI 는 세션을 남기지 않으므로 직전 응답과 문제점을 프롬프트에 붙여 다시 실행한다
                prompt = (
                    f"신청 한글명: {ko_name}\n\n"
                    f"직전 추천: {json.dumps(output, ensure_ascii=False)}\n"
                    f"응답이 규칙에 맞지 않습니다: {problem}\n규칙을 지켜 다시 추천하세요."
                )

        raise AssertionError("unreachable")

    async def _run_once(self, prompt: str, project_id: int, request_id: str, stats: _Stats) -> Any:
        """CLI 를 한 번 실행하고 structured_output 을 돌려준다."""
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="jas-rcmd-") as workdir:
            args = self.build_args(prompt, project_id, request_id)
            code, stdout, stderr = await self._runner(args, self.build_env(), workdir)
        elapsed_ms = int((time.monotonic() - started) * 1000)

        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            log.error(
                "CLI 출력이 JSON 이 아닙니다 rid=%s attempt=%d code=%s %dms stderr=%s",
                request_id, stats.attempts, code, elapsed_ms, stderr.strip()[:500],
            )
            raise _Failed("API_ERROR", "AI 서비스 호출에 실패했습니다.") from None

        # CLI 기동 · MCP 연결 · 모델 응답을 합친 시간. 응답 시간 기준(10초) 점검용
        log.info(
            "CLI 실행 rid=%s attempt=%d code=%s subtype=%s turns=%s %dms",
            request_id, stats.attempts, code, data.get("subtype"), data.get("num_turns"), elapsed_ms,
        )
        usage = data.get("usage") or {}
        stats.num_turns += int(data.get("num_turns") or 0)
        stats.input_tokens += int(usage.get("input_tokens") or 0)
        stats.output_tokens += int(usage.get("output_tokens") or 0)
        stats.cost_usd += float(data.get("total_cost_usd") or 0)

        if data.get("stop_reason") == "refusal":
            raise _Failed("REFUSED", "AI 가 이 요청에 대한 추천을 거절했습니다.")
        if data.get("subtype") == "error_max_turns":
            raise _Failed("INVALID_RESPONSE", "AI 가 도구를 너무 많이 호출했습니다.")
        if code != 0 or data.get("is_error"):
            log.error(
                "CLI 오류 rid=%s code=%s subtype=%s result=%s",
                request_id, code, data.get("subtype"), str(data.get("result"))[:500],
            )
            raise _Failed("API_ERROR", "AI 서비스 호출에 실패했습니다.")
        # 스키마를 지키지 못한 응답은 재시도 대상으로 넘긴다 (검증 단계에서 ValidationError)
        return data.get("structured_output")

    def build_args(self, prompt: str, project_id: int, request_id: str) -> list[str]:
        # 프로젝트는 도구 인자가 아니라 헤더로 넘긴다. LLM 이 다른 프로젝트를 조회할 수 없다
        # 요청 ID 는 도구 호출 로그를 이 추천과 잇는 용도
        headers = {PROJECT_HEADER: str(project_id), REQUEST_HEADER: request_id}
        if self._internal_token:
            headers[TOKEN_HEADER] = self._internal_token
        server = {"type": "http", "url": self._mcp_url, "headers": headers}
        mcp_config = {"mcpServers": {MCP_SERVER_NAME: server}}
        args = [self._cli_path]
        if self._auth == "api_key":
            args.append("--bare")
        args += [
            "-p", prompt,
            "--output-format", "json",
            "--json-schema", json.dumps(RECOMMENDATION_SCHEMA, ensure_ascii=False),
            "--system-prompt", SYSTEM_PROMPT,
            "--mcp-config", json.dumps(mcp_config),
            "--strict-mcp-config",
            "--tools", "",
            "--allowedTools", ",".join(f"mcp__{MCP_SERVER_NAME}__{name}" for name in TOOL_NAMES),
            "--permission-mode", "dontAsk",
            "--model", self._model,
            "--effort", self._effort,
            "--max-turns", str(MAX_TURNS),
            "--no-session-persistence",
        ]
        return args

    def build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        # 업데이트 확인 · 텔레메트리 등 부가 통신 차단, MCP 서버 장애는 빨리 드러나게
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        env.setdefault("MCP_TIMEOUT", "3000")
        if self._auth == "subscription":
            # API 키가 있으면 CLI 가 키를 우선 쓰므로, 구독 모드에서는 빼서 로그인 계정을 쓰게 한다
            env.pop("ANTHROPIC_API_KEY", None)
        return env

    async def _check_rules(self, rec: Recommendation, ko_name: str, project_id: int) -> None:
        """LLM 이 기존 표준을 어기지 않았는지 서버에서 한 번 더 확인한다. (자체 표준은 이 프로젝트 것만)"""
        others = [w["word_nm"] for w in await self._jas_abbr_lookup(rec.abbr, project_id) if w["word_nm"] != ko_name]
        if others:
            raise _RuleViolation(f"약어 {rec.abbr} 는 이미 자체 표준 '{others[0]}' 의 약어입니다.")

        for abbr in rec.basedOn:
            if not await self._basis_abbr_lookup(abbr, project_id):
                raise _RuleViolation(
                    f"basedOn 의 {abbr} 는 공통 표준 · 자체 표준의 사용 중인 표준 단어 약어가 아닙니다."
                )

    def _meta(self, request_id: str, stats: _Stats, started: float) -> RecommendMeta:
        return RecommendMeta(
            model=self._model,
            auth=self._auth,
            attempts=stats.attempts,
            numTurns=stats.num_turns,
            inputTokens=stats.input_tokens,
            outputTokens=stats.output_tokens,
            costUsd=round(stats.cost_usd, 6),
            elapsedMs=int((time.monotonic() - started) * 1000),
            requestId=request_id,
        )


def _describe(e: Exception) -> str:
    if isinstance(e, ValidationError):
        return "; ".join(f"{'.'.join(map(str, err['loc'])) or 'JSON'}: {err['msg']}" for err in e.errors())
    return str(e)
