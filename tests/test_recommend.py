"""추천 로직 테스트.

Claude Code CLI 는 미리 정해 둔 JSON 을 출력하는 가짜 실행기로 대체하고,
규칙 검증용 약어 조회는 메모리의 표준 단어 목록으로 바꾼다. (실제 API · 구독 사용량 없음)
"""

import json
import logging

import anyio
import pytest

from jas_mcp.recommend import Recommender

PROJECT = 1
WORDS = [
    {"word_id": "W1", "word_nm": "고객", "eng_nm": "Customer", "eng_abbr_nm": "CUST", "src_se": "JAS", "project_id": PROJECT},
    {"word_id": "W2", "word_nm": "번호", "eng_nm": "Number", "eng_abbr_nm": "NO", "src_se": "JAS", "project_id": PROJECT},
    {"word_id": "W3", "word_nm": "구분", "eng_nm": "Section", "eng_abbr_nm": "SE", "src_se": "JAS", "project_id": PROJECT,
     "deprecated": True},
    # 다른 프로젝트의 자체 표준 : 이 프로젝트의 중복 판정 · 근거에 쓰지 않는다
    {"word_id": "W9", "word_nm": "주소", "eng_nm": "Address", "eng_abbr_nm": "ADDR", "src_se": "JAS", "project_id": 2},
    {"word_id": "MOIS-W1", "word_nm": "일자", "eng_nm": "Date", "eng_abbr_nm": "DT", "src_se": "MOIS", "project_id": None},
    {"word_id": "MCEE-W1", "word_nm": "측정", "eng_nm": "Measurement", "eng_abbr_nm": "MSRM", "src_se": "MCEE", "project_id": None},
]


def _same_abbr(abbr: str) -> list[dict]:
    return [w for w in WORDS if w["eng_abbr_nm"].upper() == abbr.upper()]


def _in_project(word: dict, project_id: int) -> bool:
    if word["src_se"] == "JAS":
        return word["project_id"] == project_id
    return word["project_id"] in (None, project_id)


async def fake_jas_lookup(abbr: str, project_id: int) -> list[dict]:
    """이 프로젝트 자체 표준만, 폐기예정 포함 (queries.FIND_JAS_BY_ABBR)"""
    return [w for w in _same_abbr(abbr) if w["src_se"] == "JAS" and w["project_id"] == project_id]


async def fake_basis_lookup(abbr: str, project_id: int) -> list[dict]:
    """공통 표준 · 이 프로젝트 자체 표준, 폐기예정 · 폐기 제외 (queries.FIND_ACTIVE_BY_ABBR)"""
    return [w for w in _same_abbr(abbr) if _in_project(w, project_id) and not w.get("deprecated")]


def cli_output(structured=None, **overrides) -> dict:
    """claude -p --output-format json 의 결과 형식"""
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 3,
        "total_cost_usd": 0.01,
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "structured_output": structured,
        **overrides,
    }


class FakeCli:
    """호출 순서대로 정해진 (exit code, 출력) 을 돌려준다."""

    def __init__(self, *outputs, delay: float = 0):
        self._outputs = list(outputs)
        self._delay = delay
        self.calls: list[dict] = []

    async def __call__(self, args: list[str], env: dict[str, str], cwd: str) -> tuple[int, str, str]:
        self.calls.append({"args": args, "env": env, "cwd": cwd})
        if self._delay:
            await anyio.sleep(self._delay)
        out = self._outputs.pop(0)
        if isinstance(out, tuple):
            return out
        return 0, out if isinstance(out, str) else json.dumps(out, ensure_ascii=False), ""


GOOD = {"koName": "고객번호", "enName": "Customer Number", "abbr": "CUST_NO", "reason": "고객+번호", "basedOn": ["CUST", "NO"]}


def make(fake: FakeCli, deadline: float = 5, auth: str = "api_key", max_concurrency: int = 3) -> Recommender:
    return Recommender(
        mcp_url="http://127.0.0.1:8000/mcp",
        jas_abbr_lookup=fake_jas_lookup,
        basis_abbr_lookup=fake_basis_lookup,
        model="test-model",
        effort="low",
        deadline_sec=deadline,
        auth=auth,
        cli_path="claude",
        max_concurrency=max_concurrency,
        runner=fake,
    )


def run(fake: FakeCli, ko_name: str = "고객번호", deadline: float = 5, auth: str = "api_key", project_id: int = PROJECT):
    return anyio.run(make(fake, deadline, auth).recommend, ko_name, project_id)


def arg(args: list[str], name: str) -> str:
    return args[args.index(name) + 1]


def test_ok():
    result = run(FakeCli(cli_output(GOOD)))

    assert result.status == "OK"
    assert result.recommendation.abbr == "CUST_NO"
    assert result.meta.attempts == 1
    assert result.meta.numTurns == 3
    assert result.meta.inputTokens == 100
    assert result.meta.costUsd == 0.01
    assert result.meta.auth == "api_key"


def test_retry_once_when_schema_not_met():
    fake = FakeCli(cli_output(None), cli_output(GOOD))
    result = run(fake)

    assert result.status == "OK"
    assert result.meta.attempts == 2
    assert result.meta.inputTokens == 200
    assert "규칙에 맞지 않습니다" in arg(fake.calls[1]["args"], "-p")


def test_fail_after_second_invalid_response():
    fake = FakeCli(cli_output(None), cli_output({**GOOD, "abbr": "cust no"}))
    result = run(fake)

    assert result.status == "FAILED"
    assert result.failReason == "INVALID_RESPONSE"
    assert result.recommendation is None


def test_abbr_used_by_other_word_triggers_retry():
    fake = FakeCli(cli_output({**GOOD, "abbr": "CUST"}), cli_output(GOOD))
    result = run(fake)

    assert result.status == "OK"
    retry_prompt = arg(fake.calls[1]["args"], "-p")
    assert "'고객' 의 약어" in retry_prompt
    assert '"abbr": "CUST"' in retry_prompt


def test_existing_word_itself_is_not_a_duplicate():
    result = run(FakeCli(cli_output({**GOOD, "koName": "고객", "abbr": "CUST", "basedOn": ["CUST"]})), ko_name="고객")

    assert result.status == "OK"
    assert result.meta.attempts == 1


def test_based_on_must_be_existing_words():
    bad = cli_output({**GOOD, "basedOn": ["CUST", "NUM"]})
    result = run(FakeCli(bad, bad))

    assert result.status == "FAILED"
    assert "NUM" in result.message


def test_based_on_can_use_public_standards():
    rec = {"koName": "고객측정일자", "enName": "Customer Measurement Date", "abbr": "CUST_MSRM_DT",
           "reason": "자체 표준 '고객' + 기후부 '측정' + 행정안전부 '일자'", "basedOn": ["CUST", "MSRM", "DT"]}
    result = run(FakeCli(cli_output(rec)), ko_name="고객측정일자")

    assert result.status == "OK"
    assert result.meta.attempts == 1


def test_public_abbr_is_not_a_duplicate():
    # 중복 판정은 자체 표준만 본다. 행정안전부 '일자(DT)' 를 그대로 자체 표준으로 신청하는 경우
    rec = {"koName": "일자", "enName": "Date", "abbr": "DT", "reason": "행정안전부 '일자(DT)'", "basedOn": ["DT"]}
    result = run(FakeCli(cli_output(rec)), ko_name="일자")

    assert result.status == "OK"
    assert result.meta.attempts == 1


def test_deprecated_abbr_is_still_a_duplicate():
    fake = FakeCli(cli_output({**GOOD, "koName": "분류", "abbr": "SE", "basedOn": []}), cli_output(GOOD))
    result = run(fake, ko_name="분류")

    assert result.status == "OK"
    assert "자체 표준 '구분' 의 약어" in arg(fake.calls[1]["args"], "-p")


def test_deprecated_word_cannot_be_basis():
    bad = cli_output({**GOOD, "koName": "고객구분", "abbr": "CUST_SE", "basedOn": ["CUST", "SE"]})
    result = run(FakeCli(bad, bad), ko_name="고객구분")

    assert result.status == "FAILED"
    assert "basedOn 의 SE" in result.message


def test_other_project_abbr_is_not_a_duplicate():
    # 자체 표준 약어 유니크는 프로젝트 안에서만 (다른 프로젝트의 '주소(ADDR)' 와 같아도 된다)
    rec = {"koName": "주소지", "enName": "Address", "abbr": "ADDR", "reason": "신규", "basedOn": []}
    result = run(FakeCli(cli_output(rec)), ko_name="주소지")

    assert result.status == "OK"
    assert result.meta.attempts == 1


def test_other_project_word_cannot_be_basis():
    bad = cli_output({**GOOD, "koName": "고객주소", "abbr": "CUST_ADDR", "basedOn": ["CUST", "ADDR"]})
    result = run(FakeCli(bad, bad), ko_name="고객주소")

    assert result.status == "FAILED"
    assert "basedOn 의 ADDR" in result.message


def test_project_goes_to_mcp_header_not_prompt():
    fake = FakeCli(cli_output({**GOOD, "basedOn": []}))
    result = run(fake, project_id=7)
    assert result.status == "OK"
    args = fake.calls[0]["args"]

    server = json.loads(arg(args, "--mcp-config"))["mcpServers"]["jas"]
    assert server["headers"] == {"X-Project-Id": "7", "X-Request-Id": result.meta.requestId}
    # 프로젝트 ID 는 LLM 이 바꿀 수 없도록 프롬프트 · 도구 인자로 넘기지 않는다
    assert arg(args, "-p") == "신청 한글명: 고객번호"


def test_timeout_returns_failed_card():
    result = run(FakeCli(cli_output(GOOD), delay=1), deadline=0.2)

    assert result.status == "FAILED"
    assert result.failReason == "TIMEOUT"


def test_refusal():
    result = run(FakeCli(cli_output(None, stop_reason="refusal")))

    assert result.failReason == "REFUSED"


def test_max_turns():
    result = run(FakeCli(cli_output(None, subtype="error_max_turns", is_error=True)))

    assert result.failReason == "INVALID_RESPONSE"


def test_cli_error_and_broken_output():
    assert run(FakeCli(cli_output(None, is_error=True, result="Invalid API key"))).failReason == "API_ERROR"
    assert run(FakeCli((1, "", "command not found"))).failReason == "API_ERROR"


def test_api_key_mode_args():
    fake = FakeCli(cli_output(GOOD))
    result = run(fake)
    args = fake.calls[0]["args"]

    assert args[:2] == ["claude", "--bare"]
    # 외부로 보내는 사용자 메시지는 신청 한글명뿐
    assert arg(args, "-p") == "신청 한글명: 고객번호"
    # 기본 도구는 모두 끄고 우리 MCP 도구 3종만 허용
    assert arg(args, "--tools") == ""
    assert arg(args, "--allowedTools").split(",") == [
        "mcp__jas__find_existing_words", "mcp__jas__check_abbr_duplicate", "mcp__jas__find_similar_words"
    ]
    assert arg(args, "--permission-mode") == "dontAsk"
    assert "--strict-mcp-config" in args and "--no-session-persistence" in args
    headers = {"X-Project-Id": "1", "X-Request-Id": result.meta.requestId}
    assert json.loads(arg(args, "--mcp-config")) == {
        "mcpServers": {"jas": {"type": "http", "url": "http://127.0.0.1:8000/mcp", "headers": headers}}
    }
    assert json.loads(arg(args, "--json-schema"))["required"] == ["koName", "enName", "abbr", "reason", "basedOn"]
    assert arg(args, "--effort") == "low"
    assert fake.calls[0]["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


def test_subscription_mode_uses_login_not_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    fake = FakeCli(cli_output(GOOD))
    result = run(fake, auth="subscription")

    assert result.meta.auth == "subscription"
    assert "--bare" not in fake.calls[0]["args"]
    assert "ANTHROPIC_API_KEY" not in fake.calls[0]["env"]


def test_concurrency_limit():
    fake = FakeCli(*[cli_output(GOOD)] * 3, delay=0.3)
    recommender = make(fake, deadline=0.5, max_concurrency=1)
    results = []

    async def collect():
        results.append(await recommender.recommend("고객번호", PROJECT))

    async def main():
        async with anyio.create_task_group() as tg:
            for _ in range(3):
                tg.start_soon(collect)

    anyio.run(main)
    # 한 번에 하나씩만 실행되므로 0.5초 안에 끝나는 건 1건, 나머지는 대기하다 TIMEOUT
    assert sorted(r.status for r in results) == ["FAILED", "FAILED", "OK"]
    assert len(fake.calls) == 2
    # 요청 ID 는 추천마다 다르다
    assert len({r.meta.requestId for r in results}) == 3


def test_success_log_links_cli_runs_by_request_id(caplog):
    caplog.set_level(logging.INFO, logger="jas_mcp.recommend")
    result = run(FakeCli(cli_output(None), cli_output(GOOD)))
    rid = result.meta.requestId

    assert f"CLI 실행 rid={rid} attempt=1 code=0 subtype=success turns=3" in caplog.text
    assert f"CLI 실행 rid={rid} attempt=2" in caplog.text
    assert f"추천 응답 검증 실패 rid={rid} attempt=1" in caplog.text
    assert f"추천 완료 rid={rid} ko_name='고객번호' project_id=1 abbr=CUST_NO attempts=2 turns=6 tokens=200/40" in caplog.text


def test_failure_log_has_request_id(caplog):
    caplog.set_level(logging.INFO, logger="jas_mcp.recommend")
    result = run(FakeCli(cli_output(GOOD), delay=1), deadline=0.2)

    assert f"추천 실패 rid={result.meta.requestId} ko_name='고객번호' project_id=1 reason=TIMEOUT" in caplog.text


def test_cli_error_log_has_request_id(caplog):
    caplog.set_level(logging.INFO, logger="jas_mcp.recommend")
    result = run(FakeCli((1, "", "command not found")))

    assert f"CLI 출력이 JSON 이 아닙니다 rid={result.meta.requestId} attempt=1 code=1" in caplog.text


def test_internal_token_goes_to_mcp_header():
    # /mcp 도구가 내부 토큰을 확인하므로 CLI 설정 헤더에 같이 싣는다 (보안 점검 M2)
    fake = FakeCli(cli_output({**GOOD, "basedOn": []}))
    rec = Recommender(
        mcp_url="http://127.0.0.1:8000/mcp", jas_abbr_lookup=fake_jas_lookup, basis_abbr_lookup=fake_basis_lookup,
        model="test-model", effort="low", deadline_sec=5, internal_token="secret-token", runner=fake,
    )
    result = anyio.run(rec.recommend, "고객번호", 7)
    assert result.status == "OK"
    server = json.loads(arg(fake.calls[0]["args"], "--mcp-config"))["mcpServers"]["jas"]
    assert server["headers"]["X-Internal-Token"] == "secret-token"


@pytest.mark.parametrize("host, token, ok", [
    ("127.0.0.1", "", True),
    ("0.0.0.0", "", False),
    ("0.0.0.0", "secret-token", True),
])
def test_settings_require_token_on_open_host(monkeypatch, host, token, ok):
    from jas_mcp.config import load_settings

    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("MCP_HOST", host)
    monkeypatch.setenv("RECOMMEND_API_TOKEN", token)
    monkeypatch.setenv("CLAUDE_AUTH", "api_key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    if ok:
        assert load_settings().recommend_api_token == (token or None)
    else:
        with pytest.raises(RuntimeError, match="RECOMMEND_API_TOKEN"):
            load_settings()
