"""Private HTTP health listener entrypoint for the worker."""

from fastapi import FastAPI
from services.worker.settings import Settings
from services.worker.status import register_status_routes


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the worker's private health application."""
    configured = settings or Settings.load()
    app = FastAPI(title="SureSight Worker")
    register_status_routes(app, configured)
    return app


app = create_app()
