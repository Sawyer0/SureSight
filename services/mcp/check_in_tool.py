"""Verified-session MCP actions for check-in consent and responses."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.check_in_persistence import persist_check_in_action

from suresight_core.authz.session_tokens import SessionClaims


def create_check_in_tool():
    """Create the tool endpoint with no caller identity arguments."""

    async def check_in_act(
        home_id: str,
        action: str,
        context: Context,
        check_in: str | None = None,
        answer: str | None = None,
        purpose: str | None = None,
        accepted: bool | None = None,
    ) -> object:
        state = await _verified_state(context, home_id)
        if isinstance(state, ToolResult):
            return state
        claims, pool = state
        operation = _select_operation(action, check_in, answer, purpose, accepted)
        if isinstance(operation, ToolResult):
            return operation
        return await asyncio.to_thread(
            persist_check_in_action,
            pool,
            claims,
            claims.home_id,
            operation,
            check_in,
            answer,
            purpose,
            accepted,
            datetime.now(UTC),
        )

    return check_in_act


async def _verified_state(
    context: Context, home_id: str
) -> tuple[SessionClaims, ConnectionPool[Connection[tuple[object, ...]]]] | ToolResult:
    """Load the middleware-verified identity and matching home scope."""
    claims_value = await context.get_state("suresight_session_claims")
    pool_value = await context.get_state("suresight_database_pool")
    if not isinstance(claims_value, SessionClaims) or not isinstance(pool_value, ConnectionPool):
        return ToolResult(content="Verified MCP session state is unavailable", is_error=True)
    try:
        requested_home_id = UUID(home_id)
    except ValueError:
        return ToolResult(content="VALIDATION: home_id must be a UUID", is_error=True)
    if claims_value.home_id != requested_home_id:
        return ToolResult(content="FORBIDDEN_ROLE: home does not match the session", is_error=True)
    if claims_value.role == "system_agent":
        if claims_value.member_id is not None or claims_value.user_id is not None:
            return ToolResult(content="FORBIDDEN_ROLE: system identity is invalid", is_error=True)
    elif claims_value.member_id is None or claims_value.user_id is None:
        return ToolResult(content="FORBIDDEN_ROLE: member identity is unavailable", is_error=True)
    pool = cast(ConnectionPool[Connection[tuple[object, ...]]], pool_value)
    return claims_value, pool


def _select_operation(
    action: str,
    check_in: str | None,
    answer: str | None,
    purpose: str | None,
    accepted: bool | None,
) -> str | ToolResult:
    """Validate the required fields for each public check-in action."""
    if action == "consent" and purpose in {"check_ins", "look_in"} and accepted is not None:
        return "consent"
    if action == "start":
        return "start"
    if action in {"claim", "close"} and check_in is not None:
        return action
    if action == "escalate" and check_in is not None:
        return action
    if (
        action == "answer"
        and check_in is not None
        and answer
        in {
            "okay",
            "help",
            "later",
            "away",
        }
    ):
        return "answer"
    return ToolResult(
        content="VALIDATION: unsupported or incomplete check-in action", is_error=True
    )
