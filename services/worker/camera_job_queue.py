"""Durable worker camera domain behavior."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.telemetry import current_traceparent


def enqueue_once(
    connection: Connection[tuple[object, ...]],
    *,
    kind: str,
    home_id: UUID,
    payload: Mapping[str, object],
    run_at: datetime,
    idempotency_key: str,
) -> int:
    row = connection.execute(
        """INSERT INTO app.worker_jobs
             (kind, home_id, payload, run_at, idempotency_key, request_id, traceparent)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
        (
            kind,
            home_id,
            Jsonb(dict(payload)),
            run_at,
            idempotency_key,
            new_ulid(),
            current_traceparent(),
        ),
    ).fetchone()
    return 1 if row is not None else 0


def enqueue_child_once(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    parent_job_id: int,
    request_id: str,
    device_id: UUID,
    run_at: datetime,
    idempotency_key: str,
    payload: Mapping[str, object],
) -> int | None:
    row = connection.execute(
        """INSERT INTO app.worker_jobs
             (kind, home_id, payload, run_at, parent_job_id, idempotency_key,
              request_id, traceparent)
           VALUES ('camera_look', %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
        (
            home_id,
            Jsonb(dict(payload)),
            run_at,
            parent_job_id,
            idempotency_key,
            request_id,
            current_traceparent(),
        ),
    ).fetchone()
    return row[0] if row is not None and isinstance(row[0], int) else None


def enqueue_aggregate(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    sweep_date: date,
    deadline: datetime,
) -> None:
    if job.home_id is None:
        raise ValueError("Nightly sweep job has no home")
    enqueue_once(
        connection,
        kind="sweep_aggregate",
        home_id=job.home_id,
        payload={
            "parent_job_id": job.id,
            "deadline": deadline.isoformat(),
            "sweep_date": sweep_date.isoformat(),
        },
        run_at=now,
        idempotency_key=f"sweep-aggregate:{job.id}",
    )


def enqueue_aggregate_by_parent(
    connection: Connection[tuple[object, ...]],
    parent_job_id: int,
    home_id: object,
    now: datetime,
    deadline: datetime,
) -> None:
    if not isinstance(home_id, UUID):
        raise RuntimeError("Sweep parent home is invalid")
    enqueue_once(
        connection,
        kind="sweep_aggregate",
        home_id=home_id,
        payload={"parent_job_id": parent_job_id, "deadline": deadline.isoformat()},
        run_at=now,
        idempotency_key=f"sweep-aggregate:{parent_job_id}",
    )


def payload_datetime(payload: Mapping[str, object], key: str) -> datetime:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"Worker payload is missing {key}")
    result = datetime.fromisoformat(value)
    require_utc(result)
    return result


def mapping_datetime(value: object, key: str) -> datetime:
    if not isinstance(value, Mapping):
        raise ValueError("Worker job payload is not a mapping")
    return payload_datetime(cast(Mapping[str, object], value), key)


def require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC timestamp")
