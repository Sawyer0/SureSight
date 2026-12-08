"""FastAPI application entrypoint for SureSight ingress."""

from fastapi import FastAPI
from services.api.settings import Settings
from services.api.status import register_status_routes


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the ingress application and validate its required settings."""
    configured = settings or Settings.load()
    app = FastAPI(title="SureSight API")
    register_status_routes(app, configured)
    return app


app = create_app()
