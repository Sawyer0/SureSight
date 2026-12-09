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
from services.worker.runner import WorkerMetrics, run_job_loop, run_reconciler_loop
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
        """Start and stop the worker's durable queue and scheduled sweep loops."""
        stop = asyncio.Event()
        metrics = _application.state.worker_metrics
        expiry_task = asyncio.create_task(
            run_confirmation_expiry_loop(configured, clock=clock, stop=stop)
        )
        job_task = asyncio.create_task(
            run_job_loop(configured, clock=clock, stop=stop, metrics=metrics)
        )
        reconciler_task = asyncio.create_task(
            run_reconciler_loop(configured, clock=clock, stop=stop, metrics=metrics)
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
            await asyncio.gather(expiry_task, job_task, reconciler_task)
            if ring_task is not None:
                await ring_task
            if ring_completion_task is not None:
                await ring_completion_task

    app = FastAPI(title="SureSight Worker", lifespan=lifespan)
    register_status_routes(app, configured)
    app.state.worker_metrics = WorkerMetrics()
    from services.worker.admin_jobs import register_admin_job_routes

    register_admin_job_routes(app, configured, clock=clock)
    return app
