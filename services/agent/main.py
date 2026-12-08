"""Health application entrypoint for the LangGraph agent host."""

from fastapi import FastAPI
from services.agent.settings import Settings
from services.agent.status import register_status_routes


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the agent process health application."""
    configured = settings or Settings.load()
    app = FastAPI(title="SureSight Agent")
    register_status_routes(app, configured)
    return app


app = create_app()
