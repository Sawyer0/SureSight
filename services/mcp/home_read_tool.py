"""Read role-filtered home summaries through the MCP read-only database role."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import cast
from uuid import UUID

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from services.mcp.home_read_pagination import decode_cursor, next_cursor, parse_since
from services.mcp.home_read_views import available_home_names, render_view, view_rows
from services.mcp.tool_schema import home_views_for_role

from suresight_core.authz.session_tokens import SessionClaims


def create_home_read_tool() -> Callable[..., object]:
    """Create the registered read tool; identity is always obtained from context."""

    async def home_read(
        home_id: str,
        view: str,
        context: Context,
        since: str | None = None,
        limit: int = 10,
        cursor: str | None = None,
        detail: str = "brief",
    ) -> object:
        claims_value = await context.get_state("suresight_session_claims")
        pool_value = await context.get_state("suresight_database_pool")
        if not isinstance(claims_value, SessionClaims) or not isinstance(
            pool_value, ConnectionPool
        ):
            return ToolResult(
                content="VIEW_NOT_ALLOWED: verified session is unavailable", is_error=True
            )
        claims = claims_value
        pool = cast(ConnectionPool[Connection[dict[str, object]]], pool_value)
        if view not in home_views_for_role(claims.role, claims.is_person_at_home):
            return ToolResult(
                content=f"VIEW_NOT_ALLOWED: {claims.role} cannot read {view}", is_error=True
            )
        try:
            requested_home = UUID(home_id)
            parsed_since = parse_since(since)
        except ValueError:
            return ToolResult(
                content="HOME_REQUIRED: use a home available in this session", is_error=True
            )
        if requested_home != claims.home_id:
            names = await asyncio.to_thread(available_home_names, pool, claims)
            names_text = ", ".join(names) if names else "none"
            return ToolResult(
                content=f"HOME_REQUIRED: available homes: {names_text}", is_error=True
            )
        if not 1 <= limit <= 25 or detail not in {"brief", "full"}:
            return ToolResult(
                content="VALIDATION: limit must be 1–25 and detail must be brief or full",
                is_error=True,
            )
        try:
            decode_cursor(cursor, view)
        except ValueError as error:
            return ToolResult(content=f"VALIDATION: {error}", is_error=True)
        return await asyncio.to_thread(
            read_home, pool, claims, requested_home, view, parsed_since, limit, cursor, detail
        )

    return home_read


def read_home(
    pool: ConnectionPool[Connection[dict[str, object]]],
    claims: SessionClaims,
    home_id: UUID,
    view: str,
    since: datetime | None,
    limit: int,
    cursor: str | None,
    detail: str,
) -> ToolResult:
    """Execute one read view without permitting arbitrary home selection."""
    with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor_handle:
        cursor_handle.execute(
            "SELECT name, timezone, zip_code, media_photos_enabled, media_clips_enabled, "
            "look_in_paused, away_until, checkin_time_local, checkin_wait_minutes, "
            "checkins_enabled, nightly_sweep_enabled, storm_check_enabled "
            "FROM app.homes WHERE id = %s",
            (home_id,),
        )
        home = cursor_handle.fetchone()
        if home is None:
            return ToolResult(
                content="HOME_REQUIRED: no home is available in this session", is_error=True
            )
        rows = view_rows(cursor_handle, home_id, view, since, limit, cursor)
        name = str(home["name"])
    has_more = len(rows) > limit
    visible_rows = rows[:limit]
    next_page_cursor = next_cursor(view, visible_rows[-1]) if has_more and visible_rows else None
    return ToolResult(content=render_view(name, view, home, visible_rows, detail, next_page_cursor))
