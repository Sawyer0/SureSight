"""Agent middleware for bounded MCP tool calls and outcome metrics."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command
from services.agent.metrics import AgentMetrics


class ToolMetricsMiddleware(AgentMiddleware):
    """Measure MCP tool execution without recording tool inputs or outputs."""

    def __init__(self, metrics: AgentMetrics) -> None:
        self._metrics = metrics

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[object]]],
    ) -> ToolMessage | Command[object]:
        tool_name = request.tool_call["name"]
        started = time.monotonic()
        try:
            result = await handler(request)
        except Exception as error:
            self._metrics.observe_tool(tool_name, "error", time.monotonic() - started)
            self._metrics.observe_tool_error(tool_name, _error_code(error))
            raise
        outcome = (
            "error" if isinstance(result, ToolMessage) and result.status == "error" else "success"
        )
        self._metrics.observe_tool(tool_name, outcome, time.monotonic() - started)
        if isinstance(result, ToolMessage) and result.status == "error":
            self._metrics.observe_tool_error(tool_name, _tool_error_code(result))
        return result


def _error_code(error: Exception) -> str:
    value = getattr(error, "code", None)
    if not isinstance(value, str):
        value = type(error).__name__.upper()
    return value if value.isupper() and len(value) <= 40 else "UNKNOWN"


def _tool_error_code(message: ToolMessage) -> str:
    content = message.content
    if not isinstance(content, str):
        return "UNKNOWN"
    code, separator, _detail = content.partition(":")
    return code if separator and code.isupper() and len(code) <= 40 else "UNKNOWN"
