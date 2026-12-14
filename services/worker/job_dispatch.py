"""Route claimed jobs to their owning worker domains."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from services.worker.battery_solar_jobs import dispatch_battery_solar_sample
from services.worker.camera_contracts import CameraLookExecutor
from services.worker.camera_sweep_aggregate import dispatch_sweep_aggregate
from services.worker.camera_sweep_jobs import dispatch_nightly_sweep
from services.worker.condition_alert_jobs import dispatch_condition_alert
from services.worker.confirmation_resume_jobs import dispatch_confirmation_resume
from services.worker.event_visual_checks import dispatch_camera_event_check
from services.worker.package_watch_jobs import (
    PackageSnapshotExecutor,
    dispatch_package_delivery,
    dispatch_package_watch,
    is_package_delivery_event,
)
from services.worker.ring_link_jobs import dispatch_ring_link_lapsed
from services.worker.settings import Settings
from services.worker.storm_jobs import dispatch_storm_check
from services.worker.watch_jobs import dispatch_camera_look, dispatch_watch
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.alexa.smart_home import AlexaSmartHomeClient, dispatch_change_report
from suresight_core.billing.subscriptions import entitlement_allows_paid_features
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.package_detection import PackageDetector


def process_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
    camera_executor: CameraLookExecutor | None,
    ring_settings: RingSettings | None = None,
    package_detector: PackageDetector | None = None,
) -> dict[str, object]:
    """Dispatch one claimed V1 camera, Ring, package, or Alexa job."""
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
    if job.kind in {
        "alexa_change_report",
        "battery_solar_sample",
        "condition_alert_delivery",
        "confirmation_resume",
    }:
        return _process_integration_job(
            connection, job, now, settings, ring_settings, providers, metrics
        )
    if job.kind in _PAID_WORKER_JOB_KINDS and not _home_allows_paid_features(
        connection, job.home_id, settings
    ):
        return {"status": "skipped_subscription_inactive"}
    if job.kind in {"package_watch", "camera_event_check"}:
        return _process_camera_feature_job(
            connection,
            job,
            now,
            settings,
            providers,
            metrics,
            camera_executor,
            package_detector,
        )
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
    if job.kind == "ring_link_lapsed":
        return dispatch_ring_link_lapsed(connection, job, now, providers, metrics)
    raise ValueError(f"Unsupported worker job kind: {job.kind}")


_PAID_WORKER_JOB_KINDS = frozenset(
    {
        "nightly_sweep",
        "sweep_aggregate",
        "storm_check",
        "watch",
        "camera_look",
        "package_watch",
        "camera_event_check",
    }
)


def _process_package_watch_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    camera_executor: CameraLookExecutor | None,
    detector: PackageDetector | None,
) -> dict[str, object]:
    """Run package analysis only with the configured in-memory camera and model clients."""
    if is_package_delivery_event(job):
        return dispatch_package_delivery(connection, job, now)
    if camera_executor is None or not callable(
        getattr(camera_executor, "capture_package_crop", None)
    ):
        raise SureSightError("NOT_CONFIGURED", "PackageSnapshotExecutor is required")
    if detector is None:
        raise SureSightError("NOT_CONFIGURED", "PackageDetector is required")
    return dispatch_package_watch(
        connection,
        job,
        now,
        settings,
        cast(PackageSnapshotExecutor, camera_executor),
        detector,
    )


def _process_camera_feature_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
    camera_executor: CameraLookExecutor | None,
    package_detector: PackageDetector | None,
) -> dict[str, object]:
    """Route one feature-gated package or Ring event camera job."""
    if job.kind == "package_watch":
        return _process_package_watch_job(
            connection, job, now, settings, camera_executor, package_detector
        )
    if job.kind == "camera_event_check":
        if camera_executor is None:
            raise RuntimeError("CameraLookExecutor is required for event camera checks")
        return dispatch_camera_event_check(
            connection, job, now, camera_executor, providers, settings, metrics
        )
    raise ValueError(f"Unsupported camera feature job: {job.kind}")


def _home_allows_paid_features(
    connection: Connection[tuple[object, ...]], home_id: UUID, settings: Settings
) -> bool:
    row = connection.execute(
        "SELECT subscription_status FROM app.homes WHERE id = %s", (home_id,)
    ).fetchone()
    if row is None or not isinstance(row[0], str):
        raise RuntimeError("Postgres returned an invalid home subscription status")
    return entitlement_allows_paid_features(
        row[0],
        app_env=settings.app_env,
        staging_override=settings.billing_staging_override,
    )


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


def _process_alexa_change_report(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
) -> dict[str, object]:
    """Dispatch a durable Alexa state update using encrypted-token settings."""
    raw_sensor_id = job.payload.get("sensor_id")
    if not isinstance(raw_sensor_id, str):
        raise ValueError("Alexa ChangeReport job has no sensor_id")
    try:
        sensor_id = UUID(raw_sensor_id)
    except ValueError as error:
        raise ValueError("Alexa ChangeReport job has an invalid sensor_id") from error
    if settings.alexa_lwa_client_id is None or settings.alexa_lwa_client_secret is None:
        raise RuntimeError("Alexa LWA client credentials are required to deliver ChangeReports")
    client = AlexaSmartHomeClient(
        settings.alexa_lwa_client_id.get_secret_value(),
        settings.alexa_lwa_client_secret.get_secret_value(),
    )
    return dispatch_change_report(
        connection,
        sensor_id,
        client,
        settings.alexa_token_keyring,
        now,
    )


def _process_integration_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    ring_settings: RingSettings | None,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    if job.kind == "confirmation_resume":
        return dispatch_confirmation_resume(connection, job, settings)
    if job.kind == "alexa_change_report":
        return _process_alexa_change_report(connection, job, now, settings)
    if job.kind == "condition_alert_delivery":
        return dispatch_condition_alert(connection, job, now, providers, settings, metrics)
    if ring_settings is None:
        raise RuntimeError("RingSettings are required for battery sampling")
    return dispatch_battery_solar_sample(connection, job, now, settings, ring_settings)
