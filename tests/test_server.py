"""DB 없이 돌릴 수 있는 기본 테스트: 도구 등록 · 입력 스키마, 조회 사전 · 프로젝트 범위와 결과 정리."""

import json
import logging

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request

from jas_mcp import db, queries, server
from jas_mcp.recommend import RecommendMeta, RecommendResult
from jas_mcp.server import mcp

EXPECTED_TOOLS = {"find_existing_words", "check_abbr_duplicate", "find_similar_words"}


def _list_tools():
    return anyio.run(mcp.list_tools)


class FakeCtx:
    """MCP 요청 컨텍스트 대용. 추천 API 가 CLI 설정에 넣은 프로젝트 헤더만 흉내 낸다."""

    def __init__(self, headers: dict[str, str] | None):
        self.headers = headers


CTX = FakeCtx({"x-project-id": "3", "x-request-id": "rid123"})


class FakeDb:
    """SQL 별로 정해 둔 행을 돌려주고, 받은 파라미터를 기록한다."""

    def __init__(self, rows_by_sql: dict[str, list[dict]]):
        self._rows = rows_by_sql
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, sql: str, params: dict) -> list[dict]:
        self.calls.append((sql, params))
        return [dict(row) for row in self._rows.get(sql, [])]


def _word(word_id, word_nm, abbr, sources=None, **extra):
    row = {"word_id": word_id, "word_nm": word_nm, "eng_nm": word_nm, "eng_abbr_nm": abbr, **extra}
    if sources is not None:
        row["sources"] = sources
    return row


def test_tools_registered():
    assert {t.name for t in _list_tools()} == EXPECTED_TOOLS


def test_tools_are_read_only():
    for tool in _list_tools():
        assert tool.annotations is not None and tool.annotations.read_only_hint, tool.name


def test_input_schema_limits():
    tools = {t.name: t for t in _list_tools()}
    ko_name = tools["find_existing_words"].input_schema["properties"]["ko_name"]
    assert ko_name["maxLength"] == 100
    assert tools["check_abbr_duplicate"].input_schema["required"] == ["abbr"]


def test_output_schema_shows_sources():
    tools = {t.name: t for t in _list_tools()}
    assert "public_usage" in tools["check_abbr_duplicate"].output_schema["properties"]
    assert "sources" in tools["find_similar_words"].output_schema["$defs"]["SimilarWord"]["properties"]


def test_reference_sources_follow_common_standard_priority():
    assert queries.SOURCES == ("MCEE", "KECO", "MOIS", "HWIS2", "JAS")
    assert queries.PUBLIC_SOURCES == ("MCEE", "KECO", "MOIS", "HWIS2")


def test_project_is_not_a_tool_argument():
    # 프로젝트는 헤더로만 받는다. LLM 이 도구 인자로 다른 프로젝트를 고를 수 없어야 한다
    for tool in _list_tools():
        assert not any("project" in name or name == "ctx" for name in tool.input_schema["properties"]), tool.name


def test_project_id_from_header():
    assert server.project_id_of(FakeCtx({"X-Project-Id": "12"})) == 12
    assert server.project_id_of(FakeCtx({"x-project-id": "12"})) == 12


@pytest.mark.parametrize("headers", [None, {}, {"x-project-id": ""}, {"x-project-id": "abc"}, {"x-project-id": "0"}])
def test_tools_refuse_without_project_header(monkeypatch, headers):
    fake = FakeDb({})
    monkeypatch.setattr(db, "fetch_all", fake)

    with pytest.raises(ToolError, match="X-Project-Id"):
        server.find_existing_words("고객번호", FakeCtx(headers))
    assert fake.calls == []


def test_find_existing_words_sorts_sources_by_priority(monkeypatch):
    fake = FakeDb({queries.FIND_WORDS_IN_NAME: [_word("MCEE-W1", "고객", "CUST", ["MOIS", "JAS", "MCEE"])]})
    monkeypatch.setattr(db, "fetch_all", fake)

    words = server.find_existing_words("고객번호", CTX)

    assert words[0].sources == ["MCEE", "MOIS", "JAS"]
    assert fake.calls[0][1] == {
        "ko_name": "고객번호", "limit": 10, "project_id": 3, "sources": ["MCEE", "KECO", "MOIS", "HWIS2", "JAS"]
    }


def test_check_abbr_duplicate_judges_by_jas_only(monkeypatch):
    fake = FakeDb({
        queries.FIND_JAS_BY_ABBR: [],
        queries.FIND_ACTIVE_BY_ABBR: [_word("MOIS-W1", "일자", "DT", ["MOIS"])],
    })
    monkeypatch.setattr(db, "fetch_all", fake)

    result = server.check_abbr_duplicate("DT", CTX)

    assert result.duplicated is False
    assert result.existing == []
    assert [(w.word_nm, w.sources) for w in result.public_usage] == [("일자", ["MOIS"])]
    jas_params = next(params for sql, params in fake.calls if sql == queries.FIND_JAS_BY_ABBR)
    assert jas_params == {"abbr": "DT", "project_id": 3}
    public_params = next(params for sql, params in fake.calls if sql == queries.FIND_ACTIVE_BY_ABBR)
    assert public_params["sources"] == ["MCEE", "KECO", "MOIS", "HWIS2"]
    assert public_params["project_id"] == 3


def test_check_abbr_duplicate_with_jas_word(monkeypatch):
    fake = FakeDb({queries.FIND_JAS_BY_ABBR: [_word("W1", "고객", "CUST")]})
    monkeypatch.setattr(db, "fetch_all", fake)

    result = server.check_abbr_duplicate("cust", CTX)

    assert result.duplicated is True
    assert [w.word_nm for w in result.existing] == ["고객"]


def test_find_similar_words_marks_low_score(monkeypatch):
    fake = FakeDb({queries.FIND_SIMILAR: [
        _word("W1", "고객", "CUST", ["JAS"], score=0.5),
        _word("MOIS-W9", "고객사", "CUSTCO", ["MOIS"], score=0.1),
    ]})
    monkeypatch.setattr(db, "fetch_all", fake)

    words = server.find_similar_words("고객", CTX)

    assert [w.reference_only for w in words] == [False, True]
    assert fake.calls[0][1]["sources"] == ["MCEE", "KECO", "MOIS", "HWIS2", "JAS"]
    assert fake.calls[0][1]["project_id"] == 3


def test_basis_lookup_uses_all_reference_sources(monkeypatch):
    fake = FakeDb({queries.FIND_ACTIVE_BY_ABBR: [_word("MOIS-W1", "일자", "DT", ["MOIS"])]})
    monkeypatch.setattr(db, "fetch_all", fake)

    rows = anyio.run(server.lookup_basis_abbr, "DT", 3)

    assert [r["word_nm"] for r in rows] == ["일자"]
    assert fake.calls[0][1] == {
        "abbr": "DT", "limit": 1, "project_id": 3, "sources": ["MCEE", "KECO", "MOIS", "HWIS2", "JAS"]
    }


def test_tool_calls_are_logged_with_request_id(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="jas_mcp.server")
    fake = FakeDb({
        queries.FIND_WORDS_IN_NAME: [_word("W1", "고객", "CUST", ["JAS"]), _word("W2", "번호", "NO", ["JAS"])],
        queries.FIND_JAS_BY_ABBR: [],
        queries.FIND_ACTIVE_BY_ABBR: [_word("MOIS-W1", "일자", "DT", ["MOIS"])],
        queries.FIND_SIMILAR: [_word("W1", "고객", "CUST", ["JAS"], score=1.0)],
    })
    monkeypatch.setattr(db, "fetch_all", fake)

    server.find_existing_words("고객번호", CTX)
    server.check_abbr_duplicate("DT", CTX)
    server.find_similar_words("고객", CTX)

    assert "tool=find_existing_words rid=rid123 project=3 ko_name='고객번호' rows=2" in caplog.text
    assert "tool=check_abbr_duplicate rid=rid123 project=3 abbr='DT' duplicated=False public=1" in caplog.text
    assert "tool=find_similar_words rid=rid123 project=3 keyword='고객' rows=1" in caplog.text


@pytest.mark.parametrize("value", [None, "", "a\nb", "x" * 65, "한글"])
def test_odd_request_id_is_not_logged_as_is(monkeypatch, caplog, value):
    caplog.set_level(logging.INFO, logger="jas_mcp.server")
    monkeypatch.setattr(db, "fetch_all", FakeDb({}))
    headers = {"x-project-id": "3"} | ({} if value is None else {"x-request-id": value})

    server.find_existing_words("고객번호", FakeCtx(headers))

    assert "tool=find_existing_words rid=- project=3" in caplog.text


def test_jas_lookup_is_scoped_to_project(monkeypatch):
    fake = FakeDb({})
    monkeypatch.setattr(db, "fetch_all", fake)

    anyio.run(server.lookup_jas_abbr, "CUST", 3)

    assert fake.calls == [(queries.FIND_JAS_BY_ABBR, {"abbr": "CUST", "project_id": 3})]


class FakeRecommender:
    def __init__(self):
        self.calls: list[tuple[str, int]] = []

    async def recommend(self, ko_name: str, project_id: int) -> RecommendResult:
        self.calls.append((ko_name, project_id))
        meta = RecommendMeta(model="m", auth="api_key", attempts=1, numTurns=1, inputTokens=0, outputTokens=0,
                             costUsd=0, elapsedMs=0, requestId="rid")
        return RecommendResult(status="FAILED", failReason="TIMEOUT", message="x", meta=meta)


def _post_recommend(body: dict | bytes):
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": "/recommend", "headers": []}, receive)
    return anyio.run(server.recommend, request)


def test_recommend_api_passes_project(monkeypatch):
    fake = FakeRecommender()
    monkeypatch.setattr(server, "_recommender", fake)
    monkeypatch.setattr(server, "_recommend_api_token", None)

    response = _post_recommend({"koName": "고객번호", "projectId": 3})

    assert response.status_code == 200
    assert fake.calls == [("고객번호", 3)]


def test_recommend_api_requires_project(monkeypatch):
    fake = FakeRecommender()
    monkeypatch.setattr(server, "_recommender", fake)
    monkeypatch.setattr(server, "_recommend_api_token", None)

    response = _post_recommend({"koName": "고객번호"})

    assert response.status_code == 400
    assert any(err["loc"] == ["projectId"] for err in json.loads(response.body)["errors"])
    assert fake.calls == []


def test_recommend_api_broken_json_is_400(monkeypatch):
    # UTF-8 이 아닌 한글(CP949) 본문 : 500 이 아니라 400 으로 응답해야 한다
    monkeypatch.setattr(server, "_recommender", FakeRecommender())
    monkeypatch.setattr(server, "_recommend_api_token", None)

    response = _post_recommend('{"koName": "고객번호", "projectId": 3}'.encode("cp949"))

    assert response.status_code == 400


# ───────── 내부 토큰 (보안 점검 M2) ─────────

@pytest.mark.parametrize("headers", [{"x-project-id": "3"}, {"x-project-id": "3", "x-internal-token": "wrong"}])
def test_tools_refuse_without_internal_token(monkeypatch, headers):
    fake = FakeDb({})
    monkeypatch.setattr(db, "fetch_all", fake)
    monkeypatch.setattr(server, "_recommend_api_token", "secret-token")

    with pytest.raises(ToolError, match="인증 실패"):
        server.find_existing_words("고객번호", FakeCtx(headers))
    assert fake.calls == []


def test_tools_accept_internal_token(monkeypatch):
    monkeypatch.setattr(server, "_recommend_api_token", "secret-token")
    assert server.project_id_of(FakeCtx({"x-project-id": "3", "X-Internal-Token": "secret-token"})) == 3


def test_recommend_api_refuses_wrong_token(monkeypatch):
    fake = FakeRecommender()
    monkeypatch.setattr(server, "_recommender", fake)
    monkeypatch.setattr(server, "_recommend_api_token", "secret-token")

    response = _post_recommend({"koName": "고객번호", "projectId": 3})

    assert response.status_code == 401
    assert fake.calls == []


def test_health_hides_db_error(monkeypatch):
    def broken(sql, params):
        raise RuntimeError("connection to host db.internal user jasuser failed")

    monkeypatch.setattr(db, "fetch_all", broken)
    request = Request({"type": "http", "method": "GET", "path": "/health", "headers": []})

    response = anyio.run(server.health, request)

    assert response.status_code == 503
    assert json.loads(response.body) == {"status": "down", "db": "error"}
