"""Transactional enqueue, leases, fencing, retries, and retention for worker jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from random import random
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid, require_ulid

_INITIAL_LEASE = timedelta(seconds=180)
_HEARTBEAT_INTERVAL = 30
_RETRY_BASE = timedelta(seconds=5)
_RETRY_MAX = timedelta(hours=1)
_COMPLETED_RETENTION = timedelta(days=30)
_DEAD_RETENTION = timedelta(days=90)


@dataclass(frozen=True, slots=True)
class WorkerJob:
    """Fields needed by a worker to process one claimed durable job."""

    id: int
    home_id: UUID | None
    kind: str
    payload: object
    attempts: int
    max_attempts: int
    request_id: str
    parent_job_id: int | None
    pending_children: int


class WorkerLeaseLostError(SureSightError):
    """The worker's lease was fenced by another worker or expired."""

    def __init__(self) -> None:
        """Create a coded conflict for work whose lease is no longer owned."""
        super().__init__("CONFLICT", "The worker job lease is no longer owned")


def enqueue_worker_job(
    connection: Connection[tuple[object, ...]],
    *,
    kind: str,
    payload: Mapping[str, object],
    run_at: datetime,
    request_id: str | None = None,
    home_id: UUID | None = None,
    idempotency_key: str | None = None,
    parent_job_id: int | None = None,
    max_attempts: int = 3,
) -> int:
    """Insert one durable job and return its database id; duplicate keys fail."""
    _require_utc(run_at, "run_at")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least one")
    selected_request_id = require_ulid(request_id) if request_id is not None else new_ulid()
    row = connection.execute(
        """
        INSERT INTO app.worker_jobs (
            home_id, kind, payload, run_at, request_id, idempotency_key,
            parent_job_id, max_attempts
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            home_id,
            kind,
            Jsonb(dict(payload)),
            run_at,
            selected_request_id,
            idempotency_key,
            parent_job_id,
            max_attempts,
        ),
    ).fetchone()
    if row is None or not isinstance(row[0], int):
        raise RuntimeError("Postgres did not return the worker job id")
    return row[0]


def claim_worker_job(
    connection: Connection[tuple[object, ...]],
    worker_id: str,
    now: datetime,
) -> WorkerJob | None:
    """Claim the next due job or reclaim an expired lease with SKIP LOCKED."""
    _require_utc(now, "now")
    if not worker_id:
        raise ValueError("worker_id is required for lease fencing")
    with connection.transaction():
        connection.execute(
            """
            UPDATE app.worker_jobs
            SET status = 'dead', locked_by = NULL, lease_until = NULL,
                last_error = 'lease expired after max attempts', updated_at = %s
            WHERE status = 'running' AND lease_until <= %s AND attempts >= max_attempts
            """,
            (now, now),
        )
        row = connection.execute(
            """
            WITH next_job AS (
                SELECT id
                FROM app.worker_jobs
                WHERE run_at <= %s AND attempts < max_attempts
                  AND (status = 'queued' OR (status = 'running' AND lease_until <= %s))
                ORDER BY run_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE app.worker_jobs AS job
            SET status = 'running', attempts = job.attempts + 1,
                locked_by = %s, lease_until = %s, updated_at = %s
            FROM next_job
            WHERE job.id = next_job.id
            RETURNING job.id, job.home_id, job.kind, job.payload, job.attempts,
                      job.max_attempts, job.request_id, job.parent_job_id,
                      job.pending_children
            """,
            (now, now, worker_id, now + _INITIAL_LEASE, now),
        ).fetchone()
    if row is None:
        return None
    return WorkerJob(
        id=_required_int(row[0], "id"),
        home_id=_optional_uuid(row[1], "home_id"),
        kind=_required_str(row[2], "kind"),
        payload=row[3],
        attempts=_required_int(row[4], "attempts"),
        max_attempts=_required_int(row[5], "max_attempts"),
        request_id=_required_str(row[6], "request_id"),
        parent_job_id=_optional_int(row[7], "parent_job_id"),
        pending_children=_required_int(row[8], "pending_children"),
    )


def heartbeat_worker_job(
    connection: Connection[tuple[object, ...]],
    job_id: int,
    worker_id: str,
    now: datetime,
) -> bool:
    """Extend a running job's lease by 180 seconds if this worker still owns it."""
    _require_utc(now, "now")
    cursor = connection.execute(
        """
        UPDATE app.worker_jobs
        SET lease_until = %s, updated_at = %s
        WHERE id = %s AND status = 'running' AND locked_by = %s AND lease_until > %s
        """,
        (now + _INITIAL_LEASE, now, job_id, worker_id, now),
    )
    return cursor.rowcount == 1


def complete_worker_job(
    connection: Connection[tuple[object, ...]],
    job_id: int,
    worker_id: str,
    result: Mapping[str, object],
    now: datetime,
) -> bool:
    """Complete a job only while the caller holds its unexpired fencing lease."""
    _require_utc(now, "now")
    cursor = connection.execute(
        """
        UPDATE app.worker_jobs
        SET status = 'completed', result = %s, locked_by = NULL, lease_until = NULL,
            updated_at = %s
        WHERE id = %s AND status = 'running' AND locked_by = %s AND lease_until > %s
        """,
        (Jsonb(dict(result)), now, job_id, worker_id, now),
    )
    return cursor.rowcount == 1


def fail_worker_job(
    connection: Connection[tuple[object, ...]],
    job_id: int,
    worker_id: str,
    error_code: str,
    now: datetime,
    *,
    jitter: Callable[[], float] = random,
) -> str | None:
    """Fence a failure update and return queued or dead, or None if the lease was lost."""
    _require_utc(now, "now")
    if not error_code:
        raise ValueError("error_code is required to record a job failure")
    jitter_fraction = jitter()
    if not 0 <= jitter_fraction <= 1:
        raise ValueError("retry jitter source must return a value between zero and one")
    row = connection.execute(
        """
        UPDATE app.worker_jobs
        SET status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'queued' END,
            run_at = CASE
                WHEN attempts >= max_attempts THEN run_at
                ELSE %s + LEAST(%s * power(2, attempts - 1) * %s, %s)
            END,
            locked_by = NULL, lease_until = NULL, last_error = %s, updated_at = %s
        WHERE id = %s AND status = 'running' AND locked_by = %s AND lease_until > %s
        RETURNING status
        """,
        (
            now,
            _RETRY_BASE,
            0.5 + jitter_fraction,
            _RETRY_MAX,
            error_code,
            now,
            job_id,
            worker_id,
            now,
        ),
    ).fetchone()
    if row is None:
        return None
    return _required_str(row[0], "status")


def prune_worker_jobs(
    connection: Connection[tuple[object, ...]],
    now: datetime,
) -> int:
    """Delete expired completed/skipped/dead jobs from leaves toward their parents."""
    _require_utc(now, "now")
    removed = 0
    with connection.transaction():
        while True:
            cursor = connection.execute(
                """
                DELETE FROM app.worker_jobs AS job
                WHERE (
                    (job.status IN ('completed', 'skipped') AND job.updated_at < %s)
                    OR (job.status = 'dead' AND job.updated_at < %s)
                )
                AND NOT EXISTS (
                    SELECT 1 FROM app.worker_jobs AS child
                    WHERE child.parent_job_id = job.id
                )
                """,
                (now - _COMPLETED_RETENTION, now - _DEAD_RETENTION),
            )
            removed += cursor.rowcount
            if cursor.rowcount == 0:
                return removed


async def run_with_heartbeat[T](
    operation: Callable[[], Awaitable[T]],
    heartbeat: Callable[[], bool],
    semaphore: asyncio.Semaphore,
) -> T:
    """Run bounded async work while renewing its lease every 30 seconds."""
    finished = asyncio.Event()

    async def maintain_lease() -> None:
        while not finished.is_set():
            try:
                await asyncio.wait_for(finished.wait(), timeout=_HEARTBEAT_INTERVAL)
            except TimeoutError:
                if not heartbeat():
                    raise WorkerLeaseLostError() from None

    async def run_operation() -> T:
        return await operation()

    async with semaphore:
        heartbeat_task = asyncio.create_task(maintain_lease())
        operation_task = asyncio.create_task(run_operation())
        try:
            done, _ = await asyncio.wait(
                {heartbeat_task, operation_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat_task in done:
                await heartbeat_task
            return await operation_task
        finally:
            finished.set()
            heartbeat_task.cancel()
            operation_task.cancel() if not operation_task.done() else None
            await asyncio.gather(heartbeat_task, operation_task, return_exceptions=True)


def _require_utc(value: datetime, name: str) -> None:
    """Reject naive and non-UTC values used for lease and retention decisions."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be a timezone-aware UTC timestamp")


def _required_int(value: object, field_name: str) -> int:
    """Require an integer returned by Postgres."""
    if not isinstance(value, int):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value


def _optional_int(value: object, field_name: str) -> int | None:
    """Require an optional integer returned by Postgres."""
    if value is None:
        return None
    return _required_int(value, field_name)


def _required_str(value: object, field_name: str) -> str:
    """Require a string returned by Postgres."""
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value


def _optional_uuid(value: object, field_name: str) -> UUID | None:
    """Require an optional UUID returned by Postgres."""
    if value is None:
        return None
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value
