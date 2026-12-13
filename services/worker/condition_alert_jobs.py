"""Durably deliver holder-facing camera and package incident notices."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID

from psycopg import Connection
from services.worker.job_helpers import enqueue_delivery_retry
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.condition_alerts import (
    ConditionAlert,
    enqueue_condition_recovery_after_open_delivery,
    enqueue_condition_reminder,
    resolve_condition_alert,
)
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import (
    Channel,
    DeliveryKind,
    Notification,
    NotificationProvider,
)
from suresight_core.jobs.job_records import WorkerJob


@dataclass(frozen=True, slots=True)
class _AlertDelivery:
    incident_id: UUID
    transition: str
    request_id: str
    body: str
    status: str
    due_at: datetime
    home_id: UUID
    member_id: UUID
    incident_status: str
    condition: str
    device_id: UUID
    is_camera: bool
    covered: bool
    condition_active: bool


def dispatch_condition_alert(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    settings: Settings,
    metrics: WorkerMetrics,
) -> dict[str, object]:
    """Send one due alert event through holder push and verified email only."""
    outbox_id = _outbox_id(job.payload.get("outbox_id"))
    alert = _load_alert_delivery(connection, outbox_id, now)
    if alert.status not in {"queued", "deferred", "sending"}:
        return {"status": f"already_{alert.status}"}
    if now < alert.due_at:
        raise ValueError("Condition alert job ran before its due time")
    if _suppress_if_stale(connection, alert, outbox_id, now):
        return {"status": "suppressed"}

    connection.execute(
        """UPDATE app.condition_alert_outbox SET status = 'sending', updated_at = %s
           WHERE id = %s AND status IN ('queued', 'deferred', 'sending')""",
        (now, outbox_id),
    )
    result = deliver_notification(
        connection,
        Notification(
            home_id=alert.home_id,
            member_id=alert.member_id,
            kind=cast(DeliveryKind, "condition_alert"),
            request_id=alert.request_id,
            body=alert.body,
        ),
        {
            channel: provider
            for channel, provider in providers.items()
            if channel in {"push", "email"}
        },
        metrics.delivery,
        now,
        text_enabled=False,
        app_env=settings.app_env,
        staging_override=settings.billing_staging_override,
    )
    if result.status == "deferred":
        enqueue_delivery_retry(
            connection,
            kind="condition_alert_delivery",
            home_id=alert.home_id,
            payload={"outbox_id": str(outbox_id)},
            request_id=alert.request_id,
            retry_at=result.retry_at,
            idempotency_key_prefix=f"condition-alert-retry:{outbox_id}",
        )
    channel = result.channel if result.channel in {"push", "email"} else None
    connection.execute(
        """UPDATE app.condition_alert_outbox
           SET status = %s, delivery_channel = %s, error_code = %s,
               sent_at = CASE WHEN %s = 'sent' THEN %s ELSE sent_at END,
               updated_at = %s WHERE id = %s""",
        (result.status, channel, result.error_code, result.status, now, now, outbox_id),
    )
    if result.status == "sent" and alert.transition in {"opened", "reminder"}:
        enqueue_condition_reminder(
            connection,
            incident_id=alert.incident_id,
            home_id=alert.home_id,
            body=alert.body,
            due_at=now + timedelta(days=1),
            now=now,
        )
    if result.status == "sent" and alert.transition == "opened":
        enqueue_condition_recovery_after_open_delivery(
            connection,
            incident_id=alert.incident_id,
            now=now,
        )
    return {
        "status": result.status,
        "channel": channel,
        "incident_id": str(alert.incident_id),
        "transition": alert.transition,
    }


def _load_alert_delivery(
    connection: Connection[tuple[object, ...]], outbox_id: UUID, now: datetime
) -> _AlertDelivery:
    row = connection.execute(
        """SELECT outbox.incident_id, outbox.transition, outbox.request_id, outbox.body,
                  outbox.status, outbox.due_at, incident.home_id, holder.id,
                  incident.status, incident.condition, incident.device_id, device.is_camera,
                  EXISTS (
                      SELECT 1 FROM app.ring_device_coverage coverage
                      WHERE coverage.device_id = device.id AND coverage.home_id = home.id
                        AND coverage.coverage_status IN ('active', 'trialing')
                        AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
                        AND coverage.refreshed_at <= %s
                  ),
                  CASE incident.condition
                    WHEN 'camera_offline' THEN device.is_online IS FALSE
                    WHEN 'camera_view_blocked' THEN device.lens_strikes >= 2
                    WHEN 'camera_needs_light' THEN EXISTS (
                        SELECT 1 FROM app.alexa_virtual_sensors sensor
                        WHERE sensor.home_id = home.id AND sensor.device_id = device.id
                          AND sensor.sensor_kind = 'camera_needs_light'
                          AND sensor.current_state = 'NOT_DETECTED'
                    )
                    WHEN 'package_waiting' THEN device.package_present IS TRUE
                    ELSE FALSE
                  END
           FROM app.condition_alert_outbox AS outbox
           JOIN app.condition_alert_incidents AS incident ON incident.id = outbox.incident_id
           JOIN app.homes AS home ON home.id = incident.home_id
           JOIN app.members AS holder ON holder.home_id = home.id
               AND holder.user_id = home.holder_user_id AND holder.role = 'holder'
               AND holder.invite_status = 'accepted'
           JOIN app.users AS user_row ON user_row.id = holder.user_id
               AND user_row.email IS NOT NULL
           JOIN app.devices AS device ON device.id = incident.device_id
           WHERE outbox.id = %s""",
        (now, now, outbox_id),
    ).fetchone()
    if row is None:
        raise LookupError("Condition alert outbox event or verified holder is missing")
    incident_id, transition, request_id, body, status, due_at, home_id, member_id = row[:8]
    incident_status, condition, device_id, is_camera, covered, condition_active = row[8:]
    if not isinstance(incident_id, UUID) or not isinstance(home_id, UUID):
        raise RuntimeError("Postgres returned invalid condition alert scope")
    if not isinstance(member_id, UUID) or not isinstance(device_id, UUID):
        raise RuntimeError("Postgres returned invalid condition alert identity")
    if not isinstance(request_id, str) or not isinstance(body, str):
        raise RuntimeError("Postgres returned invalid condition alert delivery content")
    if not isinstance(due_at, datetime):
        raise RuntimeError("Postgres returned an invalid condition alert due time")
    if transition not in {"opened", "recovered", "reminder"}:
        raise RuntimeError("Postgres returned an invalid condition alert transition")
    if condition not in {
        "camera_offline",
        "camera_needs_light",
        "camera_view_blocked",
        "package_waiting",
    }:
        raise RuntimeError("Postgres returned an invalid condition alert kind")
    if not isinstance(status, str) or not isinstance(incident_status, str):
        raise RuntimeError("Postgres returned invalid condition alert status")
    if (
        type(is_camera) is not bool
        or type(covered) is not bool
        or type(condition_active) is not bool
    ):
        raise RuntimeError("Postgres returned invalid current condition coverage")
    return _AlertDelivery(
        incident_id,
        cast(str, transition),
        request_id,
        body,
        status,
        due_at,
        home_id,
        member_id,
        incident_status,
        cast(str, condition),
        device_id,
        is_camera,
        covered,
        condition_active,
    )


def _suppress_if_stale(
    connection: Connection[tuple[object, ...]],
    alert: _AlertDelivery,
    outbox_id: UUID,
    now: datetime,
) -> bool:
    if alert.transition not in {"opened", "reminder"}:
        return False
    reason = None
    if alert.incident_status != "open":
        reason = "condition_recovered"
    elif not alert.is_camera or not alert.covered:
        reason = "coverage_unavailable"
    elif not alert.condition_active:
        reason = "condition_recovered"
        _resolve_stale_condition(connection, alert, now)
    if reason is None:
        return False
    connection.execute(
        """UPDATE app.condition_alert_outbox SET status = 'suppressed', error_code = %s,
                  updated_at = %s WHERE id = %s""",
        (reason, now, outbox_id),
    )
    return True


def _resolve_stale_condition(
    connection: Connection[tuple[object, ...]], alert: _AlertDelivery, now: datetime
) -> None:
    recovery_bodies = {
        "camera_offline": "Your camera is back online and watching again.",
        "camera_needs_light": "Lighting has improved and your camera can see clearly.",
        "camera_view_blocked": "Your camera view has recovered.",
        "package_waiting": "The package is no longer in view.",
    }
    resolve_condition_alert(
        connection,
        home_id=alert.home_id,
        device_id=alert.device_id,
        condition=cast(ConditionAlert, alert.condition),
        body=recovery_bodies[alert.condition],
        due_at=now,
        now=now,
    )


def _outbox_id(value: object) -> UUID:
    if not isinstance(value, str):
        raise ValueError("Condition alert job has no outbox_id")
    try:
        return UUID(value)
    except ValueError as error:
        raise ValueError("Condition alert job has an invalid outbox_id") from error
