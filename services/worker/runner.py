"""Durable schedule reconciliation and check-in/emergency job execution."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from psycopg import Connection, connect
from services.worker.checkin_jobs import (
    dispatch_check_in_due,
    dispatch_missed_check_in,
)
from services.worker.checkin_schedules import reconcile_daily_check_ins
from services.worker.emergency_jobs import (
    dispatch_emergency_wave,
    sweep_exhausted_emergencies,
)
from services.worker.ring_link_jobs import dispatch_ring_link_lapsed
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics
from services.worker.worker_time import require_utc

from suresight_core.channels.delivery_records import recover_stuck_deliveries
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.channels.provider_factory import configured_providers
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    fail_worker_job,
    prune_worker_jobs,
)

logger = logging.getLogger(__name__)
_JOB_KINDS = ("check_in_due", "check_in_missed", "emergency_wave", "ring_link_lapsed")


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
) -> bool:
    """Claim and process at most one supported job with lease fencing."""
    require_utc(now)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        for kind in _JOB_KINDS:
            job = claim_worker_job(connection, settings.worker_id, now, kind=kind)
            if job is None:
                continue
            try:
                result = _process_job(connection, job, now, settings, providers, metrics)
            except Exception as error:
                status = fail_worker_job(
                    connection, job.id, settings.worker_id, type(error).__name__, now
                )
                if status == "dead" and _critical_job(kind):
                    logger.error(
                        "worker_critical_job_dead",
                        extra={"event": "worker_critical_job_dead", "kind": kind},
                    )
                return True
            if not complete_worker_job(connection, job.id, settings.worker_id, result, now):
                logger.warning(
                    "worker_job_lease_lost",
                    extra={"event": "worker_job_lease_lost", "kind": kind},
                )
            return True
    return False


def _process_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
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


def run_reconciler_once(
    settings: Settings,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> tuple[int, int]:
    """Run the 60-second schedule, delivery recovery, and retention sweeps."""
    require_utc(now)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        schedules = reconcile_daily_check_ins(connection, now)
        recovered = recover_stuck_deliveries(connection, now, providers)
        exhausted = sweep_exhausted_emergencies(connection, now)
        pruned = prune_worker_jobs(connection, now)
        metrics.oldest_queued = _queued_age_metrics(connection, now)
    if recovered or pruned:
        logger.info(
            "worker_reconciler_sweeps_completed",
            extra={
                "event": "worker_reconciler_sweeps_completed",
                "recovered": recovered,
                "pruned": pruned,
                "exhausted_emergencies": exhausted,
            },
        )
    return schedules, recovered


def _queued_age_metrics(
    connection: Connection[tuple[object, ...]], now: datetime
) -> dict[str, float]:
    rows = connection.execute(
        """SELECT kind, extract(epoch FROM (%s - min(run_at)))
           FROM app.worker_jobs WHERE status = 'queued' AND run_at <= %s GROUP BY kind""",
        (now, now),
    ).fetchall()
    result: dict[str, float] = {}
    for kind, age in rows:
        if not isinstance(kind, str) or not isinstance(age, (int, float, Decimal)):
            raise RuntimeError("Postgres returned invalid queued-job metrics")
        result[kind] = max(0.0, float(age))
    return result


def _critical_job(kind: str) -> bool:
    return kind in {"check_in_due", "check_in_missed", "emergency_wave", "ring_link_lapsed"}


async def run_job_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    stop: asyncio.Event,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: WorkerMetrics | None = None,
) -> None:
    """Run supported durable jobs until a graceful stop signal arrives."""
    current_clock = clock or SystemClock()
    metric_sink = metrics or WorkerMetrics()
    provider_map = providers or configured_providers(DeliveryProviderSettings.load())
    while not stop.is_set():
        try:
            processed = await asyncio.to_thread(
                process_one_job,
                settings,
                current_clock.now(),
                provider_map,
                metric_sink,
            )
            if not processed:
                await asyncio.wait_for(stop.wait(), timeout=settings.job_poll_interval_seconds)
        except TimeoutError:
            continue
        except Exception:
            logger.exception(
                "worker_job_loop_iteration_failed",
                extra={"event": "worker_job_loop_iteration_failed"},
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.job_poll_interval_seconds)
            except TimeoutError:
                continue


async def run_reconciler_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    stop: asyncio.Event,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: WorkerMetrics | None = None,
) -> None:
    """Reconcile immediately on startup and then at the configured 60-second cadence."""
    current_clock = clock or SystemClock()
    metric_sink = metrics or WorkerMetrics()
    provider_map = providers or configured_providers(DeliveryProviderSettings.load())
    while not stop.is_set():
        try:
            await asyncio.to_thread(
                run_reconciler_once, settings, current_clock.now(), provider_map, metric_sink
            )
        except Exception:
            logger.exception(
                "worker_reconciler_iteration_failed",
                extra={"event": "worker_reconciler_iteration_failed"},
            )
        try:
            await asyncio.wait_for(
                stop.wait(), timeout=settings.schedule_reconcile_interval_seconds
            )
        except TimeoutError:
            continue
