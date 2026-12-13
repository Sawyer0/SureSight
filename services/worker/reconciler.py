"""Run periodic worker schedule, recovery, and retention maintenance."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from psycopg import Connection
from services.worker.camera_schedules import reconcile_camera_schedules
from services.worker.camera_sweep_maintenance import (
    enqueue_sweep_deadlines,
    reconcile_dead_camera_children,
)
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics
from services.worker.worker_time import require_utc

from suresight_core.channels.delivery_records import recover_stuck_deliveries
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.jobs.worker_jobs import prune_worker_jobs

logger = logging.getLogger(__name__)


def run_reconciler_once(
    settings: Settings,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> tuple[int, int]:
    """Run camera schedules, delivery recovery, and retention sweeps."""
    require_utc(now)
    with connect_worker_database(settings.database_url) as connection:
        camera_schedules = reconcile_camera_schedules(
            connection,
            now,
            battery_health_sampling_enabled=settings.battery_health_sampling_enabled,
        )
        expired_sweeps = enqueue_sweep_deadlines(connection, now)
        reaped_camera_children = reconcile_dead_camera_children(connection, now)
        recovered = recover_stuck_deliveries(connection, now, providers)
        pruned = prune_worker_jobs(connection, now)
        metrics.oldest_queued = queued_job_age_metrics(connection, now)
        metrics.dead_jobs_by_urgency = dead_jobs_by_urgency(connection)
    if (
        recovered
        or pruned
        or camera_schedules
        or expired_sweeps
        or reaped_camera_children
    ):
        logger.info(
            "worker_reconciler_sweeps_completed",
            extra={
                "event": "worker_reconciler_sweeps_completed",
                "recovered": recovered,
                "pruned": pruned,
                "camera_schedules": camera_schedules,
                "sweep_deadlines": expired_sweeps,
                "reaped_camera_children": reaped_camera_children,
            },
        )
    return camera_schedules, recovered


def queued_job_age_metrics(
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


def dead_jobs_by_urgency(connection: Connection[tuple[object, ...]]) -> dict[str, int]:
    """Count dead jobs by bounded page-versus-ticket urgency labels."""
    rows = connection.execute(
        """SELECT CASE
                    WHEN kind = 'ring_link_lapsed' THEN 'critical' ELSE 'ticket'
                  END AS urgency,
                  count(*)
           FROM app.worker_jobs
           WHERE status = 'dead'
           GROUP BY urgency"""
    ).fetchall()
    counts = {"critical": 0, "ticket": 0}
    for urgency, count in rows:
        if not isinstance(urgency, str) or urgency not in counts or not isinstance(count, int):
            raise RuntimeError("Postgres returned invalid dead-job urgency counts")
        counts[urgency] = count
    return counts
