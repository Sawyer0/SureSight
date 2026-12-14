"""Durable worker camera domain behavior."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb
from services.worker.camera_dark import apply_nightly_lens_result
from services.worker.camera_job_queue import (
    enqueue_aggregate,
    enqueue_aggregate_by_parent,
    enqueue_child_once,
    mapping_datetime,
    payload_datetime,
)

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import record_worker_dead_letter


def dispatch_nightly_sweep(
    connection: Connection[tuple[object, ...]], job: WorkerJob, now: datetime
) -> dict[str, object]:
    """Fan a nightly parent job out to one durable child per eligible camera."""
    if job.home_id is None:
        raise ValueError("Nightly sweep job has no home")
    raw_date = job.payload.get("sweep_date")
    if not isinstance(raw_date, str):
        raise ValueError("Nightly sweep job has no sweep_date")
    sweep_date = date.fromisoformat(raw_date)
    deadline = payload_datetime(job.payload, "deadline")
    with connection.transaction():
        devices = connection.execute(
            """SELECT id FROM app.devices WHERE home_id = %s AND is_camera IS TRUE
               AND checks_enabled IS TRUE
               ORDER BY id""",
            (job.home_id,),
        ).fetchall()
        inserted = 0
        total = len(devices)
        for (device_id,) in devices:
            if not isinstance(device_id, UUID):
                raise RuntimeError("Postgres returned an invalid sweep device")
            child_id = enqueue_child_once(
                connection,
                home_id=job.home_id,
                parent_job_id=job.id,
                request_id=job.request_id,
                device_id=device_id,
                run_at=now,
                idempotency_key=f"sweep:{job.home_id}:{sweep_date.isoformat()}:{device_id}",
                payload={"device_id": str(device_id), "sweep_date": sweep_date.isoformat()},
            )
            if child_id is not None:
                inserted += 1
        if inserted:
            connection.execute(
                """UPDATE app.worker_jobs SET pending_children = pending_children + %s,
                       payload = payload || %s, updated_at = %s
                   WHERE id = %s AND status = 'running' AND locked_by IS NOT NULL""",
                (
                    inserted,
                    Jsonb({"total_cameras": total, "deadline": deadline.isoformat()}),
                    now,
                    job.id,
                ),
            )
        pending_row = connection.execute(
            "SELECT pending_children FROM app.worker_jobs WHERE id = %s", (job.id,)
        ).fetchone()
        if pending_row is None or not isinstance(pending_row[0], int):
            raise RuntimeError("Nightly sweep parent counter is missing")
        if total == 0 or (inserted == 0 and pending_row[0] == 0):
            enqueue_aggregate(connection, job, now, sweep_date, deadline)
    return {"status": "fanned_out", "children_inserted": inserted, "cameras": total}


def terminal_camera_child(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    *,
    terminal_status: str,
    result: Mapping[str, object],
    worker_id: str,
) -> bool:
    """Persist child output before decrementing the parent's pending counter."""
    if terminal_status not in {"completed", "failed", "skipped", "dead"}:
        raise ValueError("Camera child terminal status is invalid")
    with connection.transaction():
        updated = connection.execute(
            """UPDATE app.worker_jobs SET status = %s, result = %s, locked_by = NULL,
                      lease_until = NULL, updated_at = %s
               WHERE id = %s AND status = 'running' AND locked_by = %s AND lease_until > %s
               RETURNING parent_job_id""",
            (terminal_status, Jsonb(dict(result)), now, job.id, worker_id, now),
        ).fetchone()
        if updated is None:
            return False
        record_worker_dead_letter(terminal_status == "dead")
        parent_job_id = updated[0]
        if job.kind == "camera_look" and terminal_status == "completed":
            apply_nightly_lens_result(connection, job, result, now)
        if parent_job_id is None:
            return True
        if not isinstance(parent_job_id, int):
            raise RuntimeError("Camera sweep parent identifier is invalid")
        parent = connection.execute(
            """UPDATE app.worker_jobs SET pending_children = pending_children - 1,
                      updated_at = %s
               WHERE id = %s AND pending_children > 0
               RETURNING home_id, payload""",
            (now, parent_job_id),
        ).fetchone()
        if parent is None:
            raise RuntimeError("Camera child parent counter underflow or parent missing")
        parent_home, payload = parent
        if not isinstance(parent_home, UUID):
            raise RuntimeError("Camera sweep parent home is invalid")
        deadline = (
            mapping_datetime(cast(dict[str, object], payload), "deadline")
            if isinstance(payload, dict)
            else None
        )
        if deadline is None:
            deadline = now + timedelta(minutes=20)
        remaining = connection.execute(
            "SELECT pending_children FROM app.worker_jobs WHERE id = %s", (parent_job_id,)
        ).fetchone()
        if remaining == (0,):
            enqueue_aggregate_by_parent(connection, parent_job_id, parent_home, now, deadline)
        return True
