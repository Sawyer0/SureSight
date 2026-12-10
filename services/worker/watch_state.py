"""Durable worker camera domain behavior."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.types.json import Jsonb
from services.worker.camera_contracts import CameraLookResult

BATTERY_WATCH_LIMIT = 12


def consume_battery_look(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID | None,
    timezone_name: str | None,
    now: datetime,
) -> None:
    """Atomically enforce the home-local 12-look daily battery allowance."""
    if timezone_name is None:
        row = connection.execute(
            "SELECT timezone FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone()
        if row is None or not isinstance(row[0], str):
            raise RuntimeError("Home timezone is missing for battery watch cap")
        timezone_name = row[0]
    window = (
        now.astimezone(ZoneInfo(timezone_name))
        .replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
        .astimezone(UTC)
    )
    counter_member = member_id
    if counter_member is None:
        row = connection.execute(
            "SELECT id FROM app.members WHERE home_id = %s AND role = 'holder' ORDER BY id LIMIT 1",
            (home_id,),
        ).fetchone()
        if row is None or not isinstance(row[0], UUID):
            raise RuntimeError("Battery look cap requires a home member counter owner")
        counter_member = row[0]
    row = connection.execute(
        """INSERT INTO app.usage_counters (home_id, member_id, kind, window_start, count)
           VALUES (%s, %s, 'battery_watch', %s, 1)
           ON CONFLICT (home_id, member_id, kind, window_start)
           DO UPDATE SET count = app.usage_counters.count + 1
           WHERE app.usage_counters.count < %s RETURNING count""",
        (home_id, counter_member, window, BATTERY_WATCH_LIMIT),
    ).fetchone()
    if row is None:
        raise WatchLimitReached("Battery camera watch cap reached")


class WatchLimitReached(RuntimeError):
    """A battery camera reached its daily automated-look allowance."""


def watch_battery_available(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    timezone_name: object,
    now: datetime,
    watch_id: UUID,
) -> bool:
    """Consume a battery look slot or durably mark the skipped watch time."""
    if not isinstance(timezone_name, str):
        raise RuntimeError("Home timezone is missing for battery watch cap")
    try:
        consume_battery_look(connection, home_id, None, timezone_name, now)
    except WatchLimitReached:
        connection.execute(
            "UPDATE app.watches SET last_checked_at = %s, updated_at = %s WHERE id = %s",
            (now, now, watch_id),
        )
        return False
    return True


def save_watch_result(
    connection: Connection[tuple[object, ...]],
    watch_id: UUID,
    device_id: UUID,
    result: CameraLookResult,
    now: datetime,
) -> None:
    """Persist metadata signatures, never raw frame content."""
    with connection.transaction():
        if result.crop_digest is not None:
            connection.execute(
                """UPDATE app.watches SET last_crop_digest = %s, updated_at = %s
                   WHERE id = %s""",
                (result.crop_digest, now, watch_id),
            )
        if result.first_frame_bbox is not None:
            connection.execute(
                """UPDATE app.watches SET crop_bbox = %s, updated_at = %s
                   WHERE id = %s AND crop_bbox IS NULL""",
                (Jsonb(list(result.first_frame_bbox)), now, watch_id),
            )
        save_device_baseline(connection, device_id, result.baseline_signature, now)
        connection.execute(
            "UPDATE app.watches SET last_checked_at = %s, updated_at = %s WHERE id = %s",
            (now, now, watch_id),
        )


def save_device_baseline(
    connection: Connection[tuple[object, ...]],
    device_id: UUID,
    signature: bytes | None,
    now: datetime,
) -> None:
    if signature is None:
        return
    encoded = base64.b64encode(signature).decode("ascii")
    connection.execute(
        """UPDATE app.devices SET day_baseline_sig = %s, updated_at = %s
           WHERE id = %s AND day_baseline_sig IS NULL""",
        (Jsonb({"encoding": "base64-gray-signature-v1", "value": encoded}), now, device_id),
    )


def baseline_bytes(value: object) -> bytes | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RuntimeError("Stored camera baseline has an unknown encoding")
    baseline = cast(dict[str, object], value)
    if baseline.get("encoding") != "base64-gray-signature-v1":
        raise RuntimeError("Stored camera baseline has an unknown encoding")
    encoded = baseline.get("value")
    if not isinstance(encoded, str):
        raise RuntimeError("Stored camera baseline is incomplete")
    try:
        return base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise RuntimeError("Stored camera baseline is invalid") from error


def bbox(value: object) -> tuple[float, float, float, float] | None:
    if value is None:
        return None
    if isinstance(value, list):
        items = cast(list[object], value)
        if len(items) == 4 and all(isinstance(item, (int, float)) for item in items):
            numeric = cast(list[int | float], items)
            return (float(numeric[0]), float(numeric[1]), float(numeric[2]), float(numeric[3]))
    if isinstance(value, dict):
        box = cast(dict[str, object], value)
        keys = ("left", "top", "right", "bottom")
        fields = [box.get(key) for key in keys]
        if all(isinstance(item, (int, float)) for item in fields):
            numeric_fields = cast(list[int | float], fields)
            return (
                float(numeric_fields[0]),
                float(numeric_fields[1]),
                float(numeric_fields[2]),
                float(numeric_fields[3]),
            )
    raise RuntimeError("Stored watch crop box is invalid")


def required_string(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeError("Postgres returned a missing camera identifier")
    return value


def required_optional_string(value: object) -> str | None:
    if value is None:
        return None
    return required_string(value)
