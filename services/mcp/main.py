"""FastAPI health application for the private FastMCP service listener."""

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

from fastapi import FastAPI, Request
from fastmcp import FastMCP
from services.mcp.authentication import (
    SessionAuthMiddleware,
    verify_authorization_header,
)
from services.mcp.change_tool import create_change_tool
from services.mcp.check_in_tool import create_check_in_tool
from services.mcp.database import ToolDatabasePools
from services.mcp.emergency_tool import create_emergency_tool
from services.mcp.settings import Settings
from services.mcp.status import register_status_routes
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from suresight_core.authz.session_tokens import SessionTokenError


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the private MCP process health application."""
    configured = settings or Settings.load()
    database_pools = ToolDatabasePools(
        readonly_dsn=configured.database_url,
        readwrite_dsn=configured.write_database_url,
    )
    session_middleware = SessionAuthMiddleware(
        signing_key=configured.session_signing_key.get_secret_value().encode("utf-8"),
        issuer=configured.token_issuer,
        audience=configured.token_audience,
        database_pools=database_pools,
    )
    mcp_server = FastMCP(
        "SureSight",
        middleware=[session_middleware],
    )
    mcp_server.tool(name="change")(
        create_change_tool(configured.app_origin, configured.invitation_keyring)
    )
    mcp_server.tool(name="check_in_act")(create_check_in_tool())
    mcp_server.tool(name="emergency_act")(create_emergency_tool())
    mcp_http_app = mcp_server.http_app(
        path="/",
        transport="streamable-http",
        json_response=True,
    )

    @asynccontextmanager
    async def lifespan(
        application: FastAPI,
    ) -> AsyncGenerator[Mapping[str, Any], None]:
        """Run FastMCP's lifespan and close the application role pools."""
        try:
            async with mcp_http_app.lifespan(application) as state:
                yield cast(Mapping[str, Any], state)
        finally:
            database_pools.close()

    app = FastAPI(title="SureSight MCP", lifespan=lifespan)
    register_status_routes(app, configured)
    app.mount("/mcp", mcp_http_app)

    @app.middleware("http")
    async def authenticate_mcp_requests(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        """Require a signed header on every MCP HTTP request, including initialize."""
        if request.url.path == "/mcp" or request.url.path.startswith("/mcp/"):
            try:
                verify_authorization_header(
                    request.headers.get("authorization", ""),
                    configured.session_signing_key.get_secret_value().encode("utf-8"),
                    configured.token_issuer,
                    configured.token_audience,
                )
            except SessionTokenError:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "A valid MCP session token is required"},
                )
        return await call_next(request)

    app.state.mcp_server = mcp_server
    app.state.database_pools = database_pools
    app.state.session_middleware = session_middleware
    return app
