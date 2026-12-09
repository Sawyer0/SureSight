"""Private HTTP health listener entrypoint for the worker."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from services.worker.confirmation_expiry import Clock, run_confirmation_expiry_loop
from services.worker.ring_integration_completions import (
    run_ring_integration_completion_loop,
)
from services.worker.ring_webhook_followups import run_ring_webhook_followup_loop
from services.worker.settings import Settings
from services.worker.status import register_status_routes

from suresight_core.ring.settings import RingSettings


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    ring_settings: RingSettings | None = None,
) -> FastAPI:
    """Create the worker's private health application."""
    configured = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncGenerator[None, None]:
        """Start and stop the durable confirmation-expiry poller."""
        stop = asyncio.Event()
        expiry_task = asyncio.create_task(
            run_confirmation_expiry_loop(configured, clock=clock, stop=stop)
        )
        ring_task = (
            asyncio.create_task(
                run_ring_webhook_followup_loop(configured, ring_settings, stop=stop)
            )
            if ring_settings is not None
            else None
        )
        ring_completion_task = (
            asyncio.create_task(
                run_ring_integration_completion_loop(configured, ring_settings, stop=stop)
            )
            if ring_settings is not None
            else None
        )
        try:
            yield
        finally:
            stop.set()
            await expiry_task
            if ring_task is not None:
                await ring_task
            if ring_completion_task is not None:
                await ring_completion_task

    app = FastAPI(title="SureSight Worker", lifespan=lifespan)
    register_status_routes(app, configured)
    return app
