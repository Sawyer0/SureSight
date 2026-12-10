"""Durable worker camera domain behavior."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from services.worker.settings import Settings
from services.worker.storm_notifications import notify_members
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_types import (
    Channel,
    NotificationProvider,
)
from suresight_core.jobs.job_records import WorkerJob


def dispatch_sweep_aggregate(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
) -> dict[str, object]:
    """Summarize all persisted child results and send one sweep notification."""
    parent_id = job.payload.get("parent_job_id")
    if not isinstance(parent_id, int):
        raise ValueError("Sweep aggregate requires parent_job_id")
    parent = connection.execute(
        """SELECT home_id, payload, request_id, pending_children FROM app.worker_jobs
           WHERE id = %s AND kind = 'nightly_sweep'""",
        (parent_id,),
    ).fetchone()
    if parent is None:
        raise ValueError("Sweep aggregate parent does not exist")
    home_id, payload, request_id, pending = parent
    if (
        not isinstance(home_id, UUID)
        or not isinstance(payload, dict)
        or not isinstance(request_id, str)
    ):
        raise RuntimeError("Postgres returned an invalid sweep parent")
    if not isinstance(pending, int):
        raise RuntimeError("Postgres returned an invalid sweep pending counter")
    home_payload = cast(dict[str, object], payload)
    total = home_payload.get("total_cameras", 0)
    if not isinstance(total, int):
        count_row = connection.execute(
            "SELECT count(*) FROM app.worker_jobs WHERE parent_job_id = %s", (parent_id,)
        ).fetchone()
        if count_row is None or not isinstance(count_row[0], int):
            raise RuntimeError("Postgres returned an invalid camera count")
        total = count_row[0]
    completed = connection.execute(
        """SELECT count(*) FROM app.worker_jobs WHERE parent_job_id = %s
             AND status = 'completed' AND result ->> 'status' NOT LIKE 'skipped%%'""",
        (parent_id,),
    ).fetchone()
    if completed is None or not isinstance(completed[0], int):
        raise RuntimeError("Postgres returned an invalid sweep result count")
    message = f"{completed[0]} of {total} cameras checked."
    recipient_rows = connection.execute(
        "SELECT nightly_sweep_notify_member_ids FROM app.homes WHERE id = %s", (home_id,)
    ).fetchone()
    recipients: object = recipient_rows[0] if recipient_rows is not None else []
    aggregate_job = WorkerJob(
        job.id,
        home_id,
        job.kind,
        job.payload,
        job.attempts,
        job.max_attempts,
        request_id,
        job.parent_job_id,
        job.pending_children,
    )
    delivery = notify_members(
        connection,
        aggregate_job,
        home_id,
        recipients,
        "nightly_sweep",
        message,
        providers,
        settings,
        metrics,
        now,
    )
    return {
        "status": "aggregated",
        "cameras_checked": completed[0],
        "cameras_total": total,
        "delivery": delivery,
    }
