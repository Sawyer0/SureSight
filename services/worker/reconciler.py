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
        camera_schedules = reconcile_camera_schedules(
            connection,
            now,
            battery_health_sampling_enabled=settings.battery_health_sampling_enabled,
        )
        expired_sweeps = enqueue_sweep_deadlines(connection, now)
        reaped_camera_children = reconcile_dead_camera_children(connection, now)
        recovered = recover_stuck_deliveries(connection, now, providers)
        exhausted = sweep_exhausted_emergencies(connection, now)
        pruned = prune_worker_jobs(connection, now)
        metrics.oldest_queued = queued_job_age_metrics(connection, now)
        metrics.undelivered_expected_check_ins = count_undelivered_expected_check_ins(
            connection, now
        )
        metrics.dead_jobs_by_urgency = dead_jobs_by_urgency(connection)
        metrics.overdue_emergency_first_contacts = count_overdue_emergency_first_contacts(
            connection, now
        )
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


def count_undelivered_expected_check_ins(
    connection: Connection[tuple[object, ...]], now: datetime
) -> int:
    """Count opted-in daily checks over ten minutes late without any sent prompt."""
    row = connection.execute(
        """SELECT count(*)
           FROM app.check_ins AS check_in
           JOIN app.homes AS home ON home.id = check_in.home_id
           WHERE home.checkins_enabled IS TRUE
             AND check_in.kind = 'daily'
             AND check_in.status NOT IN ('confirmed', 'canceled', 'away', 'later_used')
             AND check_in.scheduled_for <= %s - interval '10 minutes'
             AND NOT EXISTS (
                 SELECT 1
                 FROM app.worker_jobs AS job
                 JOIN app.deliveries AS delivery
                   ON delivery.request_id = job.request_id
                 WHERE job.kind = 'check_in_due'
                   AND job.home_id = check_in.home_id
                   AND job.payload ->> 'check_in_id' = check_in.id::text
                   AND delivery.kind = 'check_in'
                   AND delivery.status = 'sent'
                   AND delivery.sent_at IS NOT NULL
                   AND delivery.sent_at >= check_in.scheduled_for
                   AND delivery.sent_at <= %s
             )""",
        (now, now),
    ).fetchone()
    if row is None or not isinstance(row[0], int):
        raise RuntimeError("Postgres returned an invalid undelivered check-in count")
    return row[0]


def dead_jobs_by_urgency(connection: Connection[tuple[object, ...]]) -> dict[str, int]:
    """Count dead jobs by bounded page-versus-ticket urgency labels."""
    rows = connection.execute(
        """SELECT CASE
                    WHEN kind IN ('check_in_due', 'check_in_missed', 'confirmation_resume')
                      OR kind LIKE 'emergency%'
                    THEN 'critical' ELSE 'ticket'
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


def count_overdue_emergency_first_contacts(
    connection: Connection[tuple[object, ...]], now: datetime
) -> int:
    """Count emergencies lacking timely contact.

    Keep a resolved late-contact emergency visible for ten minutes so the
    one-minute rule evaluation cannot miss it between reconciler samples.
    """
    row = connection.execute(
        """SELECT count(*)
           FROM app.emergencies AS emergency
           LEFT JOIN LATERAL (
               SELECT min(delivery.sent_at) AS sent_at
               FROM app.deliveries AS delivery
               WHERE delivery.kind = 'emergency'
                 AND delivery.ref_id = emergency.id
                 AND delivery.status = 'sent'
                 AND delivery.sent_at IS NOT NULL
                 AND delivery.sent_at >= emergency.created_at
                 AND delivery.sent_at <= %s
           ) AS first_contact ON TRUE
           WHERE emergency.created_at <= %s - interval '60 seconds'
             AND (first_contact.sent_at IS NULL
                  OR first_contact.sent_at > emergency.created_at + interval '60 seconds')
             AND (emergency.status = 'open'
                  OR emergency.created_at >= %s - interval '10 minutes')""",
        (now, now, now),
    ).fetchone()
    if row is None or not isinstance(row[0], int):
        raise RuntimeError("Postgres returned an invalid overdue emergency count")
    return row[0]
