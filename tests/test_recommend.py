"""추천 로직 테스트.

Claude API 는 미리 정해 둔 응답을 돌려주는 가짜 클라이언트로 대체하고,
DB 조회(db.fetch_all)는 메모리의 표준 단어 목록으로 바꿔서 실제 MCP 도구를 그대로 탄다.
"""

import json
from types import SimpleNamespace

import anyio
import pytest

from jas_mcp import db, queries
from jas_mcp.recommend import Recommender
from jas_mcp.server import mcp

WORDS = [
    {"word_id": "W1", "word_nm": "고객", "eng_nm": "Customer", "eng_abbr_nm": "CUST"},
    {"word_id": "W2", "word_nm": "번호", "eng_nm": "Number", "eng_abbr_nm": "NO"},
]


def fake_fetch_all(sql: str, params: dict) -> list[dict]:
    if sql == queries.FIND_WORDS_IN_NAME:
        return [w for w in WORDS if w["word_nm"] in params["ko_name"]]
    if sql == queries.FIND_BY_ABBR:
        return [w for w in WORDS if w["eng_abbr_nm"].upper() == params["abbr"].upper()]
    raise AssertionError(f"unexpected sql: {sql}")


@pytest.fixture(autouse=True)
def _fake_db(monkeypatch):
    monkeypatch.setattr(db, "fetch_all", fake_fetch_all)


def text_response(payload) -> SimpleNamespace:
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)], usage=_usage())


def tool_response(name: str, arguments: dict) -> SimpleNamespace:
    block = SimpleNamespace(type="tool_use", id=f"toolu_{name}", name=name, input=arguments)
    return SimpleNamespace(stop_reason="tool_use", content=[block], usage=_usage())


def _usage() -> SimpleNamespace:
    return SimpleNamespace(input_tokens=100, output_tokens=20)


class FakeClaude:
    """beta.messages.create 를 호출 순서대로 정해진 응답으로 돌려준다."""

    def __init__(self, *responses, delay: float = 0):
        self._responses = list(responses)
        self._delay = delay
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        # messages 리스트는 이후에 계속 덧붙여지므로 호출 시점 상태로 복사해 둔다
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if self._delay:
            await anyio.sleep(self._delay)
        return self._responses.pop(0)


GOOD = {"koName": "고객번호", "enName": "Customer Number", "abbr": "CUST_NO", "reason": "고객+번호", "basedOn": ["CUST", "NO"]}


def run(fake: FakeClaude, ko_name: str = "고객번호", deadline: float = 5):
    recommender = Recommender(mcp, model="test-model", effort="low", deadline_sec=deadline, client=fake)
    return anyio.run(recommender.recommend, ko_name)


def test_ok_after_tool_call():
    fake = FakeClaude(tool_response("find_existing_words", {"ko_name": "고객번호"}), text_response(GOOD))
    result = run(fake)

    assert result.status == "OK"
    assert result.recommendation.abbr == "CUST_NO"
    assert result.meta.toolCalls == ["find_existing_words"]
    assert result.meta.attempts == 1
    assert result.meta.inputTokens == 200

    # 도구 결과가 Claude 에 그대로 전달됐는지
    tool_result = fake.requests[1]["messages"][2]["content"][0]
    assert tool_result["tool_use_id"] == "toolu_find_existing_words"
    assert [w["word_nm"] for w in json.loads(tool_result["content"])["result"]] == ["고객", "번호"]


def test_retry_once_on_invalid_json():
    fake = FakeClaude(text_response("{not json"), text_response(GOOD))
    result = run(fake)

    assert result.status == "OK"
    assert result.meta.attempts == 2
    assert "규칙에 맞지 않습니다" in fake.requests[1]["messages"][-1]["content"]


def test_fail_after_second_invalid_response():
    fake = FakeClaude(text_response("{not json"), text_response({**GOOD, "abbr": "cust no"}))
    result = run(fake)

    assert result.status == "FAILED"
    assert result.failReason == "INVALID_RESPONSE"
    assert result.recommendation is None


def test_abbr_used_by_other_word_triggers_retry():
    fake = FakeClaude(text_response({**GOOD, "abbr": "CUST"}), text_response(GOOD))
    result = run(fake)

    assert result.status == "OK"
    assert "'고객' 의 약어" in fake.requests[1]["messages"][-1]["content"]


def test_existing_word_itself_is_not_a_duplicate():
    fake = FakeClaude(text_response({**GOOD, "koName": "고객", "abbr": "CUST", "basedOn": ["CUST"]}))
    result = run(fake, ko_name="고객")

    assert result.status == "OK"
    assert result.meta.attempts == 1


def test_based_on_must_be_existing_words():
    bad = {**GOOD, "basedOn": ["CUST", "NUM"]}
    result = run(FakeClaude(text_response(bad), text_response(bad)))

    assert result.status == "FAILED"
    assert "NUM" in result.message


def test_timeout_returns_failed_card():
    result = run(FakeClaude(text_response(GOOD), delay=1), deadline=0.2)

    assert result.status == "FAILED"
    assert result.failReason == "TIMEOUT"


def test_refusal():
    refused = SimpleNamespace(stop_reason="refusal", content=[], usage=_usage())
    result = run(FakeClaude(refused))

    assert result.failReason == "REFUSED"


def test_request_shape():
    fake = FakeClaude(text_response(GOOD))
    run(fake)
    req = fake.requests[0]

    assert req["output_config"]["format"]["type"] == "json_schema"
    assert req["output_config"]["effort"] == "low"
    assert {t["name"] for t in req["tools"]} == {"find_existing_words", "check_abbr_duplicate", "find_similar_words"}
    # 외부로 보내는 사용자 메시지는 신청 한글명뿐
    assert req["messages"][0] == {"role": "user", "content": "신청 한글명: 고객번호"}
