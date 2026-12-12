"""Persist verified MCP check-in and escalation actions."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.checkins.actions import CheckInAnswer, answer_check_in, create_extra_check_in
from suresight_core.checkins.consent import (
    ConsentPurpose,
    VerifiedResidentChannel,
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


def persist_check_in_action(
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
        member_is_person_at_home=claims.is_person_at_home,
        reason=None,
        now=now,
    )
    return {"status": operation.upper(), "emergency_id": str(emergency_id)}
