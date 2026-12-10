"""Durably retry Ring Appstore integration completion after local linking."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID

from psycopg import connect

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    fail_worker_job,
)
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token

logger = logging.getLogger(__name__)
CompletionAttempt = Literal["completed", "pending"]


def process_ring_integration_completion(
    database_url: str,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
    *,
    job_id: int | None = None,
    observe_refresh_failure: Callable[[], None] | None = None,
) -> CompletionAttempt | None:
    """Claim one durable job, PATCH Ring, and fence the completion or retry."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        job = claim_worker_job(
            connection,
            worker_id,
            now,
            kind="ring_integration_completion",
            job_id=job_id,
        )
    if job is None:
        return None if job_id is None else "pending"
    try:
        link_id = _ring_link_id(job)
        client = RingClient(
            ring_settings,
            link_id,
            lambda requested_id: _provide_ring_auth(
                database_url,
                ring_settings,
                requested_id,
                job.request_id,
                observe_refresh_failure,
            ),
        )
        client.request_json(
            "PATCH",
            "/v1/accounts/me/app-integrations",
            payload={"status": "completed"},
        )
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            if not complete_worker_job(
                connection,
                job.id,
                worker_id,
                {"integration_status": "completed"},
                now,
            ):
                raise RuntimeError("Ring integration completion lease was lost")
        return "completed"
    except Exception:
        logger.exception(
            "worker_ring_integration_completion_failed",
            extra={"job_id": job.id, "event": "worker_ring_integration_completion_failed"},
        )
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            fail_worker_job(
                connection,
                job.id,
                worker_id,
                "ring_integration_completion_failed",
                now,
            )
        return "pending"


def _ring_link_id(job: WorkerJob) -> UUID:
    """Read the persisted Ring link identity from the job payload."""
    payload: Mapping[str, object] = job.payload
    raw_link_id = payload.get("ring_link_id")
    if not isinstance(raw_link_id, str):
        raise ValueError("Ring integration completion job has no link ID")
    try:
        return UUID(raw_link_id)
    except ValueError as error:
        raise ValueError("Ring integration completion job has an invalid link ID") from error


def _provide_ring_auth(
    database_url: str,
    ring_settings: RingSettings,
    link_id: UUID,
    request_id: str,
    observe_refresh_failure: Callable[[], None] | None,
) -> str:
    """Refresh and retrieve one Ring access token through the shared lock path."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return get_ring_token(
            connection,
            link_id,
            ring_settings,
            request_id,
            observe_refresh_failure=observe_refresh_failure,
        )
