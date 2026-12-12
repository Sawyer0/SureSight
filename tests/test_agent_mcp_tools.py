from __future__ import annotations

import pytest
from langchain_core.tools import StructuredTool
from services.agent.graph import ACTIVITY_POLICY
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


def test_activity_workflow_uses_home_read_before_separate_camera_checks() -> None:
    """OpenSpec home-activity-timeline / Keep media out of the activity timeline."""
    home_read = StructuredTool.from_function(
        echo_tool_input,
        name="home_read",
        description="Read bounded Ring reports and sensor transitions.",
    )
    camera_check = StructuredTool.from_function(
        echo_tool_input,
        name="camera_check",
        description="Inspect a selected camera with separate authorization.",
    )

    assert [tool.name for tool in verified_mcp_tools([home_read, camera_check])] == [
        "home_read",
        "camera_check",
    ]
    assert "use home_read to retrieve permitted facts" in ACTIVITY_POLICY
    assert "time order" in ACTIVITY_POLICY
    assert "no matching records were found" in ACTIVITY_POLICY
    assert "Never link people or" in ACTIVITY_POLICY
    assert "vehicles across cameras" in ACTIVITY_POLICY


@pytest.mark.parametrize(
    "value",
    (None, "not-a-tool-list", b"not-a-tool-list", [object()]),
)
def test_verified_mcp_tools_rejects_invalid_adapter_output(value: object) -> None:
    with pytest.raises(RuntimeError, match="MCPAdapter returned an invalid tool"):
        verified_mcp_tools(value)
