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

_INDEPENDENT_ACCESS_CHANGE_TYPES = frozenset(
    {
        "invite_person_at_home",
        "invite_member",
        "set_manager",
        "set_person_at_home",
        "set_look_in_access",
        "set_camera_virtual_sensors",
    }
)
_INDEPENDENT_RESIDENT_CHANGE_TYPES = frozenset({"set_media_sharing"})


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
    if any(change.kind == "set_person_at_home" for change in changes) and claims.role not in {
        "holder",
        "manager",
    }:
        raise ValueError("only a holder or manager can assign resident status")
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
    requires_independent_approver = any(
        change.kind
        in _INDEPENDENT_ACCESS_CHANGE_TYPES | _INDEPENDENT_RESIDENT_CHANGE_TYPES
        for change in changes
    )
    if requires_independent_approver:
        if approval_mode != "multi_party" or not approvers or claims.member_id in approvers:
            raise ValueError(
                "this change requires approval from a different accepted member"
            )
    elif not approvers or claims.member_id not in approvers:
        raise ValueError("the caller must be one of the required approvers")
    if approval_mode == "caller_only" and approvers != (claims.member_id,):
        raise ValueError("caller_only confirmations require only the caller as approver")
    if approval_mode == "multi_party" and len(approvers) < 2 and not requires_independent_approver:
        raise ValueError("multi_party confirmations require at least two approvers")
    if approval_mode == "caller_only" and channel == "app" and not langgraph_thread_id:
        raise ValueError("caller-only app confirmations require a LangGraph thread")


def verify_current_members(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    approvers: tuple[UUID, ...],
    changes: Sequence[ValidatedChange],
) -> None:
    if claims.home_id is None or claims.member_id is None or claims.user_id is None:
        raise ConfirmationError("FORBIDDEN_ROLE", "A verified member session is required")
    independent_access_change = any(
        change.kind in _INDEPENDENT_ACCESS_CHANGE_TYPES for change in changes
    )
    independent_resident_approval = any(
        change.kind in _INDEPENDENT_RESIDENT_CHANGE_TYPES for change in changes
    )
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
    if independent_resident_approval and len(approvers) != 1:
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "Media sharing requires exactly one independent resident approver"
        )
    if independent_access_change and any(
        row[1] == claims.user_id for row in rows if row[0] in approvers
    ):
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "This change requires approval from a different verified user"
        )
    if independent_access_change and any(
        row[2] not in {"holder", "manager"} for row in rows if row[0] in approvers
    ):
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "This change requires an accepted holder or manager approver"
        )
    if independent_resident_approval:
        resident_approvers = [row for row in rows if row[0] in approvers and row[3] is True]
        if len(resident_approvers) != 1 or resident_approvers[0][1] == claims.user_id:
            raise ConfirmationError(
                "FORBIDDEN_ROLE", "Media sharing requires a different resident approver"
            )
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
    requires_manager_approver = any(
        change.get("type") in _INDEPENDENT_ACCESS_CHANGE_TYPES
        for change in confirmation.changes
    )
    if requires_manager_approver and (
        member_id == confirmation.actor_member_id
        or row[0] == confirmation.actor_user_id
        or row[1] not in {"holder", "manager"}
    ):
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "This change requires a different holder or manager"
        )
    if (
        any(
            change.get("type") in _INDEPENDENT_RESIDENT_CHANGE_TYPES
            for change in confirmation.changes
        )
        and (row[0] == confirmation.actor_user_id or row[2] is not True)
    ):
        raise ConfirmationError(
            "FORBIDDEN_ROLE", "Media sharing requires approval by a different resident"
        )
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
