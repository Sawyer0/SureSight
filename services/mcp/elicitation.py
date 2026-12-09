"""MCP 2026-07-28 URL-mode approval results for caller-only confirmations."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from fastmcp.tools import InputRequiredToolResult

from mcp.types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult


def confirmation_url_result(
    confirmation_id: UUID | str,
    *,
    elicitation_id: str,
    app_origin: str,
    message: str = "Review and approve this change in SureSight.",
) -> InputRequiredToolResult:
    """Build a modern MCP URL elicitation that resumes with opaque confirmation state."""
    parsed_confirmation_id = _parse_confirmation_id(confirmation_id)
    if not elicitation_id or elicitation_id != elicitation_id.strip():
        raise ValueError("elicitation_id must be a non-empty opaque identifier")
    confirm_url = _confirmation_url(app_origin, parsed_confirmation_id)
    if not message.strip():
        raise ValueError("The confirmation elicitation message is required")

    request = ElicitRequest(
        params=ElicitRequestURLParams(
            mode="url",
            message=message,
            url=confirm_url,
        )
    )
    input_required = InputRequiredResult(
        input_requests={elicitation_id: request},
        request_state=elicitation_id,
    )
    return InputRequiredToolResult(input_required)


def _confirmation_url(app_origin: str, confirmation_id: UUID) -> str:
    """Validate an origin-only URL and append one canonical confirmation path."""
    if not app_origin or app_origin != app_origin.strip():
        raise ValueError("app_origin must be an absolute HTTP(S) origin")
    if any(ord(character) <= 0x20 for character in app_origin):
        raise ValueError("app_origin cannot contain whitespace or control characters")
    try:
        parsed = urlsplit(app_origin)
        port = parsed.port
    except ValueError as error:
        raise ValueError("app_origin must contain a valid HTTP(S) authority") from error
    if port is not None and not 0 <= port <= 65535:
        raise ValueError("app_origin must contain a valid HTTP(S) authority")

    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "app_origin must be an origin without credentials, path, query, or fragment"
        )

    path = f"/confirm/{confirmation_id}"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _parse_confirmation_id(confirmation_id: UUID | str) -> UUID:
    """Require one canonicalizable UUID before using it as state or a path segment."""
    if isinstance(confirmation_id, UUID):
        return confirmation_id
    if type(confirmation_id) is not str:
        raise ValueError("confirmation_id must be a UUID")
    try:
        return UUID(confirmation_id)
    except ValueError as error:
        raise ValueError("confirmation_id must be a UUID") from error
