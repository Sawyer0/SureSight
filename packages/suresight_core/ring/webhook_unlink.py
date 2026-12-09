"""Apply Ring account unlink teardown inside the worker's transaction."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import complete_worker_job
from suresight_core.ring.sessions import terminate_ring_media_sessions
from suresight_core.ring.webhook_events import (
    RingWebhookEvent,
    mark_ring_webhook_event_processed,
    ring_webhook_event_id,
)

_CAMERA_JOB_KINDS = (
    "camera_look",
    "watch",
    "nightly_sweep",
    "sweep_aggregate",
    "storm_check",
    "ring_integration_completion",
)


def unlink_ring_account(
    connection: Connection[tuple[object, ...]],
    worker_id: str,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
) -> Mapping[str, object]:
    """Revoke links and dependent media work; caller owns transaction."""
    if event.ring_account_id is None:
        raise ValueError("Ring unlink event is missing its account ID")
    links = connection.execute(
        """
        SELECT id, home_id FROM app.ring_links
        WHERE ring_account_id = %s AND status <> 'unlinked'
        ORDER BY id FOR UPDATE
        """,
        (event.ring_account_id,),
    ).fetchall()
    terminated_sessions = 0
    canceled_jobs = 0
    for link_id, home_id in links:
        if not isinstance(link_id, UUID) or not isinstance(home_id, UUID):
            raise RuntimeError("Postgres returned invalid Ring link metadata")
        connection.execute(
            """
            UPDATE app.ring_links
            SET status = 'unlinked', access_token_enc = NULL,
                refresh_token_enc = NULL, updated_at = %s
            WHERE id = %s
            """,
            (now, link_id),
        )
        terminated_sessions += terminate_ring_media_sessions(connection, link_id, now)
        canceled = connection.execute(
            """
            UPDATE app.worker_jobs
            SET status = 'skipped', locked_by = NULL, lease_until = NULL,
                last_error = 'ring_app_unlinked', updated_at = %s
            WHERE home_id = %s AND kind = ANY(%s)
              AND status IN ('queued', 'running')
            """,
            (now, home_id, list(_CAMERA_JOB_KINDS)),
        )
        canceled_jobs += canceled.rowcount
        connection.execute(
            """
            UPDATE app.watches SET status = 'canceled', updated_at = %s
            WHERE home_id = %s AND status IN ('active', 'paused')
            """,
            (now, home_id),
        )
    result: Mapping[str, object] = {
        "unlinked_count": len(links),
        "sessions_terminated": terminated_sessions,
    }
    if not complete_worker_job(connection, job.id, worker_id, result, now):
        raise RuntimeError("Ring unlink job lease was lost")
    mark_ring_webhook_event_processed(connection, ring_webhook_event_id(job.payload), now)
    return {
        **result,
        "jobs_canceled": canceled_jobs,
    }
