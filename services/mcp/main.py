"""FastAPI health application for the private FastMCP service listener."""

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, cast

import httpx
from fastapi import FastAPI, Request
from fastmcp import FastMCP
from services.mcp.authentication import (
    SessionAuthMiddleware,
    verify_authorization_header,
)
from services.mcp.camera_check_tool import create_camera_check_tool
from services.mcp.camera_tool_runtime import CameraToolRuntime
from services.mcp.change_tool import create_change_tool
from services.mcp.check_in_tool import create_check_in_tool
from services.mcp.database import ToolDatabasePools
from services.mcp.emergency_tool import create_emergency_tool
from services.mcp.error_boundaries import ToolErrorBoundary
from services.mcp.home_read_tool import create_home_read_tool
from services.mcp.media_get_tool import create_media_get_tool
from services.mcp.settings import Settings
from services.mcp.status import register_status_routes
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from suresight_core.authz.session_tokens import SessionTokenError
from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.channels.provider_factory import configured_providers
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.http.error_boundaries import (
    coded_error_response,
    register_fastapi_error_boundaries,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import configure_service_telemetry
from suresight_core.vision.settings import VisionSettings


def create_app(
    settings: Settings | None = None,
    *,
    camera_runtime: CameraToolRuntime | None = None,
    ring_settings: RingSettings | None = None,
    vision_settings: VisionSettings | None = None,
    notification_providers: Mapping[Channel, NotificationProvider] | None = None,
    delivery_metrics: DeliveryMetrics | None = None,
) -> FastAPI:
    """Create the private MCP process health application."""
    configured = settings or Settings.load()
    configured_camera_runtime = camera_runtime
    if configured_camera_runtime is None:
        provider_settings = (
            DeliveryProviderSettings.load()
            if settings is None
            else DeliveryProviderSettings(environment="local")
        )
        configured_camera_runtime = CameraToolRuntime(
            vision_settings=vision_settings
            or (VisionSettings.load() if settings is None else VisionSettings()),
            ring_settings=ring_settings or (RingSettings.load() if settings is None else None),
            app_origin=configured.app_origin,
            app_env=configured.app_env,
            billing_staging_override=configured.billing_staging_override,
            live_view_signing_key=(
                configured.live_view_signing_key.get_secret_value().encode("utf-8")
                if configured.live_view_signing_key is not None
                else None
            ),
            notification_providers=(
                notification_providers
                if notification_providers is not None
                else configured_providers(provider_settings)
            ),
            delivery_metrics=delivery_metrics or DeliveryMetrics(),
        )
    database_pools = ToolDatabasePools(
        readonly_dsn=configured.database_url,
        readwrite_dsn=configured.write_database_url,
    )
    whep_ring_settings = configured_camera_runtime.ring_settings
    whep_proxy = (
        whep_ring_settings.static_egress_proxy_url.get_secret_value()
        if whep_ring_settings is not None and whep_ring_settings.static_egress_proxy_url is not None
        else None
    )
    whep_http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, read=None),
        follow_redirects=False,
        proxy=whep_proxy,
    )
    configured_camera_runtime = replace(
        configured_camera_runtime,
        whep_http_client=whep_http_client,
    )
    session_middleware = SessionAuthMiddleware(
        signing_key=configured.session_signing_key.get_secret_value().encode("utf-8"),
        issuer=configured.token_issuer,
        audience=configured.token_audience,
        database_pools=database_pools,
    )
    mcp_server = FastMCP(
        "SureSight",
        middleware=[ToolErrorBoundary(), session_middleware],
    )
    mcp_server.tool(name="change")(
        create_change_tool(
            configured.app_origin,
            configured.invitation_keyring,
            app_env=configured.app_env,
            staging_override=configured.billing_staging_override,
        )
    )
    mcp_server.tool(name="check_in_act")(create_check_in_tool())
    mcp_server.tool(name="emergency_act")(create_emergency_tool())
    mcp_server.tool(name="home_read")(create_home_read_tool())
    mcp_server.tool(name="camera_check")(create_camera_check_tool(configured_camera_runtime))
    mcp_server.tool(name="media_get")(create_media_get_tool(configured_camera_runtime))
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
            await whep_http_client.aclose()
            database_pools.close()

    app = FastAPI(title="SureSight MCP", lifespan=lifespan)
    register_fastapi_error_boundaries(app)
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
            except SessionTokenError as error:
                return coded_error_response(request, error)
        return await call_next(request)

    configure_service_telemetry(
        app,
        "mcp",
        configured.otlp_endpoint,
        configured.otlp_headers.get_secret_value() if configured.otlp_headers is not None else None,
    )
    app.state.mcp_server = mcp_server
    app.state.database_pools = database_pools
    app.state.camera_tool_runtime = configured_camera_runtime
    app.state.session_middleware = session_middleware
    return app
