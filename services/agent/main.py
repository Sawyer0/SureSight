"""Health and checkpoint application entrypoint for the LangGraph host."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from services.agent.chat import register_chat_route
from services.agent.checkpointer import TracedAsyncPostgresSaver
from services.agent.metrics import AgentMetrics
from services.agent.resume import register_resume_route
from services.agent.settings import Settings
from services.agent.status import register_status_routes

from suresight_core.http.error_boundaries import register_fastapi_error_boundaries
from suresight_core.telemetry import configure_service_telemetry


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the agent process health application."""
    configured = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        async with AsyncConnectionPool[AsyncConnection[DictRow]](
            conninfo=configured.database_url_direct,
            min_size=1,
            max_size=1,
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            open=False,
        ) as migration_pool:
            await migration_pool.wait()
            await TracedAsyncPostgresSaver(migration_pool).setup()

        async with AsyncConnectionPool[AsyncConnection[DictRow]](
            conninfo=configured.database_url,
            min_size=1,
            max_size=10,
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            open=False,
        ) as runtime_pool:
            await runtime_pool.wait()
            app.state.checkpointer = TracedAsyncPostgresSaver(runtime_pool)
            app.state.checkpoint_pool = runtime_pool
            app.state.agent_metrics = AgentMetrics()
            yield

    app = FastAPI(title="SureSight Agent", lifespan=lifespan)
    configure_service_telemetry(
        app,
        "agent",
        configured.otlp_endpoint,
        configured.otlp_headers.get_secret_value() if configured.otlp_headers is not None else None,
        configured.log_level,
    )
    register_fastapi_error_boundaries(app)
    register_status_routes(app, configured)
    register_resume_route(app, configured)
    register_chat_route(app, configured)
    app.state.agent_metrics = AgentMetrics()
    return app
