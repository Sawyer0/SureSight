"""Open and resolve durable V1 camera and package alert incidents."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job

ConditionAlert = Literal[
    "camera_offline", "camera_needs_light", "camera_view_blocked", "package_waiting"
]
_ALLOWED_CONDITIONS = frozenset(
    {"camera_offline", "camera_needs_light", "camera_view_blocked", "package_waiting"}
)


def open_condition_alert(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    device_id: UUID,
    condition: ConditionAlert,
    body: str,
    due_at: datetime,
    now: datetime,
) -> UUID:
    """Open or reuse one active incident and enqueue its opening alert once."""
    _validate_condition(condition)
    _require_utc(now)
    _require_utc(due_at)
    if not body.strip():
        raise ValueError("Condition alert body must not be empty")
    row = connection.execute(
        """INSERT INTO app.condition_alert_incidents
               (id, home_id, device_id, condition, status, opened_at, created_at, updated_at)
           VALUES (%s, %s, %s, %s, 'open', %s, %s, %s)
           ON CONFLICT (home_id, device_id, condition) WHERE status = 'open' DO NOTHING
           RETURNING id""",
        (uuid4(), home_id, device_id, condition, now, now, now),
    ).fetchone()
    if row is None:
        row = connection.execute(
            """SELECT id FROM app.condition_alert_incidents
               WHERE home_id = %s AND device_id = %s AND condition = %s AND status = 'open'
               FOR UPDATE""",
            (home_id, device_id, condition),
        ).fetchone()
    incident_id = _uuid_row(row, "incident")
    _enqueue_transition(
        connection,
        incident_id=incident_id,
        home_id=home_id,
        transition="opened",
        body=body,
        due_at=due_at,
        now=now,
    )
    return incident_id


def resolve_condition_alert(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    device_id: UUID,
    condition: ConditionAlert,
    body: str,
    due_at: datetime,
    now: datetime,
) -> UUID | None:
    """Resolve the active incident and enqueue its recovery notice once."""
    _validate_condition(condition)
    _require_utc(now)
    _require_utc(due_at)
    if not body.strip():
        raise ValueError("Condition alert body must not be empty")
    row = connection.execute(
        """UPDATE app.condition_alert_incidents
           SET status = 'resolved', resolved_at = %s, resolution_body = %s, updated_at = %s
           WHERE home_id = %s AND device_id = %s AND condition = %s AND status = 'open'
           RETURNING id""",
        (now, body, now, home_id, device_id, condition),
    ).fetchone()
    if row is None:
        return None
    incident_id = _uuid_row(row, "incident")
    opened = connection.execute(
        """SELECT status FROM app.condition_alert_outbox
           WHERE incident_id = %s AND transition = 'opened'""",
        (incident_id,),
    ).fetchone()
    opening_sent = opened is not None and opened[0] == "sent"
    if opening_sent:
        _enqueue_transition(
            connection,
            incident_id=incident_id,
            home_id=home_id,
            transition="recovered",
            body=body,
            due_at=due_at,
            now=now,
        )
    else:
        _suppress_unseen_opening(connection, incident_id, now)
    return incident_id


def enqueue_condition_recovery_after_open_delivery(
    connection: Connection[tuple[object, ...]],
    *,
    incident_id: UUID,
    now: datetime,
) -> bool:
    """Queue recovery if the opening notice succeeded during a concurrent close."""
    _require_utc(now)
    row = connection.execute(
        """SELECT home_id, status, resolution_body FROM app.condition_alert_incidents
           WHERE id = %s""",
        (incident_id,),
    ).fetchone()
    if row is None:
        raise LookupError("Condition alert incident does not exist")
    home_id, status, body = row
    if status != "resolved":
        return False
    if not isinstance(home_id, UUID) or not isinstance(body, str):
        raise RuntimeError("Postgres returned invalid resolved condition alert data")
    opened = connection.execute(
        """SELECT status FROM app.condition_alert_outbox
           WHERE incident_id = %s AND transition = 'opened'""",
        (incident_id,),
    ).fetchone()
    if opened is None or opened[0] != "sent":
        return False
    _enqueue_transition(
        connection,
        incident_id=incident_id,
        home_id=home_id,
        transition="recovered",
        body=body,
        due_at=now,
        now=now,
    )
    return True


def enqueue_condition_reminder(
    connection: Connection[tuple[object, ...]],
    *,
    incident_id: UUID,
    home_id: UUID,
    body: str,
    due_at: datetime,
    now: datetime,
) -> bool:
    """Queue at most one reminder for an active incident on a given UTC day."""
    _require_utc(now)
    _require_utc(due_at)
    if due_at <= now:
        raise ValueError("Condition alert reminder must be scheduled in the future")
    if not body.strip():
        raise ValueError("Condition alert body must not be empty")
    active = connection.execute(
        """SELECT 1 FROM app.condition_alert_incidents
           WHERE id = %s AND home_id = %s AND status = 'open'""",
        (incident_id, home_id),
    ).fetchone()
    if active is None:
        return False
    reminder_day = due_at.date()
    outbox_id, request_id = uuid4(), new_ulid()
    inserted = connection.execute(
        """INSERT INTO app.condition_alert_outbox
               (id, incident_id, transition, reminder_date, request_id, body,
                due_at, created_at, updated_at)
           VALUES (%s, %s, 'reminder', %s, %s, %s, %s, %s, %s)
           ON CONFLICT (incident_id, reminder_date) WHERE transition = 'reminder' DO NOTHING
           RETURNING id""",
        (outbox_id, incident_id, reminder_day, request_id, body, due_at, now, now),
    ).fetchone()
    if inserted is None:
        return False
    enqueue_worker_job(
        connection,
        kind="condition_alert_delivery",
        home_id=home_id,
        payload={"outbox_id": str(outbox_id)},
        request_id=request_id,
        run_at=due_at,
        idempotency_key=f"condition-alert:{outbox_id}",
    )
    return True


def _enqueue_transition(
    connection: Connection[tuple[object, ...]],
    *,
    incident_id: UUID,
    home_id: UUID,
    transition: str,
    body: str,
    due_at: datetime,
    now: datetime,
) -> None:
    outbox_id, request_id = uuid4(), new_ulid()
    row = connection.execute(
        """INSERT INTO app.condition_alert_outbox
               (id, incident_id, transition, request_id, body, due_at, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (incident_id, transition)
               WHERE transition IN ('opened', 'recovered') DO NOTHING
           RETURNING id""",
        (outbox_id, incident_id, transition, request_id, body, due_at, now, now),
    ).fetchone()
    if row is None:
        return
    enqueue_worker_job(
        connection,
        kind="condition_alert_delivery",
        home_id=home_id,
        payload={"outbox_id": str(outbox_id)},
        request_id=request_id,
        run_at=due_at,
        idempotency_key=f"condition-alert:{outbox_id}",
    )


def _suppress_unseen_opening(
    connection: Connection[tuple[object, ...]], incident_id: UUID, now: datetime
) -> None:
    connection.execute(
        """UPDATE app.condition_alert_outbox
           SET status = 'suppressed', updated_at = %s
           WHERE incident_id = %s AND transition = 'opened'
             AND status IN ('queued', 'deferred', 'failed')""",
        (now, incident_id),
    )


def _validate_condition(condition: ConditionAlert) -> None:
    if condition not in _ALLOWED_CONDITIONS:
        raise ValueError(f"Unsupported condition alert type: {condition!r}")


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise ValueError("Condition alert timestamps must be timezone-aware UTC")


def _uuid_row(row: tuple[object, ...] | None, label: str) -> UUID:
    if row is None or not isinstance(row[0], UUID):
        raise RuntimeError(f"Postgres returned an invalid condition alert {label} ID")
    return row[0]
