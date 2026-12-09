"""Verified-session MCP actions for ranked circle emergencies."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.emergencies.actions import (
    EmergencyAction,
    EmergencyReason,
    apply_emergency_action,
)
from suresight_core.emergencies.errors import EmergencyError


def create_emergency_tool():
    """Create the emergency endpoint with no caller identity arguments."""

    async def emergency_act(
        home_id: str,
        action: str,
        context: Context,
        emergency: str | None = None,
        kind: str | None = None,
    ) -> object:
        state = await _verified_state(context, home_id, action, kind)
        if isinstance(state, ToolResult):
            return state
        claims, pool, requested_home_id = state
        emergency_id = _parse_emergency_id(emergency)
        return await asyncio.to_thread(
            _persist_emergency_action,
            pool,
            claims,
            requested_home_id,
            cast(EmergencyAction, action),
            emergency_id,
            emergency,
            cast(EmergencyReason | None, kind),
            datetime.now(UTC),
        )

    return emergency_act


async def _verified_state(
    context: Context, home_id: str, action: str, kind: str | None
) -> tuple[SessionClaims, ConnectionPool[Connection[tuple[object, ...]]], UUID] | ToolResult:
    """Load the verified identity and validate its scope and action."""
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
        if claims_value.member_id is not None or action != "send":
            return ToolResult(content="FORBIDDEN_ROLE: system agent may only send", is_error=True)
    elif claims_value.member_id is None or action == "send":
        return ToolResult(
            content="FORBIDDEN_ROLE: member identity or action is invalid", is_error=True
        )
    if action not in {"send", "claim", "close"}:
        return ToolResult(content="VALIDATION: unsupported emergency action", is_error=True)
    if action == "send" and kind not in {
        "check_in_missed",
        "check_in_help",
        "camera_dark_no_answer",
    }:
        return ToolResult(content="VALIDATION: a valid emergency kind is required", is_error=True)
    pool = cast(ConnectionPool[Connection[tuple[object, ...]]], pool_value)
    return claims_value, pool, requested_home_id


def _parse_emergency_id(value: str | None) -> UUID | None:
    """Parse an ID when supplied; other references are resolved by the repository."""
    if value is None:
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _persist_emergency_action(
    pool: ConnectionPool[Connection[tuple[object, ...]]],
    claims: SessionClaims,
    home_id: UUID,
    action: EmergencyAction,
    emergency_id: UUID | None,
    emergency_ref: str | None,
    reason: EmergencyReason | None,
    now: datetime,
) -> object:
    """Resolve a short reference and apply one emergency action atomically."""
    with pool.connection() as connection, connection.transaction():
        try:
            if emergency_id is None and emergency_ref is not None and action != "send":
                row = connection.execute(
                    "SELECT id FROM app.emergencies WHERE home_id = %s AND short_ref = %s",
                    (home_id, emergency_ref),
                ).fetchone()
                if row is not None and isinstance(row[0], UUID):
                    emergency_id = row[0]
            selected_id = apply_emergency_action(
                connection,
                action=action,
                home_id=home_id,
                emergency_id=emergency_id,
                member_id=claims.member_id,
                user_id=claims.user_id,
                member_role=claims.role,
                reason=reason,
                now=now,
            )
            return {
                "status": "SENT" if action == "send" else action.upper(),
                "emergency_id": str(selected_id),
            }
        except EmergencyError as error:
            return ToolResult(content=f"{error.code}: {error}", is_error=True)
