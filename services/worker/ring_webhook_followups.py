"""Process durable Ring webhook follow-ups outside the API request path."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import cast
from urllib.parse import quote
from uuid import UUID

from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict
from services.worker.settings import Settings

from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    fail_worker_job,
)
from suresight_core.ring.client import RingClient
from suresight_core.ring.sessions import terminate_ring_media_sessions
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import RingLinkBrokenError, get_ring_token

logger = logging.getLogger(__name__)
_DEVICE_STATUS_EVENTS = frozenset({"device_online", "device_offline"})
_CAMERA_JOB_KINDS = ("camera_look", "watch", "nightly_sweep", "storm_check")


class _StatusAttributes(BaseModel):
    """Online state returned by Ring for one camera."""

    model_config = ConfigDict(strict=True, extra="ignore")

    online: bool


class _StatusData(BaseModel):
    """Validated Ring camera status resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: str
    attributes: _StatusAttributes


class _StatusResponse(BaseModel):
    """JSON:API response containing current Ring camera status."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: _StatusData


class RingWebhookEvent(BaseModel):
    """Minimal durable event fields needed for worker dispatch."""

    model_config = ConfigDict(strict=True, extra="ignore")

    event_type: str
    ring_account_id: str | None
    payload: dict[str, object]


async def run_ring_webhook_followup_loop(
    settings: Settings,
    ring_settings: RingSettings,
    *,
    stop: asyncio.Event,
    clock: Callable[[], datetime] | None = None,
) -> None:
    """Poll leased Ring webhook jobs until worker shutdown."""
    while not stop.is_set():
        now = datetime.now(UTC) if clock is None else clock()
        try:
            processed = await asyncio.to_thread(
                process_one_ring_webhook_followup,
                settings,
                ring_settings,
                settings.worker_id,
                now,
            )
            if processed:
                continue
        except Exception:
            logger.exception("worker_ring_webhook_poll_failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.ring_webhook_poll_interval_seconds)
        except TimeoutError:
            continue


def process_one_ring_webhook_followup(
    settings: Settings,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
) -> bool:
    """Claim and process one `ring_webhook_followup` job with lease fencing."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        job = claim_worker_job(connection, worker_id, now, kind="ring_webhook_followup")
    if job is None:
        return False

    try:
        result, completed = _process_event(settings, ring_settings, worker_id, job, now)
        if not completed:
            _complete_job(settings, job, worker_id, result, now)
    except RingLinkBrokenError:
        _complete_job(settings, job, worker_id, {"link_broken": True}, now)
    except Exception:
        logger.exception(
            "worker_ring_webhook_followup_failed",
            extra={"job_id": job.id, "event": "worker_ring_webhook_followup_failed"},
        )
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            fail_worker_job(
                connection,
                job.id,
                worker_id,
                "ring_webhook_followup_failed",
                datetime.now(UTC),
            )
    return True


def _process_event(
    settings: Settings,
    ring_settings: RingSettings,
    worker_id: str,
    job: WorkerJob,
    now: datetime,
) -> tuple[dict[str, object], bool]:
    event_id = _event_id(job.payload)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        event = _load_event(connection, event_id)
    if event.event_type == "app_integration_removed":
        return _unlink_account(settings, worker_id, job, event, now), True
    if event.event_type in _DEVICE_STATUS_EVENTS:
        return _refresh_device_status(settings, ring_settings, job, event, now), False
    return {"ignored": True, "event_type": event.event_type}, False


def _refresh_device_status(
    settings: Settings,
    ring_settings: RingSettings,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
) -> dict[str, object]:
    if event.ring_account_id is None:
        raise ValueError("Ring device event is missing its account ID")
    source = _event_source(event.payload)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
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
        lambda requested_id: _get_access_token(
            settings, ring_settings, requested_id, job.request_id
        ),
    )
    response = client.request_json("GET", f"/v1/devices/{quote(source, safe='')}/status")
    online = _StatusResponse.model_validate(response).data.attributes.online
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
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


def _unlink_account(
    settings: Settings,
    worker_id: str,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
) -> dict[str, object]:
    if event.ring_account_id is None:
        raise ValueError("Ring unlink event is missing its account ID")
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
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
                    WHERE home_id = %s AND status = 'active'
                    """,
                (now, home_id),
            )
        if not complete_worker_job(
            connection,
            job.id,
            worker_id,
            {"unlinked_count": len(links), "sessions_terminated": terminated_sessions},
            now,
        ):
            raise RuntimeError("Ring unlink job lease was lost")
    return {
        "unlinked_count": len(links),
        "sessions_terminated": terminated_sessions,
        "jobs_canceled": canceled_jobs,
    }


def _complete_job(
    settings: Settings,
    job: WorkerJob,
    worker_id: str,
    result: Mapping[str, object],
    now: datetime,
) -> None:
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        if not complete_worker_job(connection, job.id, worker_id, result, now):
            raise RuntimeError("Ring webhook follow-up job lease was lost")


def _get_access_token(
    settings: Settings,
    ring_settings: RingSettings,
    link_id: UUID,
    request_id: str,
) -> str:
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return get_ring_token(connection, link_id, ring_settings, request_id)


def _load_event(connection: Connection[tuple[object, ...]], event_id: UUID) -> RingWebhookEvent:
    row = connection.execute(
        """
        SELECT event_type, ring_account_id, payload
        FROM app.ring_webhook_events WHERE id = %s
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        raise ValueError("Ring webhook event referenced by the job is missing")
    return RingWebhookEvent.model_validate(
        {"event_type": row[0], "ring_account_id": row[1], "payload": row[2]}
    )


def _event_id(value: object) -> UUID:
    if not isinstance(value, dict):
        raise ValueError("Ring webhook job payload must be an object")
    raw_id = cast(dict[str, object], value).get("event_id")
    if not isinstance(raw_id, str):
        raise ValueError("Ring webhook job is missing its event ID")
    try:
        return UUID(raw_id)
    except ValueError as error:
        raise ValueError("Ring webhook job has an invalid event ID") from error


def _event_source(payload: Mapping[str, object]) -> str:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("Ring device event is missing data")
    attributes = cast(dict[str, object], data).get("attributes")
    if not isinstance(attributes, dict):
        raise ValueError("Ring device event is missing attributes")
    source = cast(dict[str, object], attributes).get("source")
    if not isinstance(source, str) or not source:
        raise ValueError("Ring device event is missing its source device ID")
    return source
