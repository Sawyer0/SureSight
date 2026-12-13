"""Alexa camera health state derived from current camera faults."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from psycopg import Connection

from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.channels.condition_alerts import (
    open_condition_alert,
    resolve_condition_alert,
)

_BAD_QUALITY_OUTCOMES = frozenset({"CAMERA_CANT_SEE", "CAMERA_MOVED"})
_CLEAR_QUALITY_OUTCOMES = frozenset({"clear", "clear_no_change", "completed"})


def record_camera_quality_observation(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    observation_key: str,
    outcome: str,
    now: datetime,
    request_id: str | None = None,
) -> int | None:
    """Apply one deduplicated quality outcome to the shared camera health state."""
    if now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("now must be an aware UTC datetime")
    if not observation_key or len(observation_key) > 200:
        raise ValueError("observation_key must contain between 1 and 200 characters")
    if outcome not in _BAD_QUALITY_OUTCOMES | _CLEAR_QUALITY_OUTCOMES:
        return None
    inserted = connection.execute(
        """INSERT INTO app.camera_health_observations (
               home_id, device_id, observation_key, outcome, observed_at
           ) VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (device_id, observation_key) DO NOTHING
           RETURNING device_id""",
        (home_id, device_id, observation_key, outcome, now),
    ).fetchone()
    if inserted is None:
        return None
    if outcome in _BAD_QUALITY_OUTCOMES:
        row = connection.execute(
            """UPDATE app.devices SET lens_strikes = lens_strikes + 1, updated_at = %s
               WHERE home_id = %s AND id = %s AND lens_strikes < 2
               RETURNING lens_strikes""",
            (now, home_id, device_id),
        ).fetchone()
        if row is None:
            strikes = None
        elif type(row[0]) is not int:
            raise RuntimeError("Postgres returned invalid camera lens strikes")
        else:
            strikes = row[0]
    else:
        row = connection.execute(
            """UPDATE app.devices SET lens_strikes = 0, updated_at = %s
               WHERE home_id = %s AND id = %s RETURNING lens_strikes""",
            (now, home_id, device_id),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise RuntimeError("Camera health observation references a missing camera")
        strikes = row[0]
    refresh_camera_watching(connection, home_id, device_id, now, request_id)
    return strikes


def refresh_camera_watching(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    now: datetime,
    request_id: str | None = None,
) -> bool:
    """Recompute Watching from online, lens, battery, and solar fault state."""
    if now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("now must be an aware UTC datetime")
    row = connection.execute(
        """SELECT is_online, lens_strikes, battery_fault_active, solar_fault_active
           FROM app.devices AS device
           WHERE device.home_id = %s AND device.id = %s
             AND device.is_camera IS TRUE
             AND EXISTS (
                 SELECT 1 FROM app.ring_device_coverage AS coverage
                 WHERE coverage.device_id = device.id
                   AND coverage.home_id = device.home_id
                   AND coverage.coverage_status IN ('active', 'trialing')
                   AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
                   AND coverage.refreshed_at <= %s
             )
           FOR UPDATE""",
        (home_id, device_id, now, now),
    ).fetchone()
    if row is None:
        return False
    online, lens_strikes, battery_fault, solar_fault = row
    if type(online) is not bool or type(lens_strikes) is not int:
        raise RuntimeError("Postgres returned invalid camera health for Alexa Watching")
    if type(battery_fault) is not bool or type(solar_fault) is not bool:
        raise RuntimeError("Postgres returned invalid battery/solar fault state")
    reasons: list[str] = []
    if not online:
        reasons.append("camera_offline")
    if lens_strikes >= 2:
        reasons.append("camera_cannot_see")
    if battery_fault:
        reasons.append("battery_low")
    if solar_fault:
        reason_row = connection.execute(
            """SELECT below_freezing FROM app.device_solar_daily_nets
               WHERE home_id = %s AND device_id = %s
               ORDER BY local_date DESC LIMIT 1""",
            (home_id, device_id),
        ).fetchone()
        if reason_row is not None and type(reason_row[0]) is not bool:
            raise RuntimeError("Postgres returned an invalid below-freezing solar status")
        reasons.append(
            "too_cold_to_charge"
            if reason_row is not None and reason_row[0] is True
            else "solar_not_keeping_up"
        )
    connection.execute(
        """UPDATE app.devices SET watching_status_reason = %s, updated_at = %s
           WHERE home_id = %s AND id = %s""",
        (";".join(reasons) if reasons else None, now, home_id, device_id),
    )
    _sync_camera_health_alerts(connection, home_id, device_id, online, lens_strikes, now)
    return update_virtual_sensor(
        connection,
        home_id=home_id,
        device_id=device_id,
        sensor_kind="camera_watching",
        state="NOT_DETECTED" if reasons else "DETECTED",
        now=now,
        request_id=request_id,
    )


def _sync_camera_health_alerts(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    online: bool,
    lens_strikes: int,
    now: datetime,
) -> None:
    if online:
        resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is back online and watching again.",
            due_at=now,
            now=now,
        )
    else:
        open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is offline and needs attention.",
            due_at=now + timedelta(minutes=5),
            now=now,
        )
    if lens_strikes >= 2:
        open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_view_blocked",
            body="Your camera view is blocked or changed and needs attention.",
            due_at=now,
            now=now,
        )
    else:
        resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_view_blocked",
            body="Your camera view has recovered.",
            due_at=now,
            now=now,
        )
