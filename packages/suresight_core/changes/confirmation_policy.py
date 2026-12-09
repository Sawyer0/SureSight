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
    approvers = _unique_ids(required_approver_ids, "required_approver_ids")
    if not approvers or claims.member_id not in approvers:
        raise ValueError("the caller must be one of the required approvers")
    if approval_mode == "caller_only" and approvers != (claims.member_id,):
        raise ValueError("caller_only confirmations require only the caller as approver")
    if approval_mode == "multi_party" and len(approvers) < 2:
        raise ValueError("multi_party confirmations require at least two approvers")
    if approval_mode == "caller_only" and channel == "app" and not langgraph_thread_id:
        raise ValueError("caller-only app confirmations require a LangGraph thread")
    return claims.home_id, claims.member_id, claims.user_id, approvers


def verify_current_members(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    approvers: tuple[UUID, ...],
) -> None:
    if claims.home_id is None or claims.member_id is None or claims.user_id is None:
        raise ConfirmationError("FORBIDDEN_ROLE", "A verified member session is required")
    rows = connection.execute(
        """
        SELECT id FROM app.members
        WHERE home_id = %s AND invite_status = 'accepted'
          AND id = ANY(%s) FOR SHARE
        """,
        (claims.home_id, list({*approvers, claims.member_id})),
    ).fetchall()
    if {row[0] for row in rows} != {*approvers, claims.member_id}:
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "A required approver is not an accepted home member"
        )
    actor = connection.execute(
        """
        SELECT user_id, role, can_look_in FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (claims.member_id, claims.home_id),
    ).fetchone()
    if actor != (claims.user_id, claims.role, claims.can_look_in):
        raise ConfirmationError("FORBIDDEN_ROLE", "The verified caller role has changed")


def verify_approver(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    member_id: UUID,
) -> None:
    if member_id not in confirmation.required_approver_ids:
        raise ConfirmationError("FORBIDDEN_ROLE", "This member is not a required approver")
    row = connection.execute(
        """
        SELECT 1 FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (member_id, confirmation.home_id),
    ).fetchone()
    if row is None:
        raise ConfirmationError("FORBIDDEN_ROLE", "Approver membership is no longer active")


def _unique_ids(values: Sequence[UUID], field: str) -> tuple[UUID, ...]:
    result = tuple(dict.fromkeys(values))
    if len(result) != len(values):
        raise ValueError(f"{field} cannot contain duplicates")
    return result


def require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be an aware UTC datetime")
