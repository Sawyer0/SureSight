"""Bounded FastMCP tool error results."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import ToolResult
from opentelemetry import trace

from mcp.types import CallToolRequestParams, TextContent
from suresight_core.domain.errors import SureSightError, disposition_for_code
from suresight_core.jobs.ids import new_ulid
from suresight_core.redaction import redact_sensitive_data
from suresight_core.telemetry import current_request_id, record_redacted_exception

_LOG = logging.getLogger(__name__)
_CODE_PREFIX = re.compile(r"^([A-Z][A-Z0-9_]*):\s*(.*)$", re.DOTALL)


class ToolErrorBoundary(Middleware):
    """Convert every tool exception into a safe, structured MCP error result."""

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        request_id = current_request_id() or await _tool_request_id(context)
        try:
            with trace.get_tracer("suresight.mcp").start_as_current_span(
                "mcp.tool.call"
            ) as tool_span:
                tool_span.set_attribute("tool_name", context.message.name)
                tool_span.set_attribute("request_id", request_id)
                try:
                    result = await call_next(context)
                    return _normalize_tool_result(result, request_id)
                except Exception as error:
                    record_redacted_exception(tool_span, error)
                    tool_span.set_status(trace.Status(trace.StatusCode.ERROR))
                    raise
        except SureSightError as error:
            disposition = disposition_for_code(error.code)
            code = disposition.public_code
            message = (
                "An internal error occurred" if code == "INTERNAL_ERROR" else error.safe_message
            )
            retryable = disposition.retryable
            exception_type = type(error).__name__
            exception_message = error.safe_message
        except Exception as error:
            code = "INTERNAL_ERROR"
            message = "An internal error occurred"
            retryable = False
            exception_type = type(error).__name__
            exception_message = str(error)

        _LOG.error(
            "mcp_tool_failed",
            extra={
                "tool_name": context.message.name,
                "error_code": code,
                "request_id": request_id,
                "exception_type": exception_type,
                "exception": redact_sensitive_data(exception_message),
            },
        )
        envelope: dict[str, Any] = {
            "error_code": code,
            "message": message,
            "retryable": retryable,
            "request_id": request_id,
        }
        return ToolResult(
            content=[TextContent(type="text", text=message)],
            structured_content=envelope,
            is_error=True,
        )


def _normalize_tool_result(result: ToolResult, request_id: str) -> ToolResult:
    """Give tool-returned errors the same bounded envelope as raised errors."""
    if not result.is_error:
        return result
    existing = result.structured_content
    if isinstance(existing, Mapping):
        raw_code = existing.get("error_code")
        raw_message = existing.get("message")
    else:
        raw_code = None
        raw_message = None
    if not isinstance(raw_code, str):
        match = _CODE_PREFIX.match(_tool_result_text(result))
        raw_code = match.group(1) if match is not None else "INTERNAL_ERROR"
        raw_message = match.group(2) if match is not None else None
    disposition = disposition_for_code(raw_code)
    code = disposition.public_code
    if code == "INTERNAL_ERROR":
        message = "An internal error occurred"
    elif isinstance(raw_message, str) and raw_message:
        redacted_message = redact_sensitive_data(raw_message)
        message = redacted_message if isinstance(redacted_message, str) else "Request failed"
    else:
        message = "The tool could not complete the request"
    envelope: dict[str, Any] = {
        "error_code": code,
        "message": message,
        "retryable": disposition.retryable,
        "request_id": request_id,
    }
    return ToolResult(
        content=[TextContent(type="text", text=message)],
        structured_content=envelope,
        is_error=True,
    )


def _tool_result_text(result: ToolResult) -> str:
    """Read only textual error content for code extraction."""
    return "\n".join(item.text for item in result.content if isinstance(item, TextContent))


async def _tool_request_id(context: MiddlewareContext[CallToolRequestParams]) -> str:
    """Keep a supplied correlation ID when available and otherwise create one."""
    if context.fastmcp_context is not None:
        request_id = await context.fastmcp_context.get_state("request_id")
        if isinstance(request_id, str):
            return request_id
    return new_ulid()
