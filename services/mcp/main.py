"""FastAPI health application for the private FastMCP service listener."""

from fastapi import FastAPI, Request
from fastmcp import FastMCP
from services.mcp.authentication import (
    SessionAuthMiddleware,
    verify_authorization_header,
)
from services.mcp.settings import Settings
from services.mcp.status import register_status_routes
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

from suresight_core.authz.session_tokens import SessionTokenError


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the private MCP process health application."""
    configured = settings or Settings.load()
    mcp_server = FastMCP(
        "SureSight",
        middleware=[
            SessionAuthMiddleware(
                database_url=configured.database_url,
                signing_key=configured.session_signing_key.get_secret_value().encode("utf-8"),
                issuer=configured.token_issuer,
                audience=configured.token_audience,
            )
        ],
    )
    mcp_http_app = mcp_server.http_app(
        path="/",
        transport="streamable-http",
        json_response=True,
    )
    app = FastAPI(title="SureSight MCP", lifespan=mcp_http_app.lifespan)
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
    return app
