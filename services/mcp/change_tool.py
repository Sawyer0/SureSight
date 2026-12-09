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
from services.mcp.change_confirmation_flow import (
    active_person_at_home_ids,
    create_confirmation,
    error_result,
    find_pending_confirmation,
    route_existing_confirmation,
)

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmation_types import ApprovalMode
from suresight_core.changes.contracts import (
    canonical_batch_hash,
    validate_change_batch,
)
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.crypto import TokenKeyring


def create_change_tool(app_origin: str, invitation_keyring: TokenKeyring):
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
    del invitation_keyring
    claims_value = await context.get_state("suresight_session_claims")
    pool_value = await context.get_state("suresight_database_pool")
    if not isinstance(claims_value, SessionClaims) or not isinstance(pool_value, ConnectionPool):
        return ToolResult(content="Verified MCP session state is unavailable", is_error=True)
    claims = claims_value
    claimed_home_id = claims.home_id
    claimed_member_id = claims.member_id
    if (
        claimed_home_id is None
        or claimed_member_id is None
        or _parse_home_id(home_id) != claimed_home_id
    ):
        return ToolResult(
            content="The requested home does not match the verified session",
            is_error=True,
        )

    try:
        validated = validate_change_batch(claims.role, changes)
    except SureSightError as error:
        return error_result(error)
    except (TypeError, ValueError) as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)

    kinds = {change.kind for change in validated}
    if claims.channel not in {"app", "sms"}:
        return ToolResult(content="NOT_ALLOWED: this session cannot propose changes", is_error=True)

    now = datetime.now(UTC)
    digest = canonical_batch_hash(validated)
    database_pool = cast(ConnectionPool[Connection[tuple[object, ...]]], pool_value)

    def persist_change() -> object:
        with database_pool.connection() as connection:
            with connection.transaction():
                prior = find_pending_confirmation(connection, claims, digest, now)
                if prior is not None:
                    return route_existing_confirmation(claims, prior, app_origin)

            required_ids = (claimed_member_id,)
            approval_mode: ApprovalMode = "caller_only"
            if "set_media_sharing" in kinds:
                person_at_home_ids = active_person_at_home_ids(connection, claimed_home_id)
                if len(person_at_home_ids) != 1:
                    return ToolResult(
                        content=(
                            "CONFLICT: set_media_sharing requires exactly one active "
                            "person_at_home approver"
                        ),
                        is_error=True,
                    )
                required_ids = (claimed_member_id, person_at_home_ids[0])
                approval_mode = "multi_party"

            return create_confirmation(
                connection,
                claims,
                validated,
                required_ids,
                approval_mode,
                now,
                app_origin,
            )

    return await asyncio.to_thread(persist_change)


def _parse_home_id(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None
