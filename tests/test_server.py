"""DB 없이 돌릴 수 있는 기본 테스트: 도구 등록과 입력 스키마만 확인한다."""

import anyio

from jas_mcp.server import mcp

EXPECTED_TOOLS = {"find_existing_words", "check_abbr_duplicate", "find_similar_words"}


def _list_tools():
    return anyio.run(mcp.list_tools)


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
