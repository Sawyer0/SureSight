"""FastAPI application entrypoint for SureSight ingress."""

from fastapi import FastAPI
from services.api.confirmations import ConfirmationResumeClient, register_confirmation_routes
from services.api.settings import Settings
from services.api.status import register_status_routes


def create_app(
    settings: Settings | None = None,
    resume_client: ConfirmationResumeClient | None = None,
) -> FastAPI:
    """Create the ingress application and validate its required settings."""
    configured = settings or Settings.load()
    app = FastAPI(title="SureSight API")
    register_status_routes(app, configured)
    register_confirmation_routes(app, configured, resume_client)
    return app


app = create_app()
