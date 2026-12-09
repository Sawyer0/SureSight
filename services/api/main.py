"""FastAPI application entrypoint for SureSight ingress."""

from fastapi import FastAPI
from services.api.confirmations import ConfirmationResumeClient, register_confirmation_routes
from services.api.settings import Settings
from services.api.status import register_status_routes

from suresight_core.ring.settings import RingSettings


def create_app(
    settings: Settings | None = None,
    resume_client: ConfirmationResumeClient | None = None,
    ring_settings: RingSettings | None = None,
) -> FastAPI:
    """Create the ingress application and validate its required settings."""
    configured = settings or Settings.load()
    app = FastAPI(title="SureSight API")
    register_status_routes(app, configured)
    register_confirmation_routes(app, configured, resume_client)
    if ring_settings is not None:
        from services.api.routes.ring_oauth import register_ring_oauth_routes
        from services.api.routes.ring_webhooks import register_ring_webhook_routes

        register_ring_oauth_routes(app, configured, ring_settings)
        register_ring_webhook_routes(app, configured, ring_settings)
    return app
