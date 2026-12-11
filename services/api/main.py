"""FastAPI application entrypoint for SureSight ingress."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from services.api.confirmations import ConfirmationResumeClient, register_confirmation_routes
from services.api.live_camera_expiry import run_live_camera_expiry_loop
from services.api.login_challenges import EmailCodeSender
from services.api.metrics import ApiMetrics
from services.api.settings import Settings
from services.api.status import register_status_routes

from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.provider_factory import (
    configured_providers as build_delivery_providers,
)
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.http.error_boundaries import register_fastapi_error_boundaries
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import configure_service_telemetry


def create_app(
    settings: Settings | None = None,
    resume_client: ConfirmationResumeClient | None = None,
    ring_settings: RingSettings | None = None,
    provider_settings: DeliveryProviderSettings | None = None,
    email_sender: EmailCodeSender | None = None,
) -> FastAPI:
    """Create the ingress application and validate its required settings."""
    configured = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        async with AsyncExitStack() as clients:
            agent_client = await clients.enter_async_context(
                httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None), follow_redirects=False)
            )
            app.state.agent_http_client = agent_client
            ring_http_client: httpx.AsyncClient | None = None
            if ring_settings is not None:
                ring_proxy = (
                    ring_settings.static_egress_proxy_url.get_secret_value()
                    if ring_settings.static_egress_proxy_url is not None
                    else None
                )
                ring_http_client = await clients.enter_async_context(
                    httpx.AsyncClient(
                        timeout=httpx.Timeout(30.0, read=None),
                        follow_redirects=False,
                        proxy=ring_proxy,
                    )
                )
                app.state.ring_http_client = ring_http_client
            stop = asyncio.Event()
            expiry_task = (
                asyncio.create_task(
                    run_live_camera_expiry_loop(configured, ring_settings, ring_http_client, stop)
                )
                if ring_settings is not None and ring_http_client is not None
                else None
            )
            try:
                yield
            finally:
                stop.set()
                if expiry_task is not None:
                    await expiry_task

    app = FastAPI(title="SureSight API", lifespan=lifespan)
    register_fastapi_error_boundaries(app)
    app.state.api_metrics = ApiMetrics()
    if configured.app_origin is not None:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[configured.app_origin],
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=[
                "Accept",
                "Authorization",
                "Content-Type",
                "X-SureSight-Live-View-Ticket",
            ],
        )
    from services.api.routes.account import register_account_routes
    from services.api.routes.auth import register_auth_routes
    from services.api.routes.chat import register_chat_routes
    from services.api.routes.checkins import register_checkin_routes
    from services.api.routes.sms import register_sms_routes

    from suresight_core.channels.aws_sms_provider import AwsSmsProvider
    from suresight_core.channels.resend_provider import ResendEmailProvider

    configured_providers = provider_settings
    if configured_providers is None:
        configured_providers = (
            DeliveryProviderSettings.load()
            if settings is None
            else DeliveryProviderSettings(environment="local")
        )
    configured_email_sender = email_sender
    if configured_email_sender is None and configured_providers.email_provider == "resend":
        configured_email_sender = ResendEmailProvider(configured_providers)
    sms_sender = AwsSmsProvider(configured_providers) if configured_providers.text_enabled else None
    register_auth_routes(app, configured, configured_email_sender, sms_sender)
    register_account_routes(app, configured, ring_settings)
    register_checkin_routes(app, configured)
    register_chat_routes(app, configured)
    register_sms_routes(app, configured, resume_client, sms_sender)
    register_status_routes(app, configured)
    register_confirmation_routes(app, configured, resume_client)
    from services.api.routes.alexa import register_alexa_routes
    from services.api.routes.alexa_smart_home import register_alexa_smart_home_routes
    from services.api.routes.email_webhooks import register_email_webhook_routes
    from services.api.routes.package_watch_settings import (
        register_package_camera_settings_routes,
    )
    from services.api.routes.push_subscriptions import register_push_subscription_routes

    register_email_webhook_routes(app, configured)
    register_push_subscription_routes(app, configured)
    register_package_camera_settings_routes(app, configured)
    register_alexa_routes(app, configured)
    if (
        configured.alexa_smart_home_bridge_secret is not None
        and configured.alexa_lwa_client_id is not None
        and configured.alexa_lwa_client_secret is not None
        and configured.alexa_event_gateway_url is not None
        and configured.alexa_token_keys
        and configured.alexa_smart_home_skill_id is not None
    ):
        register_alexa_smart_home_routes(app, configured)
    if ring_settings is not None:
        package_preview_metrics = DeliveryMetrics()
        package_preview_providers = build_delivery_providers(configured_providers)
        from services.api.routes.live_camera import (
            register_live_camera_start_route,
            register_live_camera_stop_route,
        )
        from services.api.routes.package_watch_preview import (
            register_package_watch_preview_route,
        )
        from services.api.routes.ring_oauth import register_ring_oauth_routes
        from services.api.routes.ring_webhooks import register_ring_webhook_routes

        register_live_camera_start_route(app, configured, ring_settings)
        register_live_camera_stop_route(app, configured, ring_settings)
        register_package_watch_preview_route(
            app,
            configured,
            package_preview_providers,
            package_preview_metrics,
        )
        register_ring_oauth_routes(app, configured, ring_settings)
        register_ring_webhook_routes(app, configured, ring_settings)
    configure_service_telemetry(
        app,
        "api",
        configured.otlp_endpoint,
        configured.otlp_headers.get_secret_value() if configured.otlp_headers is not None else None,
    )
    return app
