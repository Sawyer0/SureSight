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
from services.worker.checkin_schedules import reconcile_daily_check_ins
from services.worker.emergency_jobs import sweep_exhausted_emergencies
from services.worker.settings import Settings
from services.worker.slo_evaluation_jobs import reconcile_slo_evaluations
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
    """Run the 60-second schedule, delivery recovery, and retention sweeps."""
    require_utc(now)
    with connect_worker_database(settings.database_url) as connection:
        schedules = reconcile_daily_check_ins(connection, now)
        slo_evaluations = reconcile_slo_evaluations(connection, now)
        camera_schedules = reconcile_camera_schedules(connection, now)
        expired_sweeps = enqueue_sweep_deadlines(connection, now)
        reaped_camera_children = reconcile_dead_camera_children(connection, now)
        recovered = recover_stuck_deliveries(connection, now, providers)
        exhausted = sweep_exhausted_emergencies(connection, now)
        pruned = prune_worker_jobs(connection, now)
        metrics.oldest_queued = _queued_age_metrics(connection, now)
    if (
        recovered
        or pruned
        or camera_schedules
        or expired_sweeps
        or reaped_camera_children
        or slo_evaluations
    ):
        logger.info(
            "worker_reconciler_sweeps_completed",
            extra={
                "event": "worker_reconciler_sweeps_completed",
                "recovered": recovered,
                "pruned": pruned,
                "exhausted_emergencies": exhausted,
                "camera_schedules": camera_schedules,
                "sweep_deadlines": expired_sweeps,
                "reaped_camera_children": reaped_camera_children,
                "slo_evaluations": slo_evaluations,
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
