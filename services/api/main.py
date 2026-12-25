"""FastAPI application entrypoint for SureSight ingress."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from services.api.live_camera_expiry import run_live_camera_expiry_loop
from services.api.login_challenges import AccountDeletionEmailSender, EmailCodeSender
from services.api.metrics import ApiMetrics
from services.api.routes.waitlist import WaitlistEmailSender, register_waitlist_routes
from services.api.settings import Settings
from services.api.status import register_status_routes
from services.api.waitlist_security import WaitlistCorsMiddleware

from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.http.error_boundaries import register_fastapi_error_boundaries
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import configure_service_telemetry


def create_app(
    settings: Settings | None = None,
    ring_settings: RingSettings | None = None,
    provider_settings: DeliveryProviderSettings | None = None,
    email_sender: EmailCodeSender | None = None,
    account_deletion_email_sender: AccountDeletionEmailSender | None = None,
    waitlist_email_sender: WaitlistEmailSender | None = None,
) -> FastAPI:
    """Create the ingress application and validate its required settings."""
    configured = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        async with AsyncExitStack() as clients:
            ring_http_client: httpx.AsyncClient | None = None
            await _configure_agent_http_client(app, configured, clients)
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
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Accept",
                "Authorization",
                "Content-Type",
                "X-SureSight-Live-View-Ticket",
            ],
        )
    from services.api.routes.account import register_account_routes
    from services.api.routes.auth import register_auth_routes
    from services.api.routes.camera_dashboard import register_camera_dashboard_routes
    from services.api.routes.home_status import register_home_status_route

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
    configured_account_deletion_email_sender = account_deletion_email_sender
    if configured_account_deletion_email_sender is None and isinstance(
        configured_email_sender, ResendEmailProvider
    ):
        configured_account_deletion_email_sender = configured_email_sender
    configured_waitlist_email_sender = _resolve_waitlist_email_sender(
        waitlist_email_sender, configured_email_sender, ResendEmailProvider
    )
    register_auth_routes(app, configured, configured_email_sender)
    app.add_middleware(WaitlistCorsMiddleware, waitlist_origin=configured.waitlist_origin)
    register_waitlist_routes(app, configured, configured_waitlist_email_sender)
    from services.api.confirmations import register_confirmation_routes
    from services.api.routes.chat import register_chat_routes

    register_chat_routes(app, configured)
    register_confirmation_routes(app, configured)
    register_account_routes(
        app, configured, ring_settings, email_sender=configured_account_deletion_email_sender
    )
    register_camera_dashboard_routes(app, configured, ring_settings)
    register_home_status_route(app, configured)
    register_status_routes(app, configured)
    from services.api.routes.alexa import register_alexa_routes
    from services.api.routes.alexa_smart_home import register_alexa_smart_home_routes
    from services.api.routes.camera_consent import register_camera_consent_routes
    from services.api.routes.change_review_settings import register_change_review_settings_routes
    from services.api.routes.condition_alert_settings import (
        register_condition_alert_settings_routes,
    )
    from services.api.routes.dashboard_activity import register_dashboard_activity_routes
    from services.api.routes.email_webhooks import register_email_webhook_routes
    from services.api.routes.package_watch_settings import register_package_waiting_clear_route
    from services.api.routes.push_subscriptions import register_push_subscription_routes
    from services.api.routes.virtual_sensor_consent import (
        register_virtual_sensor_consent_routes,
    )

    register_email_webhook_routes(app, configured)
    register_push_subscription_routes(app, configured)
    register_package_waiting_clear_route(app, configured)
    register_camera_consent_routes(app, configured)
    register_condition_alert_settings_routes(app, configured)
    register_change_review_settings_routes(app, configured)
    register_dashboard_activity_routes(app, configured)
    register_virtual_sensor_consent_routes(app, configured)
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
        from services.api.routes.live_camera import (
            register_live_camera_start_route,
            register_live_camera_stop_route,
        )
        from services.api.routes.ring_oauth import register_ring_oauth_routes
        from services.api.routes.ring_webhooks import register_ring_webhook_routes

        register_live_camera_start_route(app, configured, ring_settings)
        register_live_camera_stop_route(app, configured, ring_settings)
        register_ring_oauth_routes(app, configured, ring_settings)
        register_ring_webhook_routes(app, configured, ring_settings)
    configure_service_telemetry(
        app,
        "api",
        configured.otlp_endpoint,
        configured.otlp_headers.get_secret_value() if configured.otlp_headers is not None else None,
        configured.log_level,
    )
    return app


async def _configure_agent_http_client(
    app: FastAPI, settings: Settings, clients: AsyncExitStack
) -> None:
    """Open the private agent stream client when the agent endpoint is configured."""
    if settings.agent_internal_url is None or settings.agent_internal_token is None:
        return
    app.state.agent_http_client = await clients.enter_async_context(
        httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=None),
            follow_redirects=False,
        )
    )


def _resolve_waitlist_email_sender(
    explicit_sender: WaitlistEmailSender | None,
    email_sender: EmailCodeSender | None,
    resend_type: type[WaitlistEmailSender],
) -> WaitlistEmailSender | None:
    """Reuse ResendEmailProvider for waitlist confirmations when no explicit sender is passed."""
    if explicit_sender is not None:
        return explicit_sender
    if isinstance(email_sender, resend_type):
        return email_sender
    return None
