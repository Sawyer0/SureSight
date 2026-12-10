"""Persist durable Ring webhook follow-up completion and auth lookups."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID

from psycopg import connect

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import complete_worker_job
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token
from suresight_core.ring.webhook_events import mark_ring_webhook_event_processed


def complete_webhook_job(
    database_url: str,
    job: WorkerJob,
    worker_id: str,
    result: Mapping[str, object],
    now: datetime,
    event_id: UUID,
) -> None:
    """Complete a webhook job and inbox event under the same lease fence."""
    with (
        connect(database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        if not complete_worker_job(connection, job.id, worker_id, result, now):
            raise RuntimeError("Ring webhook follow-up job lease was lost")
        mark_ring_webhook_event_processed(connection, event_id, now)


def provide_ring_auth(
    database_url: str,
    ring_settings: RingSettings,
    link_id: UUID,
    request_id: str,
    observe_refresh_failure: Callable[[], None] | None,
) -> str:
    """Retrieve a Ring token through the serialized refresh path."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return get_ring_token(
            connection,
            link_id,
            ring_settings,
            request_id,
            observe_refresh_failure=observe_refresh_failure,
        )
