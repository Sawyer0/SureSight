"""FastAPI health application for the private FastMCP service listener."""

from fastapi import FastAPI
from services.mcp.settings import Settings
from services.mcp.status import register_status_routes


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the private MCP process health application."""
    configured = settings or Settings.load()
    app = FastAPI(title="SureSight MCP")
    register_status_routes(app, configured)
    return app


app = create_app()
