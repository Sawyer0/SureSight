"""Health and checkpoint application entrypoint for the LangGraph host."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from services.agent.resume import register_resume_route
from services.agent.settings import Settings
from services.agent.status import register_status_routes


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the agent process health application."""
    configured = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        async with AsyncPostgresSaver.from_conn_string(
            configured.database_url_direct
        ) as migration_saver:
            await migration_saver.setup()
        async with AsyncPostgresSaver.from_conn_string(configured.database_url) as runtime_saver:
            app.state.checkpointer = runtime_saver
            yield

    app = FastAPI(title="SureSight Agent", lifespan=lifespan)
    register_status_routes(app, configured)
    register_resume_route(app, configured)
    return app


app = create_app()
