"""Route claimed jobs to their owning worker domains."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection
from services.worker.camera_contracts import CameraLookExecutor
from services.worker.camera_sweep_aggregate import dispatch_sweep_aggregate
from services.worker.camera_sweep_jobs import dispatch_nightly_sweep
from services.worker.checkin_jobs import dispatch_check_in_due, dispatch_missed_check_in
from services.worker.emergency_jobs import dispatch_emergency_wave
from services.worker.ring_link_jobs import dispatch_ring_link_lapsed
from services.worker.settings import Settings
from services.worker.storm_jobs import dispatch_storm_check
from services.worker.watch_jobs import dispatch_camera_look, dispatch_watch
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.jobs.job_records import WorkerJob


def process_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
    camera_executor: CameraLookExecutor | None,
) -> dict[str, object]:
    """Dispatch one claimed job to the camera, check-in, or emergency domain."""
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
    if job.kind in {"watch", "camera_look"}:
        return _process_camera_job(
            connection, job, now, settings, providers, metrics, camera_executor
        )
    if job.kind in {"nightly_sweep", "sweep_aggregate"}:
        if job.kind == "nightly_sweep":
            return dispatch_nightly_sweep(connection, job, now)
        return dispatch_sweep_aggregate(connection, job, now, providers, settings, metrics)
    if job.kind == "storm_check":
        return dispatch_storm_check(
            connection, job, now, settings.weather_user_agent, providers, settings, metrics
        )
    return _process_checkin_job(connection, job, now, settings, providers, metrics)


def _process_camera_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
    camera_executor: CameraLookExecutor | None,
) -> dict[str, object]:
    if camera_executor is None:
        raise RuntimeError("CameraLookExecutor is required to process camera jobs")
    if job.kind == "camera_look":
        return dispatch_camera_look(connection, job, now, camera_executor)
    return dispatch_watch(connection, job, now, camera_executor, providers, settings, metrics)


def _process_checkin_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    if job.kind == "check_in_due":
        return dispatch_check_in_due(connection, job, now, settings, providers, metrics)
    if job.kind == "check_in_missed":
        return dispatch_missed_check_in(connection, job, now)
    if job.kind == "emergency_wave":
        emergency_id = UUID(str(job.payload["emergency_id"]))
        return dispatch_emergency_wave(
            connection, job, emergency_id, now, settings, providers, metrics
        )
    if job.kind == "ring_link_lapsed":
        return dispatch_ring_link_lapsed(connection, job, now, settings, providers, metrics)
    raise ValueError(f"Unsupported worker job kind: {job.kind}")
