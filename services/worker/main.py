"""Private HTTP health listener entrypoint for the worker."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from services.worker.confirmation_expiry import Clock, run_confirmation_expiry_loop
from services.worker.settings import Settings
from services.worker.status import register_status_routes


def create_app(settings: Settings | None = None, *, clock: Clock | None = None) -> FastAPI:
    """Create the worker's private health application."""
    configured = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncGenerator[None, None]:
        """Start and stop the durable confirmation-expiry poller."""
        stop = asyncio.Event()
        expiry_task = asyncio.create_task(
            run_confirmation_expiry_loop(configured, clock=clock, stop=stop)
        )
        try:
            yield
        finally:
            stop.set()
            await expiry_task

    app = FastAPI(title="SureSight Worker", lifespan=lifespan)
    register_status_routes(app, configured)
    return app


app = create_app()
