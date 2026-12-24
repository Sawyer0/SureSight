"""Claim and apply durable Ring webhook follow-up jobs."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import cast
from urllib.parse import quote
from uuid import UUID

from opentelemetry import trace
from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from suresight_core.alexa.camera_health import refresh_camera_watching
from suresight_core.billing.coverage import cache_subscription_coverage
from suresight_core.billing.subscriptions import fetch_ring_subscriptions
from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    fail_worker_job,
)
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import (
    RingStatusResponse,
    discover_camera_candidates,
)
from suresight_core.ring.home_activity import (
    KNOWN_RING_MOTION_SUBTYPES,
    project_ring_home_activity_event,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import RingLinkBrokenError
from suresight_core.ring.webhook_events import (
    RingWebhookEvent,
    load_ring_webhook_event,
    ring_provider_timestamp_text,
    ring_webhook_event_id,
    ring_webhook_event_source,
    ring_webhook_event_source_time,
)
from suresight_core.ring.webhook_followup_storage import complete_webhook_job, provide_ring_auth
from suresight_core.ring.webhook_unlink import unlink_ring_account
from suresight_core.telemetry import current_traceparent, record_redacted_exception, worker_job_span

logger = logging.getLogger(__name__)
_DEVICE_STATUS_EVENTS = frozenset({"device_online", "device_offline"})
_DEVICE_INVENTORY_EVENTS = frozenset({"device_added", "device_removed"})
_MOTION_EVENTS = frozenset({"motion_detected"})
_MOTION_ENDED_EVENTS = frozenset({"motion_ended"})
_DOORBELL_EVENTS = frozenset({"button_press"})
_SUBSCRIPTION_EVENTS = frozenset({"subscription_activated", "subscription_deactivated"})
_KNOWN_EVENT_TYPES = (
    _DEVICE_STATUS_EVENTS
    | _DEVICE_INVENTORY_EVENTS
    | _MOTION_EVENTS
    | _MOTION_ENDED_EVENTS
    | _DOORBELL_EVENTS
    | _SUBSCRIPTION_EVENTS
    | frozenset({"app_integration_added", "app_integration_removed"})
)
_KNOWN_MOTION_SUBTYPES = frozenset(KNOWN_RING_MOTION_SUBTYPES)


def process_one_ring_webhook_followup(
    database_url: str,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
    observe_webhook_age: Callable[[float], None] | None = None,
    observe_refresh_failure: Callable[[], None] | None = None,
    observe_unknown_subtype: Callable[[], None] | None = None,
) -> bool:
    """Claim and process one Ring webhook job with lease fencing."""
    with connect_worker_database(database_url) as connection:
        job = claim_worker_job(connection, worker_id, now, kind="ring_webhook_followup")
    if job is None:
        return False
    with worker_job_span(
        job.request_id,
        job.traceparent,
        delayed=False,
        operation="worker.ring_webhook_followup",
        job_kind=job.kind,
    ) as job_span:
        try:
            event_id = ring_webhook_event_id(job.payload)
            result = _dispatch(
                database_url,
                ring_settings,
                worker_id,
                job,
                event_id,
                now,
                observe_webhook_age,
                observe_refresh_failure,
                observe_unknown_subtype,
            )
            if result is not None:
                complete_webhook_job(database_url, job, worker_id, result, now, event_id)
        except RingLinkBrokenError:
            event_id = ring_webhook_event_id(job.payload)
            complete_webhook_job(database_url, job, worker_id, {"link_broken": True}, now, event_id)
        except Exception as error:
            record_redacted_exception(job_span, error)
            job_span.set_status(trace.Status(trace.StatusCode.ERROR))
            logger.exception(
                "worker_ring_webhook_followup_failed",
                extra={"job_id": job.id, "event": "worker_ring_webhook_followup_failed"},
            )
            if isinstance(error, RuntimeError):
                raise
            with connect_worker_database(database_url) as connection:
                error_code = (
                    error.code
                    if isinstance(error, SureSightError)
                    else "ring_webhook_followup_failed"
                )
                fail_worker_job(connection, job.id, worker_id, error_code, now)
    return True


def _dispatch(
    database_url: str,
    ring_settings: RingSettings,
    worker_id: str,
    job: WorkerJob,
    event_id: UUID,
    now: datetime,
    observe_webhook_age: Callable[[float], None] | None,
    observe_refresh_failure: Callable[[], None] | None,
    observe_unknown_subtype: Callable[[], None] | None,
) -> Mapping[str, object] | None:
    with connect_worker_database(database_url) as connection:
        event = load_ring_webhook_event(connection, event_id)
        with connection.transaction():
            project_ring_home_activity_event(connection, event_id, event)
    if event.event_type not in _KNOWN_EVENT_TYPES:
        logger.warning(
            "worker_ring_webhook_unknown_event_type",
            extra={
                "event": "worker_ring_webhook_unknown_event_type",
                "event_type": event.event_type,
            },
        )
    observe_unknown_motion_subtype(event, observe_unknown_subtype)
    if observe_webhook_age is not None:
        age_seconds = (now - event.received_at).total_seconds()
        if age_seconds < 0:
            raise ValueError("Ring webhook received_at cannot be later than processing time")
        observe_webhook_age(age_seconds)
    if event.event_type == "app_integration_removed":
        _process_integration_removed(database_url, worker_id, job, event, now)
        return None
    simple_event_result = _simple_event_result(event.event_type)
    if simple_event_result is not None:
        return simple_event_result
    if event.event_type in _MOTION_EVENTS:
        return _enqueue_motion_watch_looks(database_url, job, event, event_id, now)
    if event.event_type in _MOTION_ENDED_EVENTS:
        return _enqueue_package_followup_pair(database_url, job, event, event_id, now)
    if event.event_type in _SUBSCRIPTION_EVENTS:
        return _reconcile_subscriptions(
            database_url,
            ring_settings,
            job,
            event,
            now,
            observe_refresh_failure,
        )
    if event.event_type in (_DEVICE_STATUS_EVENTS | _DEVICE_INVENTORY_EVENTS):
        return _refresh_device_event(
            database_url,
            ring_settings,
            job,
            event,
            now,
            observe_refresh_failure,
        )
    return {"ignored": True, "event_type": event.event_type}


def _simple_event_result(event_type: str) -> Mapping[str, object] | None:
    """Record supported lifecycle and doorbell events with no further work."""
    if event_type == "app_integration_added":
        logger.info(
            "worker_ring_webhook_integration_added_recorded",
            extra={"event": "worker_ring_webhook_integration_added_recorded"},
        )
        return {"integration_added": True}
    if event_type in _DOORBELL_EVENTS:
        logger.info(
            "worker_ring_webhook_doorbell_event_recorded",
            extra={
                "event": "worker_ring_webhook_doorbell_event_recorded",
                "event_type": event_type,
            },
        )
        return {"doorbell_event_recorded": True, "event_type": event_type}
    return None


def _process_integration_removed(
    database_url: str,
    worker_id: str,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
) -> None:
    """Apply Ring unlink teardown in its database transaction."""
    with connect_worker_database(database_url) as connection, connection.transaction():
        unlink_ring_account(connection, worker_id, job, event, now)


def observe_unknown_motion_subtype(
    event: RingWebhookEvent,
    observe_unknown_subtype: Callable[[], None] | None,
) -> None:
    """Log exact unknown labels and increment only the bounded aggregate metric."""
    if event.event_type not in _MOTION_EVENTS:
        return
    event_subtype = _ring_motion_subtype(event.payload)
    if event_subtype is None or event_subtype in _KNOWN_MOTION_SUBTYPES:
        return
    if observe_unknown_subtype is not None:
        observe_unknown_subtype()
    logger.warning(
        "worker_ring_webhook_unknown_subtype",
        extra={
            "event": "worker_ring_webhook_unknown_subtype",
            "event_type": event.event_type,
            "event_subtype": event_subtype,
        },
    )


def _reconcile_subscriptions(
    database_url: str,
    ring_settings: RingSettings,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
    observe_refresh_failure: Callable[[], None] | None,
) -> Mapping[str, object]:
    """Use a subscription webhook as a trigger for authoritative API read-back."""
    if event.ring_account_id is None:
        raise ValueError("Ring subscription event is missing its account ID")
    with connect_worker_database(database_url) as connection:
        links = connection.execute(
            """SELECT id, home_id, ring_location_id FROM app.ring_links
               WHERE ring_account_id = %s AND status = 'active' ORDER BY id""",
            (event.ring_account_id,),
        ).fetchall()
    reconciled = 0
    for link_id, home_id, location_id in links:
        if not isinstance(link_id, UUID) or not isinstance(home_id, UUID):
            raise RuntimeError("Postgres returned invalid Ring billing link metadata")
        if not isinstance(location_id, str) or not location_id:
            raise RuntimeError("Postgres returned an invalid Ring billing location")
        client = RingClient(
            ring_settings,
            link_id,
            lambda requested_id: provide_ring_auth(
                database_url,
                ring_settings,
                requested_id,
                job.request_id,
                observe_refresh_failure,
            ),
        )
        snapshot = fetch_ring_subscriptions(client)
        status = snapshot.home_status_for_location(location_id)
        with (
            connect_worker_database(database_url) as connection,
            connection.transaction(),
        ):
            link = connection.execute(
                "SELECT status, home_id, ring_location_id FROM app.ring_links "
                "WHERE id = %s FOR UPDATE",
                (link_id,),
            ).fetchone()
            if link != ("active", home_id, location_id):
                continue
            devices = connection.execute(
                """SELECT id, ring_device_id FROM app.devices
                   WHERE home_id = %s AND is_camera IS TRUE ORDER BY id""",
                (home_id,),
            ).fetchall()
            parsed_devices: list[tuple[UUID, str]] = []
            for device_id, ring_device_id in devices:
                if not isinstance(device_id, UUID) or not isinstance(ring_device_id, str):
                    raise RuntimeError("Postgres returned invalid Ring device coverage identity")
                parsed_devices.append((device_id, ring_device_id))
            cache_subscription_coverage(
                connection,
                home_id,
                location_id,
                tuple(parsed_devices),
                snapshot,
                ring_webhook_event_source_time(event),
                now,
            )
            connection.execute(
                "UPDATE app.homes SET subscription_status = %s, updated_at = %s WHERE id = %s",
                (status, now, home_id),
            )
            reconciled += 1
    return {"subscriptions_reconciled": reconciled}


def _enqueue_motion_watch_looks(
    database_url: str,
    job: WorkerJob,
    event: RingWebhookEvent,
    event_id: UUID,
    now: datetime,
) -> Mapping[str, object]:
    """Enqueue one early look for every active watch on a motion source camera."""
    if event.ring_account_id is None:
        return {"ignored": True, "reason": "ring_account_missing"}
    source = ring_webhook_event_source(event.payload)
    with connect_worker_database(database_url) as connection:
        home_row = connection.execute(
            """SELECT home_id FROM app.ring_links
               WHERE ring_account_id = %s AND status = 'active' ORDER BY id LIMIT 1""",
            (event.ring_account_id,),
        ).fetchone()
        if home_row is None or not isinstance(home_row[0], UUID):
            return {"ignored": True, "reason": "active_link_not_found"}
        home_id = home_row[0]
        watches = connection.execute(
            """SELECT watch.id, watch.device_id
               FROM app.watches AS watch
               JOIN app.devices AS device ON device.id = watch.device_id
               JOIN app.ring_device_coverage AS coverage
                 ON coverage.device_id = device.id AND coverage.home_id = device.home_id
                AND coverage.coverage_status IN ('active', 'trialing')
                AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
                AND coverage.refreshed_at <= %s
               WHERE watch.home_id = %s AND device.ring_device_id = %s
                 AND device.is_camera IS TRUE
                 AND watch.status = 'active' AND watch.expires_at > %s
               ORDER BY watch.id""",
            (now, now, home_id, source, now),
        ).fetchall()
        inserted = 0
        for watch_id, device_id in watches:
            if not isinstance(watch_id, UUID) or not isinstance(device_id, UUID):
                raise RuntimeError("Postgres returned invalid motion watch identifiers")
            cursor = connection.execute(
                """INSERT INTO app.worker_jobs
                   (kind, home_id, payload, run_at, idempotency_key, request_id, traceparent)
                   VALUES ('watch', %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (idempotency_key) DO NOTHING""",
                (
                    home_id,
                    Jsonb(
                        {
                            "watch_id": str(watch_id),
                            "device_id": str(device_id),
                            "trigger": "motion",
                            "event_id": str(event_id),
                            "event_type": event.event_type,
                            "event_subtype": _ring_motion_subtype(event.payload),
                            "provider_timestamp": _ring_provider_timestamp(event.payload),
                        }
                    ),
                    now,
                    f"motion:{event_id}:{watch_id}",
                    job.request_id,
                    current_traceparent(),
                ),
            )
            inserted += cursor.rowcount
        package_cameras = connection.execute(
            """SELECT device.id FROM app.devices AS device
               JOIN app.ring_device_coverage AS coverage
                 ON coverage.device_id = device.id AND coverage.home_id = device.home_id
                AND coverage.coverage_status IN ('active', 'trialing')
                AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
                AND coverage.refreshed_at <= %s
               WHERE device.home_id = %s AND device.ring_device_id = %s
                 AND device.is_camera IS TRUE
                 AND device.package_watch_enabled IS TRUE ORDER BY device.id""",
            (now, now, home_id, source),
        ).fetchall()
        package_inserted = 0
        event_subtype = _ring_motion_subtype(event.payload)
        for (device_id,) in package_cameras:
            if not isinstance(device_id, UUID):
                raise RuntimeError("Postgres returned an invalid package camera ID")
            cursor = connection.execute(
                """INSERT INTO app.worker_jobs
                   (kind, home_id, payload, run_at, idempotency_key, request_id, traceparent)
                   VALUES ('package_watch', %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (idempotency_key) DO NOTHING""",
                (
                    home_id,
                    Jsonb(
                        {
                            "device_id": str(device_id),
                            "trigger": "ring_event",
                            "event_id": str(event_id),
                            "event_type": event.event_type,
                            "event_subtype": event_subtype,
                            "provider_timestamp": _ring_provider_timestamp(event.payload),
                        }
                    ),
                    now,
                    f"package-motion:{event_id}:{device_id}",
                    job.request_id,
                    current_traceparent(),
                ),
            )
            package_inserted += cursor.rowcount
        visual_inserted = _enqueue_event_visual_checks(
            connection,
            home_id,
            source,
            event,
            event_id,
            now,
            job.request_id,
        )
        return {
            "motion_watch_jobs": inserted,
            "package_watch_jobs": package_inserted,
            "visual_check_jobs": visual_inserted,
        }


def _enqueue_package_followup_pair(
    database_url: str,
    job: WorkerJob,
    event: RingWebhookEvent,
    event_id: UUID,
    now: datetime,
) -> Mapping[str, object]:
    """Reserve at most three two-look pairs for active Package Waiting incidents."""
    if event.ring_account_id is None:
        return {"ignored": True, "reason": "ring_account_missing"}
    source = ring_webhook_event_source(event.payload)
    with connect_worker_database(database_url) as connection:
        home_row = connection.execute(
            """SELECT home_id FROM app.ring_links
               WHERE ring_account_id = %s AND status = 'active' ORDER BY id LIMIT 1""",
            (event.ring_account_id,),
        ).fetchone()
        if home_row is None or not isinstance(home_row[0], UUID):
            return {"ignored": True, "reason": "active_link_not_found"}
        home_id = home_row[0]
        pairs = 0
        with connection.transaction():
            cameras = connection.execute(
                """SELECT device.id, device.package_incident_id
                   FROM app.devices AS device
                   JOIN app.ring_device_coverage AS coverage
                     ON coverage.device_id = device.id AND coverage.home_id = device.home_id
                    AND coverage.coverage_status IN ('active', 'trialing')
                    AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
                    AND coverage.refreshed_at <= %s
                   WHERE device.home_id = %s AND device.ring_device_id = %s
                     AND device.is_camera IS TRUE
                     AND device.package_watch_enabled IS TRUE
                     AND device.package_present IS TRUE
                     AND device.package_incident_id IS NOT NULL
                     AND device.package_followup_pair_count < 3
                   ORDER BY device.id FOR UPDATE OF device""",
                (now, now, home_id, source),
            ).fetchall()
            for device_id, incident_id in cameras:
                if not isinstance(device_id, UUID) or not isinstance(incident_id, UUID):
                    raise RuntimeError("Postgres returned invalid Package Waiting incident state")
                existing = connection.execute(
                    """SELECT EXISTS (
                           SELECT 1 FROM app.worker_jobs
                           WHERE kind = 'package_watch'
                             AND payload->>'trigger' = 'package_followup'
                             AND payload->>'event_id' = %s
                             AND payload->>'device_id' = %s
                       )""",
                    (str(event_id), str(device_id)),
                ).fetchone()
                if existing != (False,):
                    continue
                reserved = connection.execute(
                    """UPDATE app.devices
                       SET package_followup_pair_count = package_followup_pair_count + 1,
                           updated_at = %s
                       WHERE id = %s AND home_id = %s AND package_present IS TRUE
                         AND package_incident_id = %s AND package_followup_pair_count < 3
                       RETURNING package_followup_pair_count""",
                    (now, device_id, home_id, incident_id),
                ).fetchone()
                if reserved is None or type(reserved[0]) is not int:
                    continue
                pair_number = reserved[0]
                for look_number, delay in ((1, timedelta(0)), (2, timedelta(seconds=30))):
                    payload = {
                        "device_id": str(device_id),
                        "trigger": "package_followup",
                        "event_id": str(event_id),
                        "event_type": event.event_type,
                        "incident_id": str(incident_id),
                        "pair_number": pair_number,
                        "look_number": look_number,
                        "provider_timestamp": _ring_provider_timestamp(event.payload),
                    }
                    connection.execute(
                        """INSERT INTO app.worker_jobs
                           (kind, home_id, payload, run_at, idempotency_key,
                            request_id, traceparent)
                           VALUES ('package_watch', %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (idempotency_key) DO NOTHING""",
                        (
                            home_id,
                            Jsonb(payload),
                            now + delay,
                            f"package-followup:{event_id}:{device_id}:{look_number}",
                            job.request_id,
                            current_traceparent(),
                        ),
                    )
                pairs += 1
        return {"package_followup_pairs": pairs, "package_followup_looks": pairs * 2}


def _enqueue_event_visual_checks(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    source: str,
    event: RingWebhookEvent,
    event_id: UUID,
    now: datetime,
    request_id: str,
) -> int:
    """Queue an opt-in check only when its exact Ring subtype is enabled."""
    subtype = _ring_motion_subtype(event.payload)
    if subtype not in {"human", "vehicle"}:
        return 0
    timestamp = _ring_provider_timestamp(event.payload)
    if timestamp is None:
        return 0
    feature = subtype
    enabled_column = f"{feature}_event_check_enabled"
    query = sql.SQL("""SELECT device.id
        FROM app.devices AS device
        JOIN app.homes AS home ON home.id = device.home_id
        JOIN app.ring_device_coverage AS coverage
          ON coverage.device_id = device.id AND coverage.home_id = device.home_id
         AND coverage.coverage_status IN ('active', 'trialing')
         AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
         AND coverage.refreshed_at <= %s
        WHERE device.home_id = %s AND device.ring_device_id = %s
          AND device.is_camera IS TRUE AND device.{} IS TRUE
          AND home.look_in_paused IS FALSE
          AND EXISTS (
              SELECT 1 FROM app.home_consents AS consent
              JOIN app.members AS holder ON holder.id = consent.member_id
              WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                AND consent.revoked_at IS NULL AND holder.role = 'holder'
                AND holder.invite_status = 'accepted'
          )
        ORDER BY device.id""").format(sql.Identifier(enabled_column))
    rows = connection.execute(query, (now, now, home_id, source)).fetchall()
    inserted = 0
    for (device_id,) in rows:
        if not isinstance(device_id, UUID):
            raise RuntimeError("Postgres returned invalid camera event-check settings")
        cursor = connection.execute(
            """INSERT INTO app.worker_jobs
               (kind, home_id, payload, run_at, idempotency_key, request_id, traceparent)
               VALUES ('camera_event_check', %s, %s, %s, %s, %s, %s)
               ON CONFLICT (idempotency_key) DO NOTHING""",
            (
                home_id,
                Jsonb(
                    {
                        "device_id": str(device_id),
                        "event_feature": feature,
                        "event_id": str(event_id),
                        "event_type": event.event_type,
                        "event_subtype": subtype,
                        "provider_timestamp": timestamp,
                    }
                ),
                now,
                f"camera-event-check:{event_id}:{device_id}:{feature}",
                request_id,
                current_traceparent(),
            ),
        )
        inserted += cursor.rowcount
    return inserted


def _ring_motion_subtype(payload: Mapping[str, object]) -> str | None:
    """Return the exact optional Ring subtype without reducing its vocabulary."""
    data = payload.get("data")
    data_fields = cast(Mapping[str, object], data) if isinstance(data, Mapping) else None
    attributes_value = data_fields.get("attributes") if data_fields is not None else None
    attribute_fields = (
        cast(Mapping[str, object], attributes_value)
        if isinstance(attributes_value, Mapping)
        else None
    )
    sub_type = attribute_fields.get("sub_type") if attribute_fields is not None else None
    if sub_type is not None and not isinstance(sub_type, str):
        raise ValueError("Ring motion subtype must be a string when present")
    return sub_type


def _ring_provider_timestamp(payload: Mapping[str, object]) -> str | None:
    """Return Ring's raw optional event timestamp without coercing its format."""
    data = payload.get("data")
    data_fields = cast(Mapping[str, object], data) if isinstance(data, Mapping) else None
    attributes_value = data_fields.get("attributes") if data_fields is not None else None
    if not isinstance(attributes_value, Mapping):
        return None
    value = cast(Mapping[str, object], attributes_value).get("timestamp")
    if value is None:
        return None
    return ring_provider_timestamp_text(value)


def _refresh_device_status(
    database_url: str,
    ring_settings: RingSettings,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
    observe_refresh_failure: Callable[[], None] | None,
) -> Mapping[str, object]:
    if event.ring_account_id is None:
        raise ValueError("Ring device event is missing its account ID")
    source = ring_webhook_event_source(event.payload)
    with connect_worker_database(database_url) as connection:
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
        lambda requested_id: provide_ring_auth(
            database_url,
            ring_settings,
            requested_id,
            job.request_id,
            observe_refresh_failure,
        ),
    )
    response = client.request_json("GET", f"/v1/devices/{quote(source, safe='')}/status")
    online = RingStatusResponse.model_validate(response).data.attributes.online is True
    with (
        connect_worker_database(database_url) as connection,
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
            RETURNING id
            """,
            (online, online, now, now, home_id, source),
        )
        updated_devices = updated.fetchall()
        for (device_id,) in updated_devices:
            if not isinstance(device_id, UUID):
                raise RuntimeError("Postgres returned an invalid Ring device ID")
            refresh_camera_watching(
                connection,
                home_id=home_id,
                device_id=device_id,
                now=now,
                request_id=job.request_id,
            )
    return {"device_updated": len(updated_devices) == 1, "online": online}


def _refresh_device_event(
    database_url: str,
    ring_settings: RingSettings,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
    observe_refresh_failure: Callable[[], None] | None,
) -> Mapping[str, object]:
    """Dispatch one verified Ring device change to status or inventory sync."""
    if event.event_type in _DEVICE_STATUS_EVENTS:
        return _refresh_device_status(
            database_url, ring_settings, job, event, now, observe_refresh_failure
        )
    return _refresh_device_classification(
        database_url, ring_settings, job, event, now, observe_refresh_failure
    )


def _refresh_device_classification(
    database_url: str,
    ring_settings: RingSettings,
    job: WorkerJob,
    event: RingWebhookEvent,
    now: datetime,
    observe_refresh_failure: Callable[[], None] | None,
) -> Mapping[str, object]:
    """Reconcile a changed Ring device against the capability and coverage rules."""
    if event.ring_account_id is None:
        raise ValueError("Ring inventory event is missing its account ID")
    source = ring_webhook_event_source(event.payload)
    with connect_worker_database(database_url) as connection:
        link_row = connection.execute(
            """SELECT id, home_id FROM app.ring_links
               WHERE ring_account_id = %s AND status = 'active' ORDER BY id LIMIT 1""",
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
        lambda requested_id: provide_ring_auth(
            database_url,
            ring_settings,
            requested_id,
            job.request_id,
            observe_refresh_failure,
        ),
    )
    candidates = discover_camera_candidates(client)
    candidate_ids = {camera.ring_device_id for camera in candidates}
    covered_ids = fetch_ring_subscriptions(client).covered_camera_ids(candidates)
    is_camera = source in candidate_ids and source in covered_ids
    with connect_worker_database(database_url) as connection, connection.transaction():
        updated = connection.execute(
            """UPDATE app.devices SET is_camera = %s, updated_at = %s
               WHERE home_id = %s AND ring_device_id = %s RETURNING id""",
            (is_camera, now, home_id, source),
        )
        rows = updated.fetchall()
    return {"classification_refreshed": len(rows) == 1, "is_camera": is_camera}
