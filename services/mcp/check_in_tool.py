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

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.checkins.actions import (
    CheckInAnswer,
    ConsentPurpose,
    VerifiedResidentChannel,
    answer_check_in,
    create_extra_check_in,
    record_person_at_home_consent,
)
from suresight_core.checkins.errors import CheckInError
from suresight_core.domain.errors import SureSightError
from suresight_core.emergencies.actions import (
    EmergencyAction,
    apply_emergency_action,
    escalate_missed_check_in,
)

_CHECKIN_CONSENT_TEXT_VERSION = "check-ins-v1"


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
            _persist_check_in_action,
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


def _persist_check_in_action(
    pool: ConnectionPool[Connection[tuple[object, ...]]],
    claims: SessionClaims,
    home_id: UUID | None,
    operation: str,
    check_in_ref: str | None,
    answer_value: str | None,
    purpose_value: str | None,
    accepted: bool | None,
    now: datetime,
) -> object:
    """Run one check-in action within a transaction."""
    if home_id is None:
        return ToolResult(content="FORBIDDEN_ROLE: member identity is unavailable", is_error=True)
    with pool.connection() as connection, connection.transaction():
        try:
            if operation == "escalate":
                if check_in_ref is None:
                    raise CheckInError("VALIDATION", "A check-in reference is required")
                check_in_id = _find_check_in(connection, home_id, check_in_ref)
                emergency_id = escalate_missed_check_in(
                    connection,
                    home_id=home_id,
                    check_in_id=check_in_id,
                    actor_role=claims.role,
                    now=now,
                )
                return {"status": "ESCALATED", "emergency_id": str(emergency_id)}
            if claims.member_id is None or claims.user_id is None:
                raise CheckInError("FORBIDDEN_ROLE", "Verified member identity is unavailable")
            if operation == "consent":
                return _persist_consent(connection, claims, home_id, purpose_value, accepted, now)
            if operation == "start":
                return _persist_start(connection, claims, home_id, now)
            return _persist_response(
                connection, claims, home_id, operation, check_in_ref, answer_value, now
            )
        except SureSightError as error:
            return ToolResult(content=f"{error.code}: {error}", is_error=True)


def _persist_consent(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    home_id: UUID,
    purpose_value: str | None,
    accepted: bool | None,
    now: datetime,
) -> dict[str, str]:
    """Record the resident's consent using only verified session identity."""
    if purpose_value is None or accepted is None:
        raise CheckInError("VALIDATION", "Consent fields are required")
    if claims.member_id is None or claims.user_id is None:
        raise CheckInError("FORBIDDEN_ROLE", "Verified member identity is unavailable")
    record_person_at_home_consent(
        connection,
        home_id=home_id,
        member_id=claims.member_id,
        user_id=claims.user_id,
        purpose=cast(ConsentPurpose, purpose_value),
        accepted=accepted,
        channel=cast(VerifiedResidentChannel, claims.channel),
        consent_text_version=_CHECKIN_CONSENT_TEXT_VERSION,
        now=now,
    )
    return {"status": "CONSENT_RECORDED" if accepted else "CONSENT_REVOKED"}


def _persist_start(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    home_id: UUID,
    now: datetime,
) -> dict[str, str]:
    """Create one opt-in extra check-in for the verified requester."""
    if claims.member_id is None or claims.user_id is None:
        raise CheckInError("FORBIDDEN_ROLE", "Verified member identity is unavailable")
    check_in_id = create_extra_check_in(
        connection,
        home_id=home_id,
        member_id=claims.member_id,
        user_id=claims.user_id,
        member_role=claims.role,
        now=now,
    )
    return {"status": "STARTED", "check_in_id": str(check_in_id)}


def _persist_response(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    home_id: UUID,
    operation: str,
    check_in_ref: str | None,
    answer_value: str | None,
    now: datetime,
) -> dict[str, str]:
    """Answer a check-in or update its linked circle emergency."""
    if check_in_ref is None:
        raise CheckInError("VALIDATION", "A check-in reference is required")
    check_in_id = _find_check_in(connection, home_id, check_in_ref)
    if operation in {"claim", "close"}:
        return _update_linked_emergency(connection, claims, home_id, check_in_id, operation, now)
    if answer_value is None or claims.member_id is None or claims.user_id is None:
        raise CheckInError("VALIDATION", "Verified member identity and answer are required")
    status = answer_check_in(
        connection,
        home_id=home_id,
        check_in_id=check_in_id,
        member_id=claims.member_id,
        user_id=claims.user_id,
        member_role=claims.role,
        channel=cast(VerifiedResidentChannel, claims.channel),
        answer=cast(CheckInAnswer, answer_value),
        now=now,
    )
    return {"status": status, "check_in_id": str(check_in_id)}


def _find_check_in(
    connection: Connection[tuple[object, ...]], home_id: UUID, check_in_ref: str
) -> UUID:
    """Resolve a home-scoped check-in UUID or short reference."""
    row = connection.execute(
        """
        SELECT id FROM app.check_ins
        WHERE home_id = %s AND (id::text = %s OR short_ref = %s)
        """,
        (home_id, check_in_ref, check_in_ref),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise CheckInError("NOT_FOUND", "The check-in does not exist")
    return row[0]


def _update_linked_emergency(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    home_id: UUID,
    check_in_id: UUID,
    operation: str,
    now: datetime,
) -> dict[str, str]:
    """Claim or close the active escalation tied to a check-in."""
    emergency_row = connection.execute(
        """
        SELECT id FROM app.emergencies
        WHERE home_id = %s AND check_in_id = %s AND status IN ('open', 'claimed')
        ORDER BY created_at DESC LIMIT 1
        """,
        (home_id, check_in_id),
    ).fetchone()
    if emergency_row is None or not isinstance(emergency_row[0], UUID):
        raise CheckInError("NOT_FOUND", "No active emergency is linked to this check-in")
    if claims.member_id is None or claims.user_id is None:
        raise CheckInError("FORBIDDEN_ROLE", "Verified member identity is unavailable")
    emergency_id = apply_emergency_action(
        connection,
        action=cast(EmergencyAction, operation),
        home_id=home_id,
        emergency_id=emergency_row[0],
        member_id=claims.member_id,
        user_id=claims.user_id,
        member_role=claims.role,
        reason=None,
        now=now,
    )
    return {"status": operation.upper(), "emergency_id": str(emergency_id)}
