"""Route MCP change batches through persisted confirmation records."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

from fastmcp.tools.base import ToolResult
from psycopg import Connection
from services.mcp.elicitation import confirmation_url_result

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmation_types import ApprovalChannel, ApprovalMode
from suresight_core.changes.confirmations import create_pending_confirmation
from suresight_core.changes.contracts import ValidatedChange
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def create_confirmation(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    validated: tuple[ValidatedChange, ...],
    required_ids: tuple[UUID, ...],
    approval_mode: ApprovalMode,
    now: datetime,
    app_origin: str,
) -> object:
    """Persist a validated change batch and return its approval prompt."""
    thread_id = verified_thread_id(claims) if approval_mode == "caller_only" else None
    if approval_mode == "caller_only" and claims.channel == "app" and thread_id is None:
        return ToolResult(
            content="CONFLICT: the verified LangGraph thread identity is unavailable",
            is_error=True,
        )
    try:
        confirmation, _created = create_pending_confirmation(
            connection,
            claims=claims,
            changes=validated,
            approval_mode=approval_mode,
            channel=cast(ApprovalChannel, claims.channel),
            required_approver_ids=required_ids,
            now=now,
            langgraph_thread_id=thread_id,
        )
    except SureSightError as error:
        return error_result(error)
    except (TypeError, ValueError) as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)
    return pending_change_result(
        confirmation.id,
        confirmation.elicitation_id,
        confirmation.required_approver_ids,
        caller_only=approval_mode == "caller_only",
        channel=claims.channel,
        app_origin=app_origin,
    )


def route_existing_confirmation(
    claims: SessionClaims,
    prior: tuple[UUID, str, tuple[UUID, ...], str],
    app_origin: str,
) -> object:
    """Return the approval prompt for a matching pending batch."""
    confirmation_id, status, required_ids, elicitation_id = prior
    if status != "pending":
        raise RuntimeError("Only a pending confirmation can be routed for reuse")
    return pending_change_result(
        confirmation_id,
        elicitation_id,
        required_ids,
        caller_only=required_ids == (claims.member_id,),
        channel=claims.channel,
        app_origin=app_origin,
    )


def active_person_at_home_ids(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> tuple[UUID, ...]:
    """Return accepted person-at-home members in stable order."""
    rows = connection.execute(
        """
        SELECT id FROM app.members
        WHERE home_id = %s AND role = 'person_at_home' AND invite_status = 'accepted'
        ORDER BY id
        """,
        (home_id,),
    ).fetchall()
    if not all(isinstance(row[0], UUID) for row in rows):
        raise RuntimeError("Postgres returned an invalid person_at_home membership")
    return tuple(cast(UUID, row[0]) for row in rows)


def active_camera_settings_approver_ids(
    connection: Connection[tuple[object, ...]], home_id: UUID, requester_member_id: UUID
) -> tuple[UUID, ...]:
    """Choose one accepted holder/manager distinct from a camera-settings requester."""
    rows = connection.execute(
        """SELECT id FROM app.members
           WHERE home_id = %s AND invite_status = 'accepted'
             AND role IN ('holder', 'manager') AND id <> %s
           ORDER BY CASE role WHEN 'holder' THEN 0 ELSE 1 END, id
           LIMIT 1""",
        (home_id, requester_member_id),
    ).fetchall()
    if not all(isinstance(row[0], UUID) for row in rows):
        raise RuntimeError("Postgres returned invalid camera settings approver membership")
    return tuple(cast(UUID, row[0]) for row in rows)


def find_pending_confirmation(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    batch_hash: str,
    now: datetime,
) -> tuple[UUID, str, tuple[UUID, ...], str] | None:
    """Lock and return a matching active confirmation, expiring stale rows."""
    row = connection.execute(
        """
        SELECT id, status, required_approver_ids, elicitation_id, expires_at,
               home_id, actor_member_id, langgraph_thread_id
        FROM app.pending_confirmations
        WHERE home_id = %s AND actor_member_id = %s AND batch_hash = %s
          AND status = 'pending'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        FOR UPDATE
        """,
        (claims.home_id, claims.member_id, batch_hash),
    ).fetchone()
    if row is None:
        return None
    (
        confirmation_id,
        status,
        approver_values,
        elicitation_id,
        expires_at,
        home_id,
        member_id,
        thread_id,
    ) = row
    if not isinstance(confirmation_id, UUID) or not isinstance(status, str):
        raise RuntimeError("Postgres returned an invalid confirmation record")
    if not isinstance(approver_values, list) or not all(
        isinstance(value, UUID) for value in cast(list[object], approver_values)
    ):
        raise RuntimeError("Postgres returned invalid required approver identifiers")
    if not isinstance(elicitation_id, str) or not isinstance(expires_at, datetime):
        raise RuntimeError("Postgres returned invalid pending confirmation metadata")
    if not isinstance(home_id, UUID) or not isinstance(member_id, UUID):
        raise RuntimeError("Postgres returned invalid pending confirmation ownership")
    if thread_id is not None and not isinstance(thread_id, str):
        raise RuntimeError("Postgres returned an invalid confirmation thread identifier")
    if expires_at <= now:
        connection.execute(
            "UPDATE app.pending_confirmations SET status = 'expired', updated_at = %s "
            "WHERE id = %s AND status = 'pending'",
            (now, confirmation_id),
        )
        enqueue_worker_job(
            connection,
            kind="change_expired",
            payload={"confirmation_id": str(confirmation_id), "member_id": str(member_id)},
            run_at=now,
            home_id=home_id,
            idempotency_key=f"change-expired:{confirmation_id}",
        )
        if thread_id is not None:
            enqueue_worker_job(
                connection,
                kind="confirmation_resume",
                payload={
                    "confirmation_id": str(confirmation_id),
                    "thread_id": thread_id,
                    "action": "cancel",
                },
                run_at=now,
                home_id=home_id,
                idempotency_key=f"confirmation-resume:{confirmation_id}:cancel",
            )
        return None
    return (
        confirmation_id,
        status,
        tuple(cast(UUID, value) for value in cast(list[object], approver_values)),
        elicitation_id,
    )


def pending_change_result(
    confirmation_id: UUID,
    elicitation_id: str,
    required_ids: tuple[UUID, ...],
    *,
    caller_only: bool,
    channel: str,
    app_origin: str,
) -> object:
    """Render either the caller URL elicitation or the other-approver notice."""
    if caller_only and channel == "app":
        return confirmation_url_result(
            confirmation_id,
            elicitation_id=elicitation_id,
            app_origin=app_origin,
        )
    return {
        "status": "WAITING_ON",
        "confirmation_id": str(confirmation_id),
        "required_approver_ids": [str(member_id) for member_id in required_ids],
    }


def error_result(error: SureSightError) -> ToolResult:
    """Convert a domain rejection to the MCP error result contract."""
    return ToolResult(content=f"{error.code}: {error}", is_error=True)


def verified_thread_id(claims: SessionClaims) -> str | None:
    """Read the signed host thread claim, never transport state or tool arguments."""
    thread_id = claims.thread_id
    if thread_id is None or not thread_id or len(thread_id) >= 255:
        return None
    return thread_id
