"""Check-in and Ring link-lapsed job dispatch."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.alexa.smart_home_store import SensorState, update_virtual_sensor
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import Channel, Notification, NotificationProvider
from suresight_core.checkins.consent import check_in_consent_active
from suresight_core.emergencies.actions import escalate_missed_check_in
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import enqueue_worker_job

logger = logging.getLogger(__name__)


def text_delivery_enabled(settings: Settings) -> bool:
    return settings.text_enabled


def job_home_id(job: WorkerJob) -> UUID:
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
    return job.home_id


def dispatch_missed_check_in(
    connection: Connection[tuple[object, ...]], job: WorkerJob, now: datetime
) -> dict[str, object]:
    home_id = job_home_id(job)
    check_in_id = UUID(str(job.payload["check_in_id"]))
    with connection.transaction():
        if _later_snooze_is_pending(connection, home_id, check_in_id, now):
            return {"status": "skipped_later_snooze"}
        emergency_id = escalate_missed_check_in(
            connection,
            home_id=home_id,
            check_in_id=check_in_id,
            actor_role="system_agent",
            now=now,
        )
    return {"emergency_id": str(emergency_id)}


def _later_snooze_is_pending(
    connection: Connection[tuple[object, ...]], home_id: UUID, check_in_id: UUID, now: datetime
) -> bool:
    """Fence a claimed timeout while a durable one-time later snooze is pending."""
    row = connection.execute(
        """SELECT check_in.status,
                  EXISTS (
                      SELECT 1 FROM app.worker_jobs AS snooze
                      WHERE snooze.kind = 'check_in_due' AND snooze.home_id = check_in.home_id
                        AND snooze.payload ->> 'check_in_id' = check_in.id::text
                        AND snooze.payload ->> 'check_in_later_snooze' = 'true'
                        AND snooze.status = 'queued' AND snooze.run_at > %s
                  )
           FROM app.check_ins AS check_in
           WHERE check_in.id = %s AND check_in.home_id = %s
           FOR UPDATE OF check_in""",
        (now, check_in_id, home_id),
    ).fetchone()
    if row is None:
        return False
    if not isinstance(row[0], str) or type(row[1]) is not bool:
        raise RuntimeError("Postgres returned an invalid pending check-in snooze state")
    return row[0] == "later_used" and row[1]


def dispatch_check_in_due(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    home_id = job_home_id(job)
    check_in_id = UUID(str(job.payload.get("check_in_id")))
    if job.payload.get("check_in_sensor_reset") is True:
        return _reset_check_in_sensor(connection, job, home_id, now)
    delivery_retry = job.payload.get("delivery_retry") is True
    later_snooze = job.payload.get("check_in_later_snooze") is True
    if not check_in_consent_active(connection, home_id):
        connection.execute(
            """UPDATE app.check_ins SET status = 'canceled', updated_at = %s
               WHERE id = %s AND home_id = %s AND status = 'scheduled'""",
            (now, check_in_id, home_id),
        )
        return {"status": "skipped_consent_revoked"}
    scheduled_for, skipped_status = _checkin_delivery_schedule(
        connection,
        check_in_id,
        home_id,
        delivery_retry=delivery_retry,
        later_snooze=later_snooze,
        now=now,
    )
    if scheduled_for is None:
        return {"status": skipped_status}
    if not delivery_retry:
        _start_check_in_sensor(connection, job, check_in_id, home_id, now)
    resident = connection.execute(
        """SELECT id FROM app.members WHERE home_id = %s AND is_person_at_home IS TRUE
           AND invite_status = 'accepted' ORDER BY id LIMIT 1""",
        (home_id,),
    ).fetchone()
    if resident is not None:
        if not isinstance(resident[0], UUID):
            raise RuntimeError("Postgres returned an invalid resident membership")
        result = deliver_notification(
            connection,
            Notification(
                home_id=home_id,
                member_id=resident[0],
                kind="check_in",
                request_id=job.request_id,
                body="A check-in is ready for your response.",
            ),
            providers,
            metrics.delivery,
            now,
            text_enabled=text_delivery_enabled(settings),
            app_env=settings.app_env,
            staging_override=settings.billing_staging_override,
        )
        if result.status == "deferred":
            retry_payload: dict[str, object] = {
                "check_in_id": str(check_in_id),
                "delivery_retry": True,
            }
            if later_snooze:
                retry_payload["check_in_later_snooze"] = True
            enqueue_delivery_retry(
                connection,
                kind="check_in_due",
                home_id=home_id,
                payload=retry_payload,
                request_id=job.request_id,
                retry_at=result.retry_at,
                idempotency_key_prefix=f"check-in-delivery-retry:{check_in_id}",
            )
            _reschedule_check_in_timeout(connection, home_id, check_in_id, result.retry_at, now)
        elif (delivery_retry or later_snooze) and result.status == "sent":
            _reschedule_check_in_timeout(connection, home_id, check_in_id, now, now)
    metrics.observe_prompt(max(0.0, (now - scheduled_for).total_seconds()))
    return {"status": "prompted"}


def _reset_check_in_sensor(
    connection: Connection[tuple[object, ...]], job: WorkerJob, home_id: UUID, now: datetime
) -> dict[str, object]:
    transitioned = _update_check_in_sensor(connection, home_id, "DETECTED", now, job.request_id)
    return {"status": "sensor_reset" if transitioned else "skipped_sensor"}


def _checkin_delivery_schedule(
    connection: Connection[tuple[object, ...]],
    check_in_id: UUID,
    home_id: UUID,
    *,
    delivery_retry: bool,
    later_snooze: bool,
    now: datetime,
) -> tuple[datetime | None, str | None]:
    """Resolve a valid prompt time or a terminal skip reason."""
    scheduled_for, skipped_status = _prepare_check_in_delivery(
        connection,
        check_in_id,
        home_id,
        delivery_retry=delivery_retry,
        later_snooze=later_snooze,
        now=now,
    )
    if scheduled_for is None:
        if skipped_status is None:
            raise RuntimeError("Check-in delivery preparation returned no schedule")
        return None, skipped_status
    if skipped_status is not None:
        raise RuntimeError("Check-in delivery preparation returned a conflicting state")
    return scheduled_for, None


def _start_check_in_sensor(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    check_in_id: UUID,
    home_id: UUID,
    now: datetime,
) -> None:
    transitioned = _update_check_in_sensor(connection, home_id, "NOT_DETECTED", now, job.request_id)
    if not transitioned:
        return
    enqueue_worker_job(
        connection,
        kind="check_in_due",
        home_id=home_id,
        payload={"check_in_id": str(check_in_id), "check_in_sensor_reset": True},
        run_at=now + timedelta(seconds=60),
        request_id=job.request_id,
        idempotency_key=f"alexa-check-in-reset:{check_in_id}:{now.isoformat()}",
        ignore_duplicate_idempotency_key=True,
    )


def _update_check_in_sensor(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    state: SensorState,
    now: datetime,
    request_id: str,
) -> bool:
    """Apply a check-in pulse only when the home explicitly enabled the Alexa sensor."""
    row = connection.execute(
        "SELECT virtual_sensor_checkin_enabled FROM app.homes WHERE id = %s",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid Alexa check-in sensor setting")
    if not row[0]:
        return False
    return update_virtual_sensor(
        connection,
        home_id=home_id,
        sensor_kind="check_in_trigger",
        state=state,
        now=now,
        request_id=request_id,
    )


def _prepare_check_in_delivery(
    connection: Connection[tuple[object, ...]],
    check_in_id: UUID,
    home_id: UUID,
    *,
    delivery_retry: bool,
    later_snooze: bool,
    now: datetime,
) -> tuple[datetime | None, str | None]:
    with connection.transaction():
        if later_snooze:
            row = connection.execute(
                """SELECT scheduled_for FROM app.check_ins
                   WHERE id = %s AND home_id = %s AND status = 'later_used' FOR UPDATE""",
                (check_in_id, home_id),
            ).fetchone()
            if row is None:
                return None, "skipped_answered_or_canceled"
            scheduled_for = row[0]
        elif delivery_retry:
            row = connection.execute(
                """SELECT scheduled_for FROM app.check_ins
                   WHERE id = %s AND home_id = %s AND status = 'prompted'""",
                (check_in_id, home_id),
            ).fetchone()
            if row is None:
                return None, "skipped_answered_or_canceled"
            scheduled_for = row[0]
        else:
            row = connection.execute(
                """UPDATE app.check_ins SET status = 'prompted', prompted_at = %s,
                          updated_at = %s
                   WHERE id = %s AND home_id = %s AND status = 'scheduled'
                   RETURNING scheduled_for""",
                (now, now, check_in_id, home_id),
            ).fetchone()
            if row is None:
                return None, "skipped"
            scheduled_for = row[0]
        if not isinstance(scheduled_for, datetime):
            raise RuntimeError("Postgres returned an invalid scheduled check-in time")
        if not delivery_retry and not later_snooze:
            wait = connection.execute(
                "SELECT checkin_wait_minutes FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone()
            if wait is None or not isinstance(wait[0], int):
                raise RuntimeError("Home check-in wait interval is invalid")
            enqueue_worker_job(
                connection,
                kind="check_in_missed",
                home_id=home_id,
                payload={"check_in_id": str(check_in_id)},
                run_at=scheduled_for + timedelta(minutes=wait[0]),
                idempotency_key=f"check-in-missed:{check_in_id}",
            )
    return scheduled_for, None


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


def _reschedule_check_in_timeout(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    check_in_id: UUID,
    delivered_at: datetime | None,
    now: datetime,
) -> None:
    if delivered_at is None:
        raise RuntimeError("Check-in delivery retry did not include a delivery time")
    wait = connection.execute(
        "SELECT checkin_wait_minutes FROM app.homes WHERE id = %s", (home_id,)
    ).fetchone()
    if wait is None or not isinstance(wait[0], int):
        raise RuntimeError("Home check-in wait interval is invalid")
    cursor = connection.execute(
        """UPDATE app.worker_jobs SET run_at = %s, updated_at = %s
           WHERE kind = 'check_in_missed' AND status = 'queued'
             AND idempotency_key = %s""",
        (
            delivered_at + timedelta(minutes=wait[0]),
            now,
            f"check-in-missed:{check_in_id}",
        ),
    )
    if cursor.rowcount != 1:
        raise RuntimeError("Queued check-in timeout was not available to reschedule")
