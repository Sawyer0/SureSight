"""Claim and apply durable Ring webhook follow-up jobs."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from urllib.parse import quote
from uuid import UUID

from psycopg import connect

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    fail_worker_job,
)
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import RingStatusResponse
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import RingLinkBrokenError
from suresight_core.ring.tokens import get_ring_token as retrieve_ring_access
from suresight_core.ring.webhook_events import (
    RingWebhookEvent,
    load_ring_webhook_event,
    mark_ring_webhook_event_processed,
    ring_webhook_event_id,
    ring_webhook_event_source,
)
from suresight_core.ring.webhook_unlink import unlink_ring_account

logger = logging.getLogger(__name__)
_DEVICE_STATUS_EVENTS = frozenset({"device_online", "device_offline"})


def process_one_ring_webhook_followup(
    database_url: str,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
) -> bool:
    """Claim and process one Ring webhook job with lease fencing."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        job = claim_worker_job(connection, worker_id, now, kind="ring_webhook_followup")
    if job is None:
        return False
    try:
        event_id = ring_webhook_event_id(job.payload)
        result = _dispatch(database_url, ring_settings, worker_id, job, event_id, now)
        if result is not None:
            _complete_job(database_url, job, worker_id, result, now, event_id)
    except RingLinkBrokenError:
        event_id = ring_webhook_event_id(job.payload)
        _complete_job(database_url, job, worker_id, {"link_broken": True}, now, event_id)
    except Exception:
        logger.exception(
            "worker_ring_webhook_followup_failed",
            extra={"job_id": job.id, "event": "worker_ring_webhook_followup_failed"},
        )
        with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
            fail_worker_job(connection, job.id, worker_id, "ring_webhook_followup_failed", now)
    return True


def _dispatch(
    database_url: str,
    ring_settings: RingSettings,
    worker_id: str,
    job: WorkerJob,
    event_id: UUID,
    now: datetime,
) -> Mapping[str, object] | None:
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        event = load_ring_webhook_event(connection, event_id)
    if event.event_type == "app_integration_removed":
        with (
            connect(database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            unlink_ring_account(connection, worker_id, job, event, now)
        return None
    if event.event_type in _DEVICE_STATUS_EVENTS:
        return _refresh_device_status(database_url, ring_settings, job, event, now)
    return {"ignored": True, "event_type": event.event_type}


def _refresh_device_status(
    database_url: str,
    ring_settings: RingSettings,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
) -> Mapping[str, object]:
    if event.ring_account_id is None:
        raise ValueError("Ring device event is missing its account ID")
    source = ring_webhook_event_source(event.payload)
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        link_row = connection.execute(
            """
            SELECT id, home_id FROM app.ring_links
            WHERE ring_account_id = %s AND status = 'active'
            ORDER BY id LIMIT 1
            """,
            (event.ring_account_id,),
        ).fetchone()
    if link_row is None:
        return {"ignored": True, "reason": "active_link_not_found"}
    link_id, home_id = link_row
    if not isinstance(link_id, UUID) or not isinstance(home_id, UUID):
        raise RuntimeError("Postgres returned invalid Ring link metadata")
    client = RingClient(
        ring_settings,
        link_id,
        lambda requested_id: _provide_ring_auth(
            database_url, ring_settings, requested_id, job.request_id
        ),
    )
    response = client.request_json("GET", f"/v1/devices/{quote(source, safe='')}/status")
    online = RingStatusResponse.model_validate(response).data.attributes.online is True
    with (
        connect(database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        current_link = connection.execute(
            "SELECT status FROM app.ring_links WHERE id = %s FOR UPDATE", (link_id,)
        ).fetchone()
        if current_link != ("active",):
            return {"ignored": True, "reason": "link_no_longer_active"}
        updated = connection.execute(
            """
            UPDATE app.devices
            SET is_online = %s,
                last_seen_at = CASE WHEN %s THEN %s ELSE last_seen_at END,
                updated_at = %s
            WHERE home_id = %s AND ring_device_id = %s
            """,
            (online, online, now, now, home_id, source),
        )
    return {"device_updated": updated.rowcount == 1, "online": online}


def _complete_job(
    database_url: str,
    job: WorkerJob,
    worker_id: str,
    result: Mapping[str, object],
    now: datetime,
    event_id: UUID,
) -> None:
    with (
        connect(database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        if not complete_worker_job(connection, job.id, worker_id, result, now):
            raise RuntimeError("Ring webhook follow-up job lease was lost")
        mark_ring_webhook_event_processed(connection, event_id, now)


def _provide_ring_auth(
    database_url: str,
    ring_settings: RingSettings,
    link_id: UUID,
    request_id: str,
) -> str:
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return retrieve_ring_access(connection, link_id, ring_settings, request_id)
