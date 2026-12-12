"""FastMCP middleware enforcing signed header identity and fresh membership checks."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import Tool, ToolResult
from psycopg_pool import ConnectionPool
from services.mcp.database import ToolDatabasePools
from services.mcp.tool_catalog import list_profile_tools

from mcp.types import CallToolRequestParams, ListToolsRequest
from suresight_core.authz.membership import verify_membership
from suresight_core.authz.session_tokens import (
    SessionClaims,
    SessionIdentityError,
    SessionTokenError,
    verify_session_token,
)
from suresight_core.authz.thread_registry import register_verified_session_thread

_IDENTITY_ARGUMENTS = frozenset(
    {
        "user_id",
        "member_id",
        "role",
        "is_person_at_home",
        "can_look_in",
        "channel",
        "thread_id",
    }
)


def verify_authorization_header(
    authorization: str,
    signing_key: bytes,
    issuer: str,
    audience: str,
) -> SessionClaims:
    """Parse and verify one Bearer header without exposing its token value."""
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme.lower() != "bearer" or not token:
        raise SessionTokenError("A bearer session token is required")
    return verify_session_token(
        token,
        signing_key,
        issuer=issuer,
        audience=audience,
    )


class SessionAuthMiddleware(Middleware):
    """Verify bearer tokens and current membership at each tools/list and call entry."""

    def __init__(
        self,
        signing_key: bytes,
        issuer: str,
        audience: str,
        database_pools: ToolDatabasePools,
    ) -> None:
        """Create middleware with dedicated read-only database credentials."""
        self._signing_key = signing_key
        self._issuer = issuer
        self._audience = audience
        self._database_pools = database_pools

    async def on_list_tools(
        self,
        context: MiddlewareContext[ListToolsRequest],
        call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        """Require an authenticated current member before listing available tools."""
        claims = self._authenticate_header()
        await asyncio.to_thread(self._verify_current_membership, claims)
        return list_profile_tools(
            claims.role, claims.can_look_in, claims.is_person_at_home
        )

    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        """Authenticate before dispatch and reject any caller-supplied identity fields."""
        try:
            claims = self._authenticate_header()
            arguments = context.message.arguments
            if arguments is not None and _IDENTITY_ARGUMENTS.intersection(arguments):
                raise SessionIdentityError("Tool arguments cannot supply caller identity or role")
            await asyncio.to_thread(self._verify_current_membership, claims)
            await asyncio.to_thread(self._register_session_thread, claims)
            if context.fastmcp_context is not None:
                # Keep identity in the same request-local scope as the database pools.
                await context.fastmcp_context.set_state(
                    "suresight_session_claims", claims, serializable=False
                )
                await context.fastmcp_context.set_state(
                    "suresight_database_pool",
                    self._database_pools.for_tool(context.message.name),
                    serializable=False,
                )
                await context.fastmcp_context.set_state(
                    "suresight_database_pools",
                    self._database_pools,
                    serializable=False,
                )
        except (SessionIdentityError, SessionTokenError):
            # FastMCP 4 propagates arbitrary exceptions as JSON-RPC errors. Keep
            # authorization denials in the MCP tool result channel for clients.
            return ToolResult(content="Tool authorization failed", is_error=True)
        return await call_next(context)

    def database_pool_for(self, tool_name: str) -> ConnectionPool:
        """Resolve a tool pool for handlers that receive this middleware instance."""
        return self._database_pools.for_tool(tool_name)

    def _authenticate_header(self) -> SessionClaims:
        """Read and verify the bearer token without exposing its contents."""
        authorization = get_http_request().headers.get("authorization", "")
        return verify_authorization_header(
            authorization,
            self._signing_key,
            self._issuer,
            self._audience,
        )

    def _verify_current_membership(self, claims: SessionClaims) -> None:
        """Requery authoritative member and home state through the read-only role."""
        if claims.role != "system_agent":
            with self._database_pools.readonly.connection() as connection:
                verify_membership(connection, claims)

    def _register_session_thread(self, claims: SessionClaims) -> None:
        """Persist home-scoped thread ownership before dispatching a verified tool call."""
        with (
            self._database_pools.readwrite.connection() as connection,
            connection.transaction(),
        ):
            register_verified_session_thread(connection, claims)
