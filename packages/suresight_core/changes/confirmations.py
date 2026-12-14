"""Transactional persistence for human approval requests and their races."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmation_policy import (
    require_utc,
    validate_creation_request,
    verify_approver,
    verify_current_members,
)
from suresight_core.changes.confirmation_rows import confirmation_from_row
from suresight_core.changes.confirmation_transitions import (
    enqueue_confirmation_resume,
    enqueue_terminal_work,
    set_confirmation_status,
)
from suresight_core.changes.confirmation_types import (
    ApprovalChannel,
    ApprovalMode,
    ConfirmationAction,
    ConfirmationError,
    ConfirmationStatus,
    ConfirmationTransition,
    PendingConfirmation,
)
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job

_CONFIRMATION_LIFETIME = timedelta(minutes=15)


def create_pending_confirmation(
    connection: Connection[tuple[object, ...]],
    *,
    claims: SessionClaims,
    changes: Sequence[ValidatedChange],
    approval_mode: ApprovalMode,
    channel: ApprovalChannel,
    required_approver_ids: Sequence[UUID],
    now: datetime,
    langgraph_thread_id: str | None = None,
) -> tuple[PendingConfirmation, bool]:
    """Insert one pending batch or return the existing row for its dedupe key."""
    home_id, actor_member_id, actor_user_id, approvers = validate_creation_request(
        claims,
        changes,
        approval_mode,
        channel,
        required_approver_ids,
        langgraph_thread_id,
        now,
    )

    change_values = tuple(change.as_json() for change in changes)
    digest = canonical_batch_hash(changes)
    confirmation_id = uuid4()
    elicitation_id = new_ulid()
    expires_at = now + _CONFIRMATION_LIFETIME
    with connection.transaction():
        verify_current_members(connection, claims, approvers, changes)
        inserted = connection.execute(
            """
            INSERT INTO app.pending_confirmations (
                id, home_id, actor_member_id, actor_user_id, actor_role,
                actor_can_look_in, actor_is_person_at_home, elicitation_id, langgraph_thread_id,
                approval_mode, channel, required_approver_ids, approved_by_ids,
                changes, batch_hash, status, expires_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                ARRAY[]::uuid[], %s, %s, 'pending', %s
            )
            ON CONFLICT (home_id, actor_member_id, batch_hash) WHERE status = 'pending'
            DO NOTHING
            RETURNING id
            """,
            (
                confirmation_id,
                home_id,
                actor_member_id,
                actor_user_id,
                claims.role,
                claims.can_look_in,
                claims.is_person_at_home,
                elicitation_id,
                langgraph_thread_id,
                approval_mode,
                channel,
                list(approvers),
                Jsonb(list(change_values)),
                digest,
                expires_at,
            ),
        ).fetchone()
        if inserted is None:
            row = connection.execute(
                """
                SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
                       actor_can_look_in, actor_is_person_at_home, elicitation_id,
                       langgraph_thread_id, approval_mode, channel,
                       required_approver_ids, approved_by_ids, changes,
                       batch_hash, status, expires_at
                FROM app.pending_confirmations
                WHERE home_id = %s AND actor_member_id = %s AND batch_hash = %s
                  AND status = 'pending'
                FOR UPDATE
                """,
                (home_id, actor_member_id, digest),
            ).fetchone()
            if row is None:
                raise RuntimeError("A pending confirmation conflict had no matching row")
            return confirmation_from_row(row), False
        if approval_mode == "multi_party":
            for approver_id in approvers:
                if approver_id == actor_member_id:
                    continue
                enqueue_worker_job(
                    connection,
                    kind="change_confirmation",
                    payload={
                        "confirmation_id": str(confirmation_id),
                        "member_id": str(approver_id),
                        "actor_member_id": str(actor_member_id),
                    },
                    run_at=now,
                    home_id=home_id,
                    idempotency_key=f"change-confirmation:{confirmation_id}:{approver_id}",
                )
        row = connection.execute(
            """
                SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
                       actor_can_look_in, actor_is_person_at_home, elicitation_id,
                   langgraph_thread_id, approval_mode, channel,
                   required_approver_ids, approved_by_ids, changes,
                   batch_hash, status, expires_at
            FROM app.pending_confirmations WHERE id = %s
            """,
            (confirmation_id,),
        ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the inserted confirmation")
    return confirmation_from_row(row), True


def lock_pending_confirmation(
    connection: Connection[tuple[object, ...]],
    confirmation_id: UUID,
) -> PendingConfirmation:
    """Lock and return one confirmation inside the caller's transaction."""
    row = connection.execute(
        """
        SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
               actor_can_look_in, actor_is_person_at_home, elicitation_id,
               langgraph_thread_id, approval_mode, channel,
               required_approver_ids, approved_by_ids, changes,
               batch_hash, status, expires_at
        FROM app.pending_confirmations WHERE id = %s FOR UPDATE
        """,
        (confirmation_id,),
    ).fetchone()
    if row is None:
        raise ConfirmationError("NOT_FOUND", "Confirmation was not found")
    return confirmation_from_row(row)


def record_confirmation_response(
    connection: Connection[tuple[object, ...]],
    *,
    confirmation_id: UUID,
    member_id: UUID,
    action: ConfirmationAction,
    now: datetime,
    enqueue_resume: bool = True,
) -> ConfirmationTransition:
    """Record one current approver's response while the caller owns a transaction."""
    require_utc(now)
    confirmation = lock_pending_confirmation(connection, confirmation_id)
    if confirmation.status != "pending":
        return ConfirmationTransition(confirmation, False, False)
    approver_user_id, approver_role, approver_is_person_at_home = verify_approver(
        connection, confirmation, member_id
    )
    if confirmation.expires_at <= now:
        expired = set_confirmation_status(connection, confirmation, "expired", now)
        enqueue_terminal_work(connection, expired, action="cancel", now=now)
        return ConfirmationTransition(expired, False, True)
    if action == "decline":
        _record_confirmation_response(
            connection,
            confirmation.id,
            member_id,
            approver_user_id,
            approver_role,
            approver_is_person_at_home,
            "declined",
            now,
        )
        declined = set_confirmation_status(
            connection, confirmation, "declined", now, declined_by=member_id
        )
        enqueue_terminal_work(connection, declined, action="decline", now=now)
        return ConfirmationTransition(declined, False, True)

    _record_confirmation_response(
        connection,
        confirmation.id,
        member_id,
        approver_user_id,
        approver_role,
        approver_is_person_at_home,
        "approved",
        now,
    )
    approved_ids = tuple(dict.fromkeys((*confirmation.approved_by_ids, member_id)))
    is_complete = set(confirmation.required_approver_ids) <= set(approved_ids)
    status: ConfirmationStatus = "approved" if is_complete else "pending"
    connection.execute(
        """
        UPDATE app.pending_confirmations
        SET approved_by_ids = %s, status = %s, updated_at = %s
        WHERE id = %s AND status = 'pending'
        """,
        (list(approved_ids), status, now, confirmation.id),
    )
    updated = replace(confirmation, approved_by_ids=approved_ids, status=status)
    if is_complete and confirmation.approval_mode == "caller_only" and enqueue_resume:
        enqueue_confirmation_resume(connection, updated, action="accept", now=now)
    return ConfirmationTransition(
        updated,
        is_complete and confirmation.approval_mode == "multi_party",
        True,
    )


def _record_confirmation_response(
    connection: Connection[tuple[object, ...]],
    confirmation_id: UUID,
    member_id: UUID,
    user_id: UUID,
    actor_role: str,
    actor_is_person_at_home: bool,
    action: Literal["approved", "declined"],
    now: datetime,
) -> None:
    connection.execute(
        """INSERT INTO app.confirmation_responses (
               confirmation_id, member_id, user_id, actor_role,
               actor_is_person_at_home, action, created_at
           ) VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (confirmation_id, member_id, action) DO NOTHING""",
        (
            confirmation_id,
            member_id,
            user_id,
            actor_role,
            actor_is_person_at_home,
            action,
            now,
        ),
    )


def supersede_pending_confirmation(
    connection: Connection[tuple[object, ...]],
    confirmation_id: UUID,
    now: datetime,
) -> ConfirmationTransition:
    """Win the confirmation/no-answer race only while the row is still pending."""
    require_utc(now)
    confirmation = lock_pending_confirmation(connection, confirmation_id)
    if confirmation.status != "pending":
        return ConfirmationTransition(confirmation, False, False)
    superseded = set_confirmation_status(connection, confirmation, "superseded", now)
    enqueue_terminal_work(connection, superseded, action="cancel", now=now)
    return ConfirmationTransition(superseded, False, True)
