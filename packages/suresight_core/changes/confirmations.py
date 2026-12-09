"""Transactional persistence for human approval requests and their races."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.authz.session_tokens import SessionClaims, SessionRole
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job

ApprovalMode = Literal["caller_only", "multi_party"]
ApprovalChannel = Literal["app", "sms", "alexa"]
ConfirmationAction = Literal["accept", "decline"]
ConfirmationStatus = Literal["pending", "approved", "declined", "expired", "superseded", "applied"]
_CONFIRMATION_LIFETIME = timedelta(minutes=15)


class ConfirmationError(SureSightError):
    """A confirmation does not exist or cannot make the requested transition."""

    def __init__(self, code: str, message: str) -> None:
        """Create a stable confirmation lifecycle error."""
        super().__init__(code, message)


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    """Persisted approval state locked for one transaction."""

    id: UUID
    home_id: UUID
    actor_member_id: UUID
    actor_user_id: UUID
    actor_role: SessionRole
    actor_can_look_in: bool
    elicitation_id: str
    langgraph_thread_id: str | None
    approval_mode: ApprovalMode
    channel: ApprovalChannel
    required_approver_ids: tuple[UUID, ...]
    approved_by_ids: tuple[UUID, ...]
    changes: tuple[dict[str, object], ...]
    batch_hash: str
    status: ConfirmationStatus
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ConfirmationTransition:
    """Result of an approval transition performed inside the caller's transaction."""

    confirmation: PendingConfirmation
    ready_to_apply: bool
    changed: bool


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
    home_id, actor_member_id, actor_user_id, approvers = _validate_creation_request(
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
        _verify_current_members(connection, claims, approvers)
        inserted = connection.execute(
            """
            INSERT INTO app.pending_confirmations (
                id, home_id, actor_member_id, actor_user_id, actor_role,
                actor_can_look_in, elicitation_id, langgraph_thread_id,
                approval_mode, channel, required_approver_ids, approved_by_ids,
                changes, batch_hash, status, expires_at
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, ARRAY[]::uuid[], %s, %s, 'pending', %s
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
                       actor_can_look_in, elicitation_id,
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
            return _confirmation_from_row(row), False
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
                       actor_can_look_in, elicitation_id,
                   langgraph_thread_id, approval_mode, channel,
                   required_approver_ids, approved_by_ids, changes,
                   batch_hash, status, expires_at
            FROM app.pending_confirmations WHERE id = %s
            """,
            (confirmation_id,),
        ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the inserted confirmation")
    return _confirmation_from_row(row), True


def lock_pending_confirmation(
    connection: Connection[tuple[object, ...]],
    confirmation_id: UUID,
) -> PendingConfirmation:
    """Lock and return one confirmation inside the caller's transaction."""
    row = connection.execute(
        """
        SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
               actor_can_look_in, elicitation_id,
               langgraph_thread_id, approval_mode, channel,
               required_approver_ids, approved_by_ids, changes,
               batch_hash, status, expires_at
        FROM app.pending_confirmations WHERE id = %s FOR UPDATE
        """,
        (confirmation_id,),
    ).fetchone()
    if row is None:
        raise ConfirmationError("NOT_FOUND", "Confirmation was not found")
    return _confirmation_from_row(row)


def record_confirmation_response(
    connection: Connection[tuple[object, ...]],
    *,
    confirmation_id: UUID,
    member_id: UUID,
    action: ConfirmationAction,
    now: datetime,
) -> ConfirmationTransition:
    """Record one current approver's response while the caller owns a transaction."""
    _require_utc(now)
    confirmation = lock_pending_confirmation(connection, confirmation_id)
    if confirmation.status != "pending":
        return ConfirmationTransition(confirmation, False, False)
    _verify_approver(connection, confirmation, member_id)
    if confirmation.expires_at <= now:
        expired = _set_status(connection, confirmation, "expired", now)
        _enqueue_terminal_work(connection, expired, action="cancel", now=now)
        return ConfirmationTransition(expired, False, True)
    if action == "decline":
        declined = _set_status(connection, confirmation, "declined", now, declined_by=member_id)
        _enqueue_terminal_work(connection, declined, action="decline", now=now)
        return ConfirmationTransition(declined, False, True)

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
    if is_complete and confirmation.approval_mode == "caller_only":
        _enqueue_resume(connection, updated, action="accept", now=now)
    return ConfirmationTransition(
        updated,
        is_complete and confirmation.approval_mode == "multi_party",
        True,
    )


def supersede_pending_confirmation(
    connection: Connection[tuple[object, ...]],
    confirmation_id: UUID,
    now: datetime,
) -> ConfirmationTransition:
    """Win the confirmation/no-answer race only while the row is still pending."""
    _require_utc(now)
    confirmation = lock_pending_confirmation(connection, confirmation_id)
    if confirmation.status != "pending":
        return ConfirmationTransition(confirmation, False, False)
    superseded = _set_status(connection, confirmation, "superseded", now)
    _enqueue_terminal_work(connection, superseded, action="cancel", now=now)
    return ConfirmationTransition(superseded, False, True)


def expire_pending_confirmations(
    connection: Connection[tuple[object, ...]],
    now: datetime,
    *,
    limit: int = 100,
) -> tuple[PendingConfirmation, ...]:
    """Expire due confirmations with SKIP LOCKED and enqueue resume/notice jobs."""
    _require_utc(now)
    if limit < 1:
        raise ValueError("limit must be at least one")
    with connection.transaction():
        rows = connection.execute(
            """
            SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
                   actor_can_look_in, elicitation_id,
                   langgraph_thread_id, approval_mode, channel,
                   required_approver_ids, approved_by_ids, changes,
                   batch_hash, status, expires_at
            FROM app.pending_confirmations
            WHERE status = 'pending' AND expires_at <= %s
            ORDER BY expires_at, id
            FOR UPDATE SKIP LOCKED
            LIMIT %s
            """,
            (now, limit),
        ).fetchall()
        expired_rows: list[PendingConfirmation] = []
        for row in rows:
            confirmation = _confirmation_from_row(row)
            expired = _set_status(connection, confirmation, "expired", now)
            _enqueue_terminal_work(connection, expired, action="cancel", now=now)
            expired_rows.append(expired)
    return tuple(expired_rows)


def _validate_creation_request(
    claims: SessionClaims,
    changes: Sequence[ValidatedChange],
    approval_mode: ApprovalMode,
    channel: ApprovalChannel,
    required_approver_ids: Sequence[UUID],
    langgraph_thread_id: str | None,
    now: datetime,
) -> tuple[UUID, UUID, UUID, tuple[UUID, ...]]:
    _require_utc(now)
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


def _verify_current_members(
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


def _verify_approver(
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


def _set_status(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    status: Literal["declined", "expired", "superseded"],
    now: datetime,
    *,
    declined_by: UUID | None = None,
) -> PendingConfirmation:
    connection.execute(
        """
        UPDATE app.pending_confirmations
        SET status = %s, declined_by_member_id = %s, updated_at = %s
        WHERE id = %s AND status = 'pending'
        """,
        (status, declined_by, now, confirmation.id),
    )
    return replace(confirmation, status=status)


def _enqueue_terminal_work(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    *,
    action: Literal["decline", "cancel"],
    now: datetime,
) -> None:
    if confirmation.langgraph_thread_id is not None:
        _enqueue_resume(connection, confirmation, action=action, now=now)
    if confirmation.status == "expired":
        enqueue_worker_job(
            connection,
            kind="change_expired",
            payload={
                "confirmation_id": str(confirmation.id),
                "member_id": str(confirmation.actor_member_id),
            },
            run_at=now,
            home_id=confirmation.home_id,
            idempotency_key=f"change-expired:{confirmation.id}",
        )


def _enqueue_resume(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    *,
    action: Literal["accept", "decline", "cancel"],
    now: datetime,
) -> None:
    if confirmation.langgraph_thread_id is None:
        raise ValueError("A LangGraph thread is required to enqueue a confirmation resume")
    enqueue_worker_job(
        connection,
        kind="confirmation_resume",
        payload={
            "confirmation_id": str(confirmation.id),
            "thread_id": confirmation.langgraph_thread_id,
            "action": action,
        },
        run_at=now,
        home_id=confirmation.home_id,
        idempotency_key=f"confirmation-resume:{confirmation.id}:{action}",
    )


def _confirmation_from_row(row: Sequence[object]) -> PendingConfirmation:
    if len(row) != 16:
        raise RuntimeError("Postgres returned an invalid confirmation row")
    changes = row[12]
    if not isinstance(changes, list):
        raise RuntimeError("Postgres returned invalid confirmation changes")
    return PendingConfirmation(
        id=_required_uuid(row[0], "id"),
        home_id=_required_uuid(row[1], "home_id"),
        actor_member_id=_required_uuid(row[2], "actor_member_id"),
        actor_user_id=_required_uuid(row[3], "actor_user_id"),
        actor_role=cast(
            SessionRole,
            _literal(
                row[4], ("holder", "manager", "person_at_home", "circle_member"), "actor_role"
            ),
        ),
        actor_can_look_in=_required_bool(row[5], "actor_can_look_in"),
        elicitation_id=_required_str(row[6], "elicitation_id"),
        langgraph_thread_id=_optional_str(row[7], "langgraph_thread_id"),
        approval_mode=cast(
            ApprovalMode, _literal(row[8], ("caller_only", "multi_party"), "approval_mode")
        ),
        channel=cast(ApprovalChannel, _literal(row[9], ("app", "sms", "alexa"), "channel")),
        required_approver_ids=_uuid_array(row[10], "required_approver_ids"),
        approved_by_ids=_uuid_array(row[11], "approved_by_ids"),
        changes=tuple(_json_object(change) for change in cast(list[object], changes)),
        batch_hash=_required_str(row[13], "batch_hash"),
        status=cast(
            ConfirmationStatus,
            _literal(
                row[14],
                ("pending", "approved", "declined", "expired", "superseded", "applied"),
                "status",
            ),
        ),
        expires_at=_required_datetime(row[15], "expires_at"),
    )


def _unique_ids(values: Sequence[UUID], field: str) -> tuple[UUID, ...]:
    result = tuple(dict.fromkeys(values))
    if len(result) != len(values):
        raise ValueError(f"{field} cannot contain duplicates")
    return result


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be an aware UTC datetime")


def _required_uuid(value: object, field: str) -> UUID:
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned a non-UUID {field}")
    return value


def _uuid_array(value: object, field: str) -> tuple[UUID, ...]:
    if not isinstance(value, list):
        raise RuntimeError(f"Postgres returned an invalid {field} UUID array")
    items = cast(list[object], value)
    if any(not isinstance(item, UUID) for item in items):
        raise RuntimeError(f"Postgres returned an invalid {field} UUID array")
    return tuple(cast(list[UUID], items))


def _required_str(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned a non-string {field}")
    return value


def _optional_str(value: object, field: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _required_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _required_bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _literal(value: object, choices: tuple[str, ...], field: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _json_object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise RuntimeError("Postgres returned a non-object change")
    result = cast(dict[object, object], value)
    if any(not isinstance(key, str) for key in result):
        raise RuntimeError("Postgres returned a non-object change")
    return cast(dict[str, object], result)
