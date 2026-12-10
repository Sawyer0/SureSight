"""Private HTTP health listener entrypoint for the worker."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from services.worker.camera_contracts import CameraLookExecutor
from services.worker.camera_executor import RingCameraLookExecutor, build_camera_executor
from services.worker.confirmation_expiry import Clock, run_confirmation_expiry_loop
from services.worker.ring_integration_completions import (
    run_ring_integration_completion_loop,
)
from services.worker.ring_webhook_followups import run_ring_webhook_followup_loop
from services.worker.runner import WorkerMetrics, run_job_loop, run_reconciler_loop
from services.worker.settings import Settings
from services.worker.status import register_status_routes

from suresight_core.ring.settings import RingSettings
from suresight_core.vision.settings import VisionSettings


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    ring_settings: RingSettings | None = None,
    camera_executor: CameraLookExecutor | None = None,
    vision_settings: VisionSettings | None = None,
) -> FastAPI:
    """Create the worker's private health application."""
    configured = settings or Settings.load()
    metrics = WorkerMetrics()
    selected_camera_executor = camera_executor
    if selected_camera_executor is None and ring_settings is not None:
        selected_camera_executor = build_camera_executor(
            configured.database_url,
            ring_settings,
            vision_settings or VisionSettings.load(),
            metrics,
        )

    @asynccontextmanager
    async def lifespan(_application: FastAPI) -> AsyncGenerator[None, None]:
        """Start and stop the worker's durable queue and scheduled sweep loops."""
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, read=None),
            follow_redirects=False,
            proxy=(
                ring_settings.static_egress_proxy_url.get_secret_value()
                if ring_settings is not None and ring_settings.static_egress_proxy_url is not None
                else None
            ),
        ) as whep_http_client:
            if isinstance(selected_camera_executor, RingCameraLookExecutor):
                selected_camera_executor.bind_whep_transport(
                    whep_http_client, asyncio.get_running_loop()
                )
            stop = asyncio.Event()
            metrics = _application.state.worker_metrics
            expiry_task = asyncio.create_task(
                run_confirmation_expiry_loop(configured, clock=clock, stop=stop)
            )
            job_task = asyncio.create_task(
                run_job_loop(
                    configured,
                    clock=clock,
                    stop=stop,
                    metrics=metrics,
                    camera_executor=selected_camera_executor,
                )
            )
            reconciler_task = asyncio.create_task(
                run_reconciler_loop(configured, clock=clock, stop=stop, metrics=metrics)
            )
            ring_task = (
                asyncio.create_task(
                    run_ring_webhook_followup_loop(
                        configured, ring_settings, stop=stop, metrics=metrics
                    )
                )
                if ring_settings is not None
                else None
            )
            ring_completion_task = (
                asyncio.create_task(
                    run_ring_integration_completion_loop(
                        configured, ring_settings, stop=stop, metrics=metrics
                    )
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
    app.state.worker_metrics = metrics
    from services.worker.admin_jobs import register_admin_job_routes

    register_admin_job_routes(app, configured, clock=clock)
    return app
