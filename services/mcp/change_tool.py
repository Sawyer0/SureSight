"""Registered MCP change proposal execution and approval routing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.elicitation import confirmation_url_result

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmations import (
    ApprovalChannel,
    ApprovalMode,
    create_pending_confirmation,
)
from suresight_core.changes.contracts import (
    ValidatedChange,
    canonical_batch_hash,
    validate_change_batch,
)
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring


def create_change_tool(app_origin: str, invitation_keyring: TokenKeyring):
    """Bind required deployment configuration to the registered public tool."""

    async def change(
        home_id: str,
        changes: list[dict[str, object]],
        context: Context,
    ) -> object:
        return await _propose_change(
            home_id,
            changes,
            context,
            app_origin=app_origin,
            invitation_keyring=invitation_keyring,
        )

    return change


async def _propose_change(
    home_id: str,
    changes: list[dict[str, object]],
    context: Context,
    *,
    app_origin: str,
    invitation_keyring: TokenKeyring,
) -> object:
    """Validate, persist, and route a batch through its explicit approval policy."""
    claims_value = await context.get_state("suresight_session_claims")
    pool_value = await context.get_state("suresight_database_pool")
    if not isinstance(claims_value, SessionClaims) or not isinstance(pool_value, ConnectionPool):
        return ToolResult(content="Verified MCP session state is unavailable", is_error=True)
    claims = claims_value
    if (
        claims.home_id is None
        or claims.member_id is None
        or _parse_home_id(home_id) != claims.home_id
    ):
        return ToolResult(
            content="The requested home does not match the verified session",
            is_error=True,
        )

    try:
        validated = validate_change_batch(claims.role, changes)
    except SureSightError as error:
        return _error_result(error)
    except (TypeError, ValueError) as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)

    kinds = {change.kind for change in validated}
    if claims.channel not in {"app", "sms"}:
        return ToolResult(content="NOT_ALLOWED: this session cannot propose changes", is_error=True)

    now = datetime.now(UTC)
    digest = canonical_batch_hash(validated)
    database_pool = cast(ConnectionPool[Connection[tuple[object, ...]]], pool_value)
    with database_pool.connection() as connection:
        with connection.transaction():
            prior = _find_confirmation(connection, claims, digest, now)
            if prior is not None:
                return _route_existing_confirmation(
                    claims,
                    prior,
                    app_origin,
                )

        required_ids = (claims.member_id,)
        approval_mode: ApprovalMode = "caller_only"
        if "set_media_sharing" in kinds:
            person_at_home_ids = active_person_at_home_ids(connection, claims.home_id)
            if len(person_at_home_ids) != 1:
                return ToolResult(
                    content=(
                        "CONFLICT: set_media_sharing requires exactly one active "
                        "person_at_home approver"
                    ),
                    is_error=True,
                )
            required_ids = (claims.member_id, person_at_home_ids[0])
            approval_mode = "multi_party"

        return _create_confirmation(
            connection,
            claims,
            validated,
            required_ids,
            approval_mode,
            now,
            app_origin,
        )


def _create_confirmation(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    validated: tuple[ValidatedChange, ...],
    required_ids: tuple[UUID, ...],
    approval_mode: ApprovalMode,
    now: datetime,
    app_origin: str,
) -> object:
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
        return _error_result(error)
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


def _route_existing_confirmation(
    claims: SessionClaims,
    prior: tuple[UUID, str, tuple[UUID, ...], str],
    app_origin: str,
) -> object:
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


def _find_confirmation(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    batch_hash: str,
    now: datetime,
) -> tuple[UUID, str, tuple[UUID, ...], str] | None:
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
    confirmation_id, status, approver_values = row
    if not isinstance(confirmation_id, UUID) or not isinstance(status, str):
        raise RuntimeError("Postgres returned an invalid confirmation record")
    if not isinstance(approver_values, list) or not all(
        isinstance(value, UUID) for value in cast(list[object], approver_values)
    ):
        raise RuntimeError("Postgres returned invalid required approver identifiers")
    elicitation_id, expires_at, home_id, member_id, thread_id = row[3:]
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


def _parse_home_id(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def _error_result(error: SureSightError) -> ToolResult:
    return ToolResult(content=f"{error.code}: {error}", is_error=True)


def verified_thread_id(claims: SessionClaims) -> str | None:
    """Read the signed host thread claim, never transport state or tool arguments."""
    thread_id = claims.thread_id
    if thread_id is None or not thread_id or len(thread_id) >= 255:
        return None
    return thread_id
