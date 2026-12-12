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
    active_person_at_home_ids,
    create_confirmation,
    error_result,
    find_pending_confirmation,
    route_existing_confirmation,
)
from services.mcp.weather_location_proposal import prepare_weather_location

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.camera_settings_approvers import active_camera_settings_approver_ids
from suresight_core.changes.confirmation_types import ApprovalMode
from suresight_core.changes.contracts import (
    ValidatedChange,
    canonical_batch_hash,
    validate_change_batch,
)
from suresight_core.changes.device_changes import apply_resident_camera_preferences
from suresight_core.changes.target_rows import resolve_device
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.crypto import TokenKeyring


def create_change_tool(
    app_origin: str,
    invitation_keyring: TokenKeyring,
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
            invitation_keyring=invitation_keyring,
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
    invitation_keyring: TokenKeyring,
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
    claimed_home_id, claimed_member_id = home_scope

    try:
        validated = validate_change_batch(
            claims.role, changes, is_person_at_home=claims.is_person_at_home
        )
    except SureSightError as error:
        return error_result(error)
    except (TypeError, ValueError) as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)

    kinds = {change.kind for change in validated}
    if claims.channel not in {"app", "sms"}:
        return ToolResult(content="NOT_ALLOWED: this session cannot propose changes", is_error=True)

    now = datetime.now(UTC)
    database_pool = cast(ConnectionPool[Connection[tuple[object, ...]]], pool_value)
    prepared = await asyncio.to_thread(
        prepare_weather_location,
        database_pool,
        changes,
    )
    if isinstance(prepared, ToolResult):
        return prepared
    changes = prepared
    try:
        validated = validate_change_batch(
            claims.role, changes, is_person_at_home=claims.is_person_at_home
        )
    except SureSightError as error:
        return error_result(error)
    except (TypeError, ValueError) as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)
    digest = canonical_batch_hash(validated)
    return await asyncio.to_thread(
        _persist_change,
        database_pool,
        claims,
        claimed_home_id,
        claimed_member_id,
        changes,
        validated,
        kinds,
        digest,
        now,
        app_origin,
        invitation_keyring,
        app_env,
        staging_override,
    )


def _persist_change(
    database_pool: ConnectionPool[Connection[tuple[object, ...]]],
    claims: SessionClaims,
    home_id: UUID,
    member_id: UUID,
    changes: list[dict[str, object]],
    validated: tuple[ValidatedChange, ...],
    kinds: set[str],
    batch_hash: str,
    now: datetime,
    app_origin: str,
    invitation_keyring: TokenKeyring,
    app_env: str,
    staging_override: bool,
) -> object:
    """Perform the complete lock and persistence flow off the async event loop."""
    with database_pool.connection() as connection:
        with connection.transaction():
            if claims.confirmation_id is not None:
                return _resume_confirmation(
                    connection,
                    claims,
                    claims.confirmation_id,
                    changes,
                    batch_hash,
                    now,
                    invitation_keyring,
                    app_env,
                    staging_override,
                )
            prior = find_pending_confirmation(connection, claims, batch_hash, now)
            if prior is not None:
                return route_existing_confirmation(claims, prior, app_origin)

        approver_selection = _select_change_approvers(
            connection, claims, home_id, member_id, kinds, validated, now
        )
        if isinstance(approver_selection, ToolResult):
            return approver_selection
        required_ids, approval_mode = approver_selection

        return create_confirmation(
            connection,
            claims,
            validated,
            required_ids,
            approval_mode,
            now,
            app_origin,
        )


def _select_change_approvers(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    home_id: UUID,
    member_id: UUID,
    kinds: set[str],
    validated: tuple[ValidatedChange, ...],
    now: datetime,
) -> tuple[tuple[UUID, ...], ApprovalMode] | ToolResult:
    independent_access_changes = {
        "invite_person_at_home",
        "invite_member",
        "set_manager",
        "set_person_at_home",
        "set_look_in_access",
        "set_camera_virtual_sensors",
        "set_camera_event_checks",
    }
    if kinds.intersection(independent_access_changes):
        if "set_camera_virtual_sensors" in kinds and claims.is_person_at_home:
            return _apply_direct_resident_camera_preferences(
                connection, claims, home_id, member_id, validated, now
            )
        if claims.role not in {"holder", "manager"}:
            return ToolResult(
                content="FORBIDDEN_ROLE: this change requires holder or manager approval",
                is_error=True,
            )
        approvers = active_camera_settings_approver_ids(connection, home_id, member_id)
        if not approvers:
            return ToolResult(
                content=(
                    "CONFLICT: this change requires another accepted holder or manager to approve"
                ),
                is_error=True,
            )
        return approvers, "multi_party"
    if "set_media_sharing" in kinds:
        residents = active_person_at_home_ids(connection, home_id)
        if len(residents) != 1:
            return ToolResult(
                content="CONFLICT: set_media_sharing requires exactly one active resident approver",
                is_error=True,
            )
        if residents[0] == member_id:
            return ToolResult(
                content="CONFLICT: another accepted person at home must approve media sharing",
                is_error=True,
            )
        return (residents[0],), "multi_party"
    return (member_id,), "caller_only"


def _apply_direct_resident_camera_preferences(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    home_id: UUID,
    member_id: UUID,
    validated: tuple[ValidatedChange, ...],
    now: datetime,
) -> ToolResult:
    if claims.user_id is None:
        return ToolResult(
            content="UNAUTHORIZED: verified resident user identity is unavailable",
            is_error=True,
        )
    params = validated[0].params
    device_reference = params.get("device_id")
    if not isinstance(device_reference, str):
        return ToolResult(content="VALIDATION: camera reference is invalid", is_error=True)
    try:
        with connection.transaction():
            device_id = resolve_device(connection, home_id, device_reference)
            apply_resident_camera_preferences(
                connection,
                home_id=home_id,
                device_id=device_id,
                actor_member_id=member_id,
                actor_user_id=claims.user_id,
                actor_role=claims.role,
                params=params,
                now=now,
            )
    except SureSightError as error:
        return error_result(error)
    return ToolResult(content="Applied resident camera preferences.")


def _resume_confirmation(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    confirmation_id: UUID,
    changes: list[dict[str, object]],
    batch_hash: str,
    now: datetime,
    invitation_keyring: TokenKeyring,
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
            invitation_keyring=invitation_keyring,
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
