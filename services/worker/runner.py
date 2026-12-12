"""Durable schedule reconciliation and check-in/emergency job execution."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Protocol

from opentelemetry import trace
from psycopg import Connection
from psycopg.types.json import Jsonb
from services.worker.camera_contracts import CameraLookExecutor
from services.worker.camera_sweep_jobs import terminal_camera_child
from services.worker.job_dispatch import process_job
from services.worker.reconciler import run_reconciler_once
from services.worker.settings import Settings
from services.worker.supervision import LoopHealth
from services.worker.worker_metrics import WorkerMetrics
from services.worker.worker_time import require_utc

from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.channels.provider_factory import configured_providers
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    fail_worker_job,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.telemetry import (
    record_redacted_exception,
    worker_job_span,
)
from suresight_core.vision.package_detection import PackageDetector

logger = logging.getLogger(__name__)
_JOB_KINDS = (
    "check_in_due",
    "check_in_missed",
    "slo_evaluation",
    "emergency_wave",
    "ring_link_lapsed",
    "nightly_sweep",
    "sweep_aggregate",
    "storm_check",
    "watch",
    "camera_look",
    "alexa_change_report",
    "battery_solar_sample",
    "package_watch",
    "camera_event_check",
)
_SCHEDULED_JOB_KINDS = frozenset(
    {
        "check_in_due",
        "check_in_missed",
        "slo_evaluation",
        "nightly_sweep",
        "storm_check",
        "watch",
        "alexa_change_report",
        "battery_solar_sample",
        "package_watch",
    }
)


class Clock(Protocol):
    """Provide a testable UTC clock."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        ...


class SystemClock:
    """Read the operating-system UTC clock."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        return datetime.now(UTC)


def process_one_job(
    settings: Settings,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
    camera_executor: CameraLookExecutor | None = None,
    ring_settings: RingSettings | None = None,
    package_detector: PackageDetector | None = None,
) -> bool:
    """Claim and process at most one supported job with lease fencing."""
    require_utc(now)
    with connect_worker_database(settings.database_url) as connection:
        for kind in _JOB_KINDS:
            job = claim_worker_job(connection, settings.worker_id, now, kind=kind)
            if job is None:
                continue
            delayed_job = job.kind in _SCHEDULED_JOB_KINDS
            with worker_job_span(
                job.request_id,
                job.traceparent,
                delayed=delayed_job,
                operation="worker.job.process",
                job_kind=job.kind,
            ) as job_span:
                job_span.set_attribute("job.attempt", job.attempts)
                try:
                    result = process_job(
                        connection,
                        job,
                        now,
                        settings,
                        providers,
                        metrics,
                        camera_executor,
                        ring_settings,
                        package_detector,
                    )
                except RuntimeError as error:
                    record_redacted_exception(job_span, error)
                    job_span.set_status(trace.Status(trace.StatusCode.ERROR))
                    raise
                except Exception as error:
                    record_redacted_exception(job_span, error)
                    job_span.set_status(trace.Status(trace.StatusCode.ERROR))
                    return _record_job_failure(connection, job, kind, error, now, settings)
            if job.kind == "camera_look":
                terminal_status = (
                    "skipped"
                    if str(result.get("status", "")).startswith("skipped")
                    else "completed"
                )
                if not terminal_camera_child(
                    connection,
                    job,
                    now,
                    terminal_status=terminal_status,
                    result=result,
                    worker_id=settings.worker_id,
                ):
                    logger.warning(
                        "worker_job_lease_lost",
                        extra={"event": "worker_job_lease_lost", "kind": kind},
                    )
                return True
            if job.kind in {"watch", "package_watch"} and str(result.get("status", "")).startswith(
                "skipped"
            ):
                connection.execute(
                    """UPDATE app.worker_jobs SET status = 'skipped', result = %s,
                              locked_by = NULL, lease_until = NULL, updated_at = %s
                       WHERE id = %s AND status = 'running' AND locked_by = %s
                         AND lease_until > %s""",
                    (Jsonb(result), now, job.id, settings.worker_id, now),
                )
                return True
            if job.kind == "alexa_change_report" and str(result.get("status", "")).startswith(
                "skipped"
            ):
                connection.execute(
                    """UPDATE app.worker_jobs SET status = 'skipped', result = %s,
                              locked_by = NULL, lease_until = NULL, updated_at = %s
                       WHERE id = %s AND status = 'running' AND locked_by = %s
                         AND lease_until > %s""",
                    (Jsonb(result), now, job.id, settings.worker_id, now),
                )
                return True
            if not complete_worker_job(connection, job.id, settings.worker_id, result, now):
                logger.warning(
                    "worker_job_lease_lost",
                    extra={"event": "worker_job_lease_lost", "kind": kind},
                )
            return True
    return False


def _record_job_failure(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    kind: str,
    error: Exception,
    now: datetime,
    settings: Settings,
) -> bool:
    """Persist a safe error code on the claimed worker job."""
    if job.kind == "camera_look" and job.attempts >= job.max_attempts:
        terminal_camera_child(
            connection,
            job,
            now,
            terminal_status="dead",
            result={"status": "dead", "error": type(error).__name__},
            worker_id=settings.worker_id,
        )
        return True
    error_code = error.code if isinstance(error, SureSightError) else type(error).__name__
    status = fail_worker_job(connection, job.id, settings.worker_id, error_code, now)
    if status == "dead" and _critical_job(kind):
        logger.error(
            "worker_critical_job_dead",
            extra={"event": "worker_critical_job_dead", "kind": kind},
        )
    return True


def _critical_job(kind: str) -> bool:
    return kind in {"check_in_due", "check_in_missed", "emergency_wave", "ring_link_lapsed"}


async def run_job_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    stop: asyncio.Event,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: WorkerMetrics | None = None,
    camera_executor: CameraLookExecutor | None = None,
    ring_settings: RingSettings | None = None,
    package_detector: PackageDetector | None = None,
    health: LoopHealth | None = None,
) -> None:
    """Run supported durable jobs until a graceful stop signal arrives."""
    current_clock = clock or SystemClock()
    metric_sink = metrics or WorkerMetrics()
    provider_map = providers or configured_providers(DeliveryProviderSettings.load())
    while not stop.is_set():
        if health is not None:
            health.heartbeat()
        retry_delay = settings.job_poll_interval_seconds
        try:
            processed = await asyncio.to_thread(
                process_one_job,
                settings,
                current_clock.now(),
                provider_map,
                metric_sink,
                camera_executor,
                ring_settings,
                package_detector,
            )
            if health is not None:
                health.succeeded()
            if not processed:
                await asyncio.wait_for(stop.wait(), timeout=settings.job_poll_interval_seconds)
        except TimeoutError:
            continue
        except RuntimeError:
            raise
        except Exception:
            logger.exception(
                "worker_job_loop_iteration_failed",
                extra={"event": "worker_job_loop_iteration_failed"},
            )
            retry_delay = settings.job_poll_interval_seconds if health is None else health.failed()
            try:
                await asyncio.wait_for(stop.wait(), timeout=retry_delay)
            except TimeoutError:
                continue


async def run_reconciler_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    stop: asyncio.Event,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: WorkerMetrics | None = None,
    health: LoopHealth | None = None,
) -> None:
    """Reconcile immediately on startup and then at the configured 60-second cadence."""
    current_clock = clock or SystemClock()
    metric_sink = metrics or WorkerMetrics()
    provider_map = providers or configured_providers(DeliveryProviderSettings.load())
    while not stop.is_set():
        if health is not None:
            health.heartbeat()
        retry_delay = settings.schedule_reconcile_interval_seconds
        try:
            await asyncio.to_thread(
                run_reconciler_once, settings, current_clock.now(), provider_map, metric_sink
            )
            if health is not None:
                health.succeeded()
        except RuntimeError:
            raise
        except Exception:
            logger.exception(
                "worker_reconciler_iteration_failed",
                extra={"event": "worker_reconciler_iteration_failed"},
            )
            if health is not None:
                retry_delay = health.failed()
        try:
            await asyncio.wait_for(stop.wait(), timeout=retry_delay)
        except TimeoutError:
            continue
