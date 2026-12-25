"""Deterministic policy checks for confirmation creation and approval."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmation_types import (
    ApprovalChannel,
    ApprovalMode,
    ConfirmationError,
    PendingConfirmation,
)
from suresight_core.changes.contracts import ValidatedChange

_CALLER_OWNED_CHANGE_TYPES = frozenset(
    {
        "set_look_in_pause",
        "set_away",
        "set_camera_checks",
        "set_camera_virtual_sensors",
        "set_alert_preferences",
        "set_package_wait_hours",
        "set_watch",
        "set_nightly_sweep",
        "set_storm_check",
    }
)


def validate_creation_request(
    claims: SessionClaims,
    changes: Sequence[ValidatedChange],
    approval_mode: ApprovalMode,
    channel: ApprovalChannel,
    required_approver_ids: Sequence[UUID],
    langgraph_thread_id: str | None,
    now: datetime,
) -> tuple[UUID, UUID, UUID, tuple[UUID, ...]]:
    require_utc(now)
    if claims.role == "system_agent" or claims.home_id is None or claims.member_id is None:
        raise ValueError("Only a verified home member can create a change confirmation")
    if claims.user_id is None:
        raise ValueError("A member confirmation requires a verified user ID")
    if claims.channel != channel:
        raise ValueError("The confirmation channel must match the verified session")
    if not changes:
        raise ValueError("changes are required")
    if any(change.kind not in _CALLER_OWNED_CHANGE_TYPES for change in changes):
        raise ValueError("this change is not available to the V1 account holder")
    approvers = _unique_ids(required_approver_ids, "required_approver_ids")
    _validate_approval_requirements(
        claims,
        changes,
        approval_mode,
        channel,
        approvers,
        langgraph_thread_id,
    )
    return claims.home_id, claims.member_id, claims.user_id, approvers


def _validate_approval_requirements(
    claims: SessionClaims,
    changes: Sequence[ValidatedChange],
    approval_mode: ApprovalMode,
    channel: ApprovalChannel,
    approvers: tuple[UUID, ...],
    langgraph_thread_id: str | None,
) -> None:
    if approval_mode != "caller_only":
        raise ValueError("V1 change confirmations require the verified caller as approver")
    if approvers != (claims.member_id,):
        raise ValueError("caller-only confirmations require only the verified caller")
    if channel == "app" and not langgraph_thread_id:
        raise ValueError("caller-only app confirmations require a LangGraph thread")


def verify_current_members(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    approvers: tuple[UUID, ...],
    changes: Sequence[ValidatedChange],
) -> None:
    if claims.home_id is None or claims.member_id is None or claims.user_id is None:
        raise ConfirmationError("FORBIDDEN_ROLE", "A verified member session is required")
    if any(change.kind not in _CALLER_OWNED_CHANGE_TYPES for change in changes):
        raise ConfirmationError("FORBIDDEN_ROLE", "This change is not available in V1")
    rows = connection.execute(
        """
        SELECT id, user_id, role, is_person_at_home FROM app.members
        WHERE home_id = %s AND invite_status = 'accepted'
          AND id = ANY(%s) FOR SHARE
        """,
        (claims.home_id, list({*approvers, claims.member_id})),
    ).fetchall()
    if {row[0] for row in rows} != {*approvers, claims.member_id}:
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "A required approver is not an accepted home member"
        )
    if approvers != (claims.member_id,):
        raise ConfirmationError("FORBIDDEN_ROLE", "Only the verified caller can approve V1 changes")
    actor = connection.execute(
        """
        SELECT user_id, role, can_look_in, is_person_at_home FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (claims.member_id, claims.home_id),
    ).fetchone()
    if actor != (
        claims.user_id,
        claims.role,
        claims.can_look_in,
        claims.is_person_at_home,
    ):
        raise ConfirmationError("FORBIDDEN_ROLE", "The verified caller role has changed")


def verify_approver(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    member_id: UUID,
) -> tuple[UUID, str, bool]:
    if confirmation.approval_mode != "caller_only":
        raise ConfirmationError("FORBIDDEN_ROLE", "This confirmation is not available in V1")
    for change in confirmation.changes:
        kind = change.get("type")
        if not isinstance(kind, str) or kind not in _CALLER_OWNED_CHANGE_TYPES:
            raise ConfirmationError("FORBIDDEN_ROLE", "This confirmation is not available in V1")
    if member_id not in confirmation.required_approver_ids:
        raise ConfirmationError("FORBIDDEN_ROLE", "This member is not a required approver")
    row = connection.execute(
        """
        SELECT user_id, role, is_person_at_home FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (member_id, confirmation.home_id),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID) or not isinstance(row[1], str):
        raise ConfirmationError("FORBIDDEN_ROLE", "Approver membership is no longer active")
    if member_id != confirmation.actor_member_id or row[0] != confirmation.actor_user_id:
        raise ConfirmationError("FORBIDDEN_ROLE", "Only the initiating account holder can approve")
    if type(row[2]) is not bool:
        raise RuntimeError("Postgres returned an invalid approver resident flag")
    return row[0], row[1], row[2]


def _unique_ids(values: Sequence[UUID], field: str) -> tuple[UUID, ...]:
    result = tuple(dict.fromkeys(values))
    if len(result) != len(values):
        raise ValueError(f"{field} cannot contain duplicates")
    return result


def require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be an aware UTC datetime")
