"""Shared notification and home-scoped worker job helpers."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection
from services.worker.settings import Settings

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def text_delivery_enabled(settings: Settings) -> bool:
    """Return whether text delivery is enabled for the worker process."""
    return settings.text_enabled


def job_home_id(job: WorkerJob) -> UUID:
    """Require a durable worker job to have a home scope."""
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
    return job.home_id


def enqueue_delivery_retry(
    connection: Connection[tuple[object, ...]],
    *,
    kind: str,
    home_id: UUID,
    payload: Mapping[str, object],
    request_id: str,
    retry_at: datetime | None,
    idempotency_key_prefix: str,
) -> None:
    """Queue one deferred notification using its delivery retry time."""
    if retry_at is None:
        raise RuntimeError("Deferred delivery did not include its retry time")
    enqueue_worker_job(
        connection,
        kind=kind,
        home_id=home_id,
        payload=payload,
        request_id=request_id,
        run_at=retry_at,
        idempotency_key=f"{idempotency_key_prefix}:{retry_at.isoformat()}",
    )
