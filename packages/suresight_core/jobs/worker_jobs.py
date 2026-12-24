"""Transactional enqueue, leases, fencing, retries, and retention for worker jobs."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from random import random
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.jobs.ids import new_ulid, require_ulid
from suresight_core.jobs.job_records import WorkerJob, worker_job_from_row
from suresight_core.jobs.trace_context import parse_traceparent
from suresight_core.telemetry import create_counter, current_request_id, current_traceparent

_INITIAL_LEASE = timedelta(seconds=180)
_RETRY_BASE = timedelta(seconds=5)
_RETRY_MAX = timedelta(hours=1)
_COMPLETED_RETENTION = timedelta(days=30)
_DEAD_RETENTION = timedelta(days=90)
_DEAD_LETTER_COUNT = create_counter("worker_dead_letter_count")


def record_worker_dead_letter(is_dead: bool = True) -> None:
    """Record one terminal worker job failure when it becomes a dead letter."""
    if is_dead:
        _DEAD_LETTER_COUNT.add(1, {"service_name": "worker"})


def enqueue_worker_job(
    connection: Connection[tuple[object, ...]],
    *,
    kind: str,
    payload: Mapping[str, object],
    run_at: datetime,
    request_id: str | None = None,
    traceparent: str | None = None,
    home_id: UUID | None = None,
    idempotency_key: str | None = None,
    parent_job_id: int | None = None,
    max_attempts: int = 3,
    ignore_duplicate_idempotency_key: bool = False,
) -> int:
    """Insert one durable job and return its database id; duplicate keys fail."""
    _require_utc(run_at, "run_at")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least one")
    if ignore_duplicate_idempotency_key and idempotency_key is None:
        raise ValueError("idempotency_key is required when duplicate conflicts are ignored")
    active_request_id = current_request_id()
    if request_id is not None:
        selected_request_id = require_ulid(request_id)
    elif active_request_id is not None:
        selected_request_id = require_ulid(active_request_id)
    else:
        selected_request_id = new_ulid()
    selected_traceparent = traceparent if traceparent is not None else current_traceparent()
    if selected_traceparent is not None:
        parse_traceparent(selected_traceparent)
    insert_sql = """
        INSERT INTO app.worker_jobs (
            home_id, kind, payload, run_at, request_id, idempotency_key,
            parent_job_id, max_attempts, traceparent
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    """
    if ignore_duplicate_idempotency_key:
        insert_sql += " ON CONFLICT (idempotency_key) DO NOTHING"
    insert_sql += " RETURNING id"
    row = connection.execute(
        insert_sql,
        (
            home_id,
            kind,
            Jsonb(dict(payload)),
            run_at,
            selected_request_id,
            idempotency_key,
            parent_job_id,
            max_attempts,
            selected_traceparent,
        ),
    ).fetchone()
    if row is None and ignore_duplicate_idempotency_key and idempotency_key is not None:
        row = connection.execute(
            "SELECT id FROM app.worker_jobs WHERE idempotency_key = %s",
            (idempotency_key,),
        ).fetchone()
    if row is None or not isinstance(row[0], int):
        raise RuntimeError("Postgres did not return the worker job id")
    return row[0]


def claim_worker_job(
    connection: Connection[tuple[object, ...]],
    worker_id: str,
    now: datetime,
    *,
    kind: str | None = None,
    job_id: int | None = None,
) -> WorkerJob | None:
    """Claim a due job or one selected by ID with lease fencing."""
    _require_utc(now, "now")
    if not worker_id:
        raise ValueError("worker_id is required for lease fencing")
    if kind is not None and not kind:
        raise ValueError("kind must be non-empty when supplied")
    if job_id is not None and job_id < 1:
        raise ValueError("job_id must be positive when supplied")
    with connection.transaction():
        connection.execute(
            """
            UPDATE app.worker_jobs
            SET status = 'dead', locked_by = NULL, lease_until = NULL,
                last_error = 'lease expired after max attempts', updated_at = %s
            WHERE status = 'running' AND lease_until <= %s AND attempts >= max_attempts
              AND (%s::text IS NULL OR kind = %s)
              AND (%s::bigint IS NULL OR id = %s)
            """,
            (now, now, kind, kind, job_id, job_id),
        )
        row = connection.execute(
            """
            WITH next_job AS (
                SELECT id
                FROM app.worker_jobs
                WHERE run_at <= %s AND attempts < max_attempts
                  AND (status = 'queued' OR (status = 'running' AND lease_until <= %s))
                  AND (%s::text IS NULL OR kind = %s)
                  AND (%s::bigint IS NULL OR id = %s)
                ORDER BY run_at, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            UPDATE app.worker_jobs AS job
            SET status = 'running', attempts = job.attempts + 1,
                locked_by = %s, lease_until = %s, updated_at = %s
            FROM next_job
            WHERE job.id = next_job.id
            RETURNING jsonb_build_object(
                'id', job.id,
                'home_id', job.home_id,
                'kind', job.kind,
                'payload', job.payload,
                'attempts', job.attempts,
                'max_attempts', job.max_attempts,
                'request_id', job.request_id,
                'parent_job_id', job.parent_job_id,
                'pending_children', job.pending_children,
                'traceparent', job.traceparent
            ) AS worker_job
            """,
            (now, now, kind, kind, job_id, job_id, worker_id, now + _INITIAL_LEASE, now),
        ).fetchone()
    if row is None:
        return None
    worker_job = row[0]
    if not isinstance(worker_job, dict):
        raise RuntimeError("Postgres returned an invalid worker job record")
    return worker_job_from_row(cast(Mapping[str, object], worker_job))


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


def update_worker_job_payload(
    connection: Connection[tuple[object, ...]],
    job_id: int,
    worker_id: str,
    payload: Mapping[str, object],
    now: datetime,
) -> bool:
    """Update a running job's recovery payload while fencing its worker lease."""
    _require_utc(now, "now")
    cursor = connection.execute(
        """
        UPDATE app.worker_jobs
        SET payload = %s, updated_at = %s
        WHERE id = %s AND status = 'running' AND locked_by = %s AND lease_until > %s
        """,
        (Jsonb(dict(payload)), now, job_id, worker_id, now),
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
    status = row[0]
    if not isinstance(status, str):
        raise RuntimeError("Postgres returned an invalid status value")
    record_worker_dead_letter(status == "dead")
    return status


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


def _require_utc(value: datetime, name: str) -> None:
    """Reject naive and non-UTC values used for lease and retention decisions."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be a timezone-aware UTC timestamp")
