"""Register the MCP change proposal tool and persist requests off-loop."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.change_application import apply_approved_change_batch
from services.mcp.change_confirmation_flow import (
    create_confirmation,
    error_result,
    find_pending_confirmation,
    route_existing_confirmation,
)

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmation_types import ApprovalChannel
from suresight_core.changes.confirmations import (
    create_pending_confirmation,
    record_confirmation_response,
)
from suresight_core.changes.contracts import (
    ValidatedChange,
    canonical_batch_hash,
    validate_change_batch,
)
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.worker_jobs import enqueue_worker_job

_DIRECT_APPLY_TYPES = frozenset(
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


def create_change_tool(
    app_origin: str,
    *,
    app_env: str = "production",
    staging_override: bool = False,
):
    """Bind deployment configuration to the registered public tool."""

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
            app_env=app_env,
            staging_override=staging_override,
        )

    return change


async def _propose_change(
    home_id: str,
    changes: list[dict[str, object]],
    context: Context,
    *,
    app_origin: str,
    app_env: str,
    staging_override: bool,
) -> object:
    """Validate, persist, and route a batch through its explicit approval policy."""
    claims_value = await context.get_state("suresight_session_claims")
    pool_value = await context.get_state("suresight_database_pool")
    if not isinstance(claims_value, SessionClaims) or not isinstance(pool_value, ConnectionPool):
        return ToolResult(
            content="UNAUTHORIZED: verified MCP session state is unavailable", is_error=True
        )
    claims = claims_value
    home_scope = _verified_home_scope(claims, _parse_home_id(home_id))
    if home_scope is None:
        return ToolResult(
            content="FORBIDDEN_ROLE: the requested home does not match the verified session",
            is_error=True,
        )
    _, claimed_member_id = home_scope

    try:
        validated = validate_change_batch(
            claims.role, changes, is_person_at_home=claims.is_person_at_home
        )
    except SureSightError as error:
        return error_result(error)
    except (TypeError, ValueError) as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)

    if claims.channel != "app":
        return ToolResult(content="NOT_ALLOWED: this session cannot propose changes", is_error=True)

    now = datetime.now(UTC)
    database_pool = cast(ConnectionPool[Connection[tuple[object, ...]]], pool_value)
    digest = canonical_batch_hash(validated)
    return await asyncio.to_thread(
        _persist_change,
        database_pool,
        claims,
        claimed_member_id,
        changes,
        validated,
        digest,
        now,
        app_origin,
        app_env,
        staging_override,
    )


def _persist_change(
    database_pool: ConnectionPool[Connection[tuple[object, ...]]],
    claims: SessionClaims,
    member_id: UUID,
    changes: list[dict[str, object]],
    validated: tuple[ValidatedChange, ...],
    batch_hash: str,
    now: datetime,
    app_origin: str,
    app_env: str,
    staging_override: bool,
) -> object:
    """Perform the complete lock and persistence flow off the async event loop."""
    with database_pool.connection() as connection:
        with connection.transaction():
            target_error = _validate_holder_owned_targets(
                connection, claims.home_id, validated, member_id
            )
            if target_error is not None:
                return ToolResult(content=f"FORBIDDEN_ROLE: {target_error}", is_error=True)
            if claims.confirmation_id is not None:
                return _resume_confirmation(
                    connection,
                    claims,
                    claims.confirmation_id,
                    changes,
                    batch_hash,
                    now,
                    app_env,
                    staging_override,
                )
            review_required = _change_review_required(connection, claims)
            direct_apply = not review_required and all(
                change.kind in _DIRECT_APPLY_TYPES for change in validated
            )
            prior = find_pending_confirmation(connection, claims, batch_hash, now)
            if prior is not None:
                if direct_apply:
                    return _approve_and_apply(
                        connection,
                        claims,
                        member_id,
                        prior[0],
                        changes,
                        batch_hash,
                        now,
                        app_env,
                        staging_override,
                    )
                return route_existing_confirmation(claims, prior, app_origin)

            if direct_apply:
                return _create_and_apply(
                    connection,
                    claims,
                    member_id,
                    changes,
                    validated,
                    batch_hash,
                    now,
                    app_env,
                    staging_override,
                )

        return create_confirmation(
            connection,
            claims,
            validated,
            (member_id,),
            "caller_only",
            now,
            app_origin,
        )


def _change_review_required(
    connection: Connection[tuple[object, ...]], claims: SessionClaims
) -> bool:
    """Read the review preference from the verified user record, never tool arguments."""
    if claims.user_id is None:
        raise RuntimeError("A verified user ID is required to read change review preference")
    row = connection.execute(
        "SELECT require_change_review FROM app.users WHERE id = %s FOR SHARE", (claims.user_id,)
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid Change Assistant review preference")
    return row[0]


def _create_and_apply(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    member_id: UUID,
    changes: list[dict[str, object]],
    validated: tuple[ValidatedChange, ...],
    batch_hash: str,
    now: datetime,
    app_env: str,
    staging_override: bool,
) -> object:
    """Record the holder's request as approval and apply an eligible batch inline."""
    confirmation, _created = create_pending_confirmation(
        connection,
        claims=claims,
        changes=validated,
        approval_mode="caller_only",
        channel=cast(ApprovalChannel, claims.channel),
        required_approver_ids=(member_id,),
        now=now,
        langgraph_thread_id=claims.thread_id,
    )
    return _approve_and_apply(
        connection,
        claims,
        member_id,
        confirmation.id,
        changes,
        batch_hash,
        now,
        app_env,
        staging_override,
    )


def _approve_and_apply(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    member_id: UUID,
    confirmation_id: UUID,
    changes: list[dict[str, object]],
    batch_hash: str,
    now: datetime,
    app_env: str,
    staging_override: bool,
) -> object:
    try:
        with connection.transaction():
            transition = record_confirmation_response(
                connection,
                confirmation_id=confirmation_id,
                member_id=member_id,
                action="accept",
                now=now,
                enqueue_resume=False,
            )
            if transition.confirmation.status not in {"approved", "applied"}:
                return ToolResult(
                    content="CONFLICT: the direct setting request could not be approved",
                    is_error=True,
                )
            applied = apply_approved_change_batch(
                connection,
                claims,
                confirmation_id,
                changes,
                now,
                app_env=app_env,
                staging_override=staging_override,
            )
            if claims.home_id is None:
                raise RuntimeError("A verified home is required after direct setting application")
            enqueue_worker_job(
                connection,
                kind="change_applied",
                payload={"confirmation_id": str(confirmation_id), "member_id": str(member_id)},
                run_at=now,
                home_id=claims.home_id,
                idempotency_key=f"change-applied:{confirmation_id}",
                request_id=claims.request_id,
            )
    except SureSightError as error:
        return error_result(error)
    return {
        "status": "APPLIED",
        "confirmation_id": str(confirmation_id),
        "change_refs": [item.short_ref for item in applied],
        "batch_hash": batch_hash,
    }


def _validate_holder_owned_targets(
    connection: Connection[tuple[object, ...]],
    home_id: UUID | None,
    changes: tuple[ValidatedChange, ...],
    member_id: UUID,
) -> str | None:
    """Reject caller-only proposals that target another member's preferences."""
    for change in changes:
        if change.kind != "set_alert_preferences":
            continue
        member_ref = change.params.get("member_id")
        if home_id is None or not isinstance(member_ref, str):
            return "Alert preferences require a valid account-holder member reference"
        row = connection.execute(
            """SELECT id FROM app.members
               WHERE home_id = %s AND short_ref = %s AND invite_status = 'accepted'
               FOR SHARE""",
            (home_id, member_ref),
        ).fetchone()
        if row is None or row[0] != member_id:
            return "The account holder can change only their own alert preferences"
    return None


def _resume_confirmation(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    confirmation_id: UUID,
    changes: list[dict[str, object]],
    batch_hash: str,
    now: datetime,
    app_env: str,
    staging_override: bool,
) -> object:
    """Route a signed resume only to its exact persisted confirmation."""
    row = connection.execute(
        """
        SELECT home_id, actor_member_id, langgraph_thread_id, batch_hash, status
        FROM app.pending_confirmations WHERE id = %s FOR UPDATE
        """,
        (confirmation_id,),
    ).fetchone()
    if row is None:
        return ToolResult(content="NOT_FOUND: confirmation was not found", is_error=True)
    home_id, member_id, thread_id, stored_hash, status = row
    if (
        home_id != claims.home_id
        or member_id != claims.member_id
        or thread_id != claims.thread_id
        or stored_hash != batch_hash
    ):
        return ToolResult(
            content="FORBIDDEN_ROLE: resume does not match its confirmation", is_error=True
        )
    if status in {"declined", "expired", "superseded"}:
        return ToolResult(content=f"{str(status).upper()}: confirmation is {status}", is_error=True)
    if status not in {"approved", "applied"}:
        return ToolResult(content="CONFLICT: confirmation has not been approved", is_error=True)
    try:
        applied = apply_approved_change_batch(
            connection,
            claims,
            confirmation_id,
            changes,
            now,
            app_env=app_env,
            staging_override=staging_override,
        )
    except SureSightError as error:
        return error_result(error)
    return {
        "status": "APPLIED",
        "confirmation_id": str(confirmation_id),
        "change_refs": [item.short_ref for item in applied],
    }


def _parse_home_id(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def _verified_home_scope(
    claims: SessionClaims, requested_home_id: UUID | None
) -> tuple[UUID, UUID] | None:
    """Return the authenticated member scope only for its requested home."""
    if claims.home_id is None or claims.member_id is None:
        return None
    if requested_home_id != claims.home_id:
        return None
    return claims.home_id, claims.member_id
