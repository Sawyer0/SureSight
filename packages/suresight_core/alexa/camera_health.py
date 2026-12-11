"""Alexa camera health state derived from current camera faults."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from psycopg import Connection

from suresight_core.alexa.smart_home_store import update_virtual_sensor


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
           FROM app.devices WHERE home_id = %s AND id = %s FOR UPDATE""",
        (home_id, device_id),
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
            """SELECT outdoor_temperature_c FROM app.device_battery_samples
               WHERE home_id = %s AND device_id = %s
               ORDER BY sampled_at DESC LIMIT 1""",
            (home_id, device_id),
        ).fetchone()
        if (
            reason_row is not None
            and reason_row[0] is not None
            and not isinstance(reason_row[0], (int, float, Decimal))
        ):
            raise RuntimeError("Postgres returned an invalid solar temperature classification")
        temperature = (
            reason_row[0]
            if reason_row is not None and isinstance(reason_row[0], (int, float, Decimal))
            else None
        )
        reasons.append(
            "too_cold_to_charge"
            if temperature is not None and temperature < 0
            else "solar_not_keeping_up"
        )
    connection.execute(
        """UPDATE app.devices SET watching_status_reason = %s, updated_at = %s
           WHERE home_id = %s AND id = %s""",
        (";".join(reasons) if reasons else None, now, home_id, device_id),
    )
    return update_virtual_sensor(
        connection,
        home_id=home_id,
        device_id=device_id,
        sensor_kind="camera_watching",
        state="NOT_DETECTED" if reasons else "DETECTED",
        now=now,
        request_id=request_id,
    )
