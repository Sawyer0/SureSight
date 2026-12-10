from __future__ import annotations

import pytest
from langchain_core.tools import StructuredTool
from services.agent.mcp_tools import verified_mcp_tools


def echo_tool_input(value: str) -> str:
    return value


def test_verified_mcp_tools_accepts_langchain_tool_sequence() -> None:
    tool = StructuredTool.from_function(
        echo_tool_input,
        name="test_tool",
        description="A test tool",
    )

    assert verified_mcp_tools([tool]) == [tool]


@pytest.mark.parametrize(
    "value",
    (None, "not-a-tool-list", b"not-a-tool-list", [object()]),
)
def test_verified_mcp_tools_rejects_invalid_adapter_output(value: object) -> None:
    with pytest.raises(RuntimeError, match="MCPAdapter returned an invalid tool"):
        verified_mcp_tools(value)
