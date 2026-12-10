"""Durable worker camera domain behavior."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb
from services.worker.camera_job_queue import (
    enqueue_aggregate_by_parent,
    enqueue_once,
    mapping_datetime,
)


def enqueue_sweep_deadlines(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Enqueue deadline aggregates for sweeps whose child jobs are still pending."""
    rows = connection.execute(
        """SELECT id, home_id, payload FROM app.worker_jobs
           WHERE kind = 'nightly_sweep' AND status = 'completed' AND pending_children > 0"""
    ).fetchall()
    count = 0
    for parent_id, home_id, payload in rows:
        if (
            not isinstance(parent_id, int)
            or not isinstance(home_id, UUID)
            or not isinstance(payload, dict)
        ):
            raise RuntimeError("Postgres returned an invalid sweep deadline row")
        deadline = mapping_datetime(cast(dict[str, object], payload), "deadline")
        if deadline <= now:
            count += enqueue_once(
                connection,
                kind="sweep_aggregate",
                home_id=home_id,
                payload={"parent_job_id": parent_id, "deadline": deadline.isoformat()},
                run_at=now,
                idempotency_key=f"sweep-aggregate:{parent_id}",
            )
    return count


def reconcile_dead_camera_children(
    connection: Connection[tuple[object, ...]], now: datetime
) -> int:
    """Record crashed children and decrement their sweep parents exactly once."""
    count = 0
    with connection.transaction():
        rows = connection.execute(
            """SELECT id, parent_job_id, home_id FROM app.worker_jobs
               WHERE kind = 'camera_look' AND status = 'dead' AND result IS NULL
                 AND parent_job_id IS NOT NULL FOR UPDATE SKIP LOCKED"""
        ).fetchall()
        for child_id, parent_id, home_id in rows:
            if not isinstance(child_id, int) or not isinstance(parent_id, int):
                raise RuntimeError("Postgres returned an invalid dead camera child")
            connection.execute(
                "UPDATE app.worker_jobs SET result = %s, updated_at = %s WHERE id = %s",
                (Jsonb({"status": "dead", "reason": "worker_lease_expired"}), now, child_id),
            )
            parent = connection.execute(
                """UPDATE app.worker_jobs SET pending_children = pending_children - 1,
                          updated_at = %s WHERE id = %s AND pending_children > 0
                   RETURNING payload""",
                (now, parent_id),
            ).fetchone()
            if parent is None:
                raise RuntimeError("Dead camera child parent counter underflow")
            payload = parent[0]
            deadline = mapping_datetime(cast(dict[str, object], payload), "deadline")
            remaining = connection.execute(
                "SELECT pending_children FROM app.worker_jobs WHERE id = %s", (parent_id,)
            ).fetchone()
            if remaining == (0,) and isinstance(home_id, UUID):
                enqueue_aggregate_by_parent(connection, parent_id, home_id, now, deadline)
            count += 1
    return count
