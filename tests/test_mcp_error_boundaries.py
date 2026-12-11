"""MCP error-boundary tests for the error-boundaries OpenSpec requirement."""

import pytest
from fastmcp.server.middleware import MiddlewareContext
from fastmcp.tools.base import ToolResult
from mcp.types import CallToolRequestParams, TextContent
from services.mcp.error_boundaries import ToolErrorBoundary

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import require_ulid


def _context() -> MiddlewareContext[CallToolRequestParams]:
    return MiddlewareContext(message=CallToolRequestParams(name="home_read", arguments={}))


@pytest.mark.asyncio
async def test_tool_boundary_returns_coded_error_envelope() -> None:
    """MCP tool boundary requirement: coded errors use safe structured envelopes."""

    async def failing_tool(
        context: MiddlewareContext[CallToolRequestParams],
    ) -> ToolResult:
        del context
        raise SureSightError("RING_UNAVAILABLE", "Ring is temporarily unavailable")

    result = await ToolErrorBoundary().on_call_tool(_context(), failing_tool)
    envelope = result.structured_content

    assert result.is_error
    assert envelope is not None
    assert envelope["error_code"] == "RING_UNAVAILABLE"
    assert envelope["message"] == "Ring is temporarily unavailable"
    assert envelope["retryable"] is True
    assert require_ulid(envelope["request_id"])
    assert isinstance(result.content[0], TextContent)
    assert result.content[0].text == "Ring is temporarily unavailable"


@pytest.mark.asyncio
async def test_tool_boundary_fails_closed_for_unmapped_domain_code() -> None:
    """MCP tool boundary requirement: unmapped codes become safe internal errors."""

    async def failing_tool(
        context: MiddlewareContext[CallToolRequestParams],
    ) -> ToolResult:
        del context
        raise SureSightError("UNREGISTERED_TEST_CODE", "private backend diagnostic")

    result = await ToolErrorBoundary().on_call_tool(_context(), failing_tool)
    envelope = result.structured_content

    assert result.is_error
    assert envelope is not None
    assert envelope["error_code"] == "INTERNAL_ERROR"
    assert envelope["message"] == "An internal error occurred"
    assert envelope["retryable"] is False
    assert "private backend diagnostic" not in str(envelope)
    assert require_ulid(envelope["request_id"])


@pytest.mark.asyncio
async def test_tool_boundary_hides_unexpected_runtime_error() -> None:
    """MCP tool boundary requirement: unexpected exceptions do not escape as JSON-RPC errors."""

    async def failing_tool(
        context: MiddlewareContext[CallToolRequestParams],
    ) -> ToolResult:
        del context
        raise RuntimeError("private SQL detail: select secret_value")

    result = await ToolErrorBoundary().on_call_tool(_context(), failing_tool)
    envelope = result.structured_content

    assert result.is_error
    assert envelope is not None
    assert envelope["error_code"] == "INTERNAL_ERROR"
    assert envelope["message"] == "An internal error occurred"
    assert envelope["retryable"] is False
    assert "secret_value" not in str(envelope)
    assert require_ulid(envelope["request_id"])


@pytest.mark.asyncio
async def test_tool_boundary_preserves_successful_results() -> None:
    """MCP tool boundary requirement: successful tool results pass through unchanged."""
    successful_result = ToolResult(content="ready")

    async def successful_tool(
        context: MiddlewareContext[CallToolRequestParams],
    ) -> ToolResult:
        del context
        return successful_result

    result = await ToolErrorBoundary().on_call_tool(_context(), successful_tool)

    assert result is successful_result
    assert not result.is_error


@pytest.mark.asyncio
async def test_tool_boundary_normalizes_returned_error_results() -> None:
    """MCP tool boundary requirement: returned errors use the shared envelope."""

    async def invalid_tool(
        context: MiddlewareContext[CallToolRequestParams],
    ) -> ToolResult:
        del context
        return ToolResult(content="VALIDATION: selected option is invalid", is_error=True)

    result = await ToolErrorBoundary().on_call_tool(_context(), invalid_tool)
    envelope = result.structured_content

    assert result.is_error
    assert envelope is not None
    assert envelope["error_code"] == "VALIDATION"
    assert envelope["message"] == "selected option is invalid"
    assert envelope["retryable"] is False
    assert require_ulid(envelope["request_id"])


@pytest.mark.asyncio
async def test_tool_boundary_preserves_registered_domain_tool_errors() -> None:
    """MCP tool boundary requirement: intentional tool codes remain actionable."""
    for code in (
        "HOME_REQUIRED",
        "VIEW_NOT_ALLOWED",
        "DEVICE_NOT_FOUND",
        "MEDIA_NOT_ALLOWED",
        "NOTIFICATION_UNAVAILABLE",
        "DECLINED",
        "EXPIRED",
        "SUPERSEDED",
        "SUBSCRIPTION_INACTIVE",
    ):

        async def tool(
            context: MiddlewareContext[CallToolRequestParams],
            selected_code: str = code,
        ) -> ToolResult:
            del context
            return ToolResult(content=f"{selected_code}: actionable detail", is_error=True)

        result = await ToolErrorBoundary().on_call_tool(_context(), tool)

        assert result.structured_content is not None
        assert result.structured_content["error_code"] == code
        assert result.structured_content["message"] == "actionable detail"


@pytest.mark.asyncio
async def test_tool_boundary_preserves_subscription_application_error() -> None:
    """Stage 4 entitlement exceptions remain coded through the MCP boundary."""

    async def failing_tool(
        context: MiddlewareContext[CallToolRequestParams],
    ) -> ToolResult:
        del context
        raise ChangeApplicationError(
            "SUBSCRIPTION_INACTIVE", "Paid camera features require an active subscription"
        )

    result = await ToolErrorBoundary().on_call_tool(_context(), failing_tool)

    assert result.is_error
    assert result.structured_content is not None
    assert result.structured_content["error_code"] == "SUBSCRIPTION_INACTIVE"
    assert result.structured_content["message"] == (
        "Paid camera features require an active subscription"
    )
    assert result.structured_content["retryable"] is False
