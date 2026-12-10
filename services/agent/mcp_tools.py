"""Validate the dynamic MCP tool catalog before giving it to the agent graph."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from langchain_core.tools import BaseTool


def verified_mcp_tools(value: object) -> Sequence[BaseTool]:
    """Require MCPAdapter output to be a sequence of LangChain tools."""
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise RuntimeError("MCPAdapter returned an invalid tool list")
    items = cast(Sequence[object], value)
    if any(not isinstance(item, BaseTool) for item in items):
        raise RuntimeError("MCPAdapter returned an invalid tool definition")
    return cast(Sequence[BaseTool], value)
