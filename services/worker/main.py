"""Private HTTP health listener entrypoint for the worker."""

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import cast

import boto3  # pyright: ignore[reportMissingTypeStubs]
import httpx
from fastapi import FastAPI
from opentelemetry.metrics import CallbackOptions, Observation
from services.worker.camera_contracts import CameraLookExecutor
from services.worker.camera_executor import RingCameraLookExecutor, build_camera_executor
from services.worker.confirmation_expiry import (
    Clock,
    oldest_expired_pending_age_seconds,
    run_confirmation_expiry_loop,
)
from services.worker.ring_integration_completions import (
    run_ring_integration_completion_loop,
)
from services.worker.ring_webhook_followups import run_ring_webhook_followup_loop
from services.worker.runner import WorkerMetrics, run_job_loop, run_reconciler_loop
from services.worker.settings import Settings
from services.worker.status import register_status_routes
from services.worker.supervision import LoopHealth

from suresight_core.http.error_boundaries import register_fastapi_error_boundaries
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import configure_service_telemetry, create_observable_gauge
from suresight_core.vision.package_detection import (
    PackageDetector,
    RekognitionLabelsClient,
)
from suresight_core.vision.settings import VisionSettings

logger = logging.getLogger(__name__)
_CRITICAL_JOB_KINDS = (
    "check_in_due",
    "check_in_missed",
    "emergency_wave",
    "confirmation_resume",
)


def _oldest_expired_confirmation_observations(
    _callback_options: CallbackOptions,
) -> list[Observation]:
    age_seconds = oldest_expired_pending_age_seconds()
    return [] if age_seconds is None else [Observation(age_seconds)]


def _queued_critical_job_observations(
    metrics: WorkerMetrics, _callback_options: CallbackOptions
) -> list[Observation]:
    return [
        Observation(metrics.oldest_queued.get(kind, 0.0), attributes={"job_kind": kind})
        for kind in _CRITICAL_JOB_KINDS
    ]


def _undelivered_check_in_observations(
    metrics: WorkerMetrics, _callback_options: CallbackOptions
) -> list[Observation]:
    return [Observation(metrics.undelivered_expected_check_ins)]


def _dead_job_observations(
    metrics: WorkerMetrics, _callback_options: CallbackOptions
) -> list[Observation]:
    return [
        Observation(count, attributes={"urgency": urgency})
        for urgency, count in metrics.dead_jobs_by_urgency.items()
    ]


def _overdue_emergency_observations(
    metrics: WorkerMetrics, _callback_options: CallbackOptions
) -> list[Observation]:
    return [Observation(metrics.overdue_emergency_first_contacts)]


def _camera_worker_components(
    database_url: str,
    ring_settings: RingSettings | None,
    camera_executor: CameraLookExecutor | None,
    vision_settings: VisionSettings | None,
    package_detector: PackageDetector | None,
    metrics: WorkerMetrics,
) -> tuple[CameraLookExecutor | None, PackageDetector | None]:
    if ring_settings is None:
        return camera_executor, package_detector
    vision = vision_settings or VisionSettings.load()
    executor = camera_executor or build_camera_executor(
        database_url, ring_settings, vision, metrics
    )
    detector = package_detector
    if detector is None and vision.bedrock_enabled:
        region = vision.aws_region
        if region is None:
            raise ValueError("Enabled package analysis requires an AWS region")
        detector = PackageDetector(
            vision,
            cast(
                RekognitionLabelsClient,
                boto3.client("rekognition", region_name=region),  # pyright: ignore[reportUnknownMemberType]
            ),
        )
    return executor, detector


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    ring_settings: RingSettings | None = None,
    camera_executor: CameraLookExecutor | None = None,
    vision_settings: VisionSettings | None = None,
    package_detector: PackageDetector | None = None,
) -> FastAPI:
    """Create the worker's private health application."""
    configured = settings or Settings.load()
    metrics = WorkerMetrics()
    selected_camera_executor, selected_package_detector = _camera_worker_components(
        configured.database_url,
        ring_settings,
        camera_executor,
        vision_settings,
        package_detector,
        metrics,
    )
    loop_health = {
        "confirmation_expiry": LoopHealth(configured.confirmation_expiry_interval_seconds),
        "job_loop": LoopHealth(configured.job_poll_interval_seconds),
        "reconciler_loop": LoopHealth(configured.schedule_reconcile_interval_seconds),
    }
    if ring_settings is not None:
        loop_health["ring_webhook_followups"] = LoopHealth(
            configured.ring_webhook_poll_interval_seconds
        )
        loop_health["ring_integration_completions"] = LoopHealth(
            configured.ring_webhook_poll_interval_seconds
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
                run_confirmation_expiry_loop(
                    configured,
                    clock=clock,
                    stop=stop,
                    health=loop_health["confirmation_expiry"],
                )
            )
            job_task = asyncio.create_task(
                run_job_loop(
                    configured,
                    clock=clock,
                    stop=stop,
                    metrics=metrics,
                    camera_executor=selected_camera_executor,
                    ring_settings=ring_settings,
                    package_detector=selected_package_detector,
                    health=loop_health["job_loop"],
                )
            )
            reconciler_task = asyncio.create_task(
                run_reconciler_loop(
                    configured,
                    clock=clock,
                    stop=stop,
                    metrics=metrics,
                    health=loop_health["reconciler_loop"],
                )
            )
            ring_task = (
                asyncio.create_task(
                    run_ring_webhook_followup_loop(
                        configured,
                        ring_settings,
                        stop=stop,
                        metrics=metrics,
                        health=loop_health["ring_webhook_followups"],
                    )
                )
                if ring_settings is not None
                else None
            )
            ring_completion_task = (
                asyncio.create_task(
                    run_ring_integration_completion_loop(
                        configured,
                        ring_settings,
                        stop=stop,
                        metrics=metrics,
                        health=loop_health["ring_integration_completions"],
                    )
                )
                if ring_settings is not None
                else None
            )
            task_health = {
                expiry_task: "confirmation_expiry",
                job_task: "job_loop",
                reconciler_task: "reconciler_loop",
            }
            if ring_task is not None:
                task_health[ring_task] = "ring_webhook_followups"
            if ring_completion_task is not None:
                task_health[ring_completion_task] = "ring_integration_completions"
            for task, loop_name in task_health.items():
                task.add_done_callback(
                    lambda completed, name=loop_name: on_worker_loop_finished(
                        completed, name, loop_health, _application
                    )
                )
            try:
                yield
            finally:
                stop.set()
                await asyncio.gather(*task_health, return_exceptions=True)

    app = FastAPI(title="SureSight Worker", lifespan=lifespan)
    configure_service_telemetry(
        app,
        "worker",
        configured.otlp_endpoint,
        configured.otlp_headers.get_secret_value() if configured.otlp_headers is not None else None,
    )
    register_fastapi_error_boundaries(app)
    app.state.worker_loop_health = loop_health
    app.state.worker_fatal_loop = None

    def loop_heartbeat_observations(
        _callback_options: CallbackOptions,
    ) -> list[Observation]:
        return [
            Observation(
                health.last_heartbeat_timestamp_seconds,
                attributes={"loop_name": loop_name},
            )
            for loop_name, health in loop_health.items()
            if health.last_heartbeat_timestamp_seconds is not None
        ]

    def expiry_success_observations(
        _callback_options: CallbackOptions,
    ) -> list[Observation]:
        last_success = loop_health["confirmation_expiry"].last_success_timestamp_seconds
        return [] if last_success is None else [Observation(last_success)]

    app.state.worker_loop_heartbeat_gauge = create_observable_gauge(
        "suresight_worker_loop_heartbeat_timestamp_seconds",
        loop_heartbeat_observations,
        unit="s",
    )
    app.state.confirmation_expiry_success_gauge = create_observable_gauge(
        "suresight_confirmation_expiry_last_success_timestamp_seconds",
        expiry_success_observations,
        unit="s",
    )

    app.state.confirmation_expiry_oldest_age_gauge = create_observable_gauge(
        "confirmation_oldest_expired_pending_age_seconds",
        _oldest_expired_confirmation_observations,
        unit="s",
    )
    app.state.worker_queued_critical_job_age_gauge = create_observable_gauge(
        "suresight_worker_queued_critical_job_age_seconds",
        lambda options: _queued_critical_job_observations(metrics, options),
        unit="s",
    )
    app.state.worker_undelivered_check_ins_gauge = create_observable_gauge(
        "suresight_worker_undelivered_expected_check_ins",
        lambda options: _undelivered_check_in_observations(metrics, options),
    )
    app.state.worker_dead_jobs_gauge = create_observable_gauge(
        "suresight_worker_dead_jobs",
        lambda options: _dead_job_observations(metrics, options),
    )
    app.state.worker_overdue_emergencies_gauge = create_observable_gauge(
        "suresight_worker_overdue_emergency_first_contacts",
        lambda options: _overdue_emergency_observations(metrics, options),
    )
    register_status_routes(app, configured, loop_health)
    app.state.worker_metrics = metrics
    from services.worker.admin_jobs import register_admin_job_routes

    register_admin_job_routes(app, configured, clock=clock)
    return app


def on_worker_loop_finished(
    task: asyncio.Task[None],
    loop_name: str,
    loop_health: dict[str, LoopHealth],
    app: FastAPI,
) -> None:
    """Record unexpected task completion and surface fatal failures for shutdown."""
    health = loop_health[loop_name]
    health.finished()
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        app.state.worker_fatal_loop = loop_name
        server = getattr(app.state, "uvicorn_server", None)
        if server is not None:
            server.should_exit = True
        logger.critical(
            "worker_loop_fatal",
            extra={
                "event": "worker_loop_fatal",
                "loop_name": loop_name,
                "exception_type": type(error).__name__,
            },
        )
