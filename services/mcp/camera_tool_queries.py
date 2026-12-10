"""Home-scoped camera metadata reads for the MCP camera tools."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg_pool import ConnectionPool


@dataclass(frozen=True)
class CameraRecord:
    """Metadata needed to select a camera without exposing Ring identity."""

    home_id: UUID
    id: UUID
    short_ref: str
    name: str
    ring_device_id: str
    power_source: str
    encryption_mode: str
    is_online: bool
    last_seen_at: datetime | None
    baseline_signature: bytes | None


def select_cameras(
    pool: ConnectionPool[Connection[tuple[object, ...]]], home_id: UUID, selector: str
) -> list[CameraRecord]:
    """Read only cameras from the verified home by short ref or the `all` selector."""
    with pool.connection() as connection:
        if selector.casefold() == "all":
            rows = connection.execute(
                """SELECT id, short_ref, name, ring_device_id, power_source,
                          encryption_mode, is_online, last_seen_at, day_baseline_sig
                   FROM app.devices WHERE home_id = %s ORDER BY short_ref""",
                (home_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT id, short_ref, name, ring_device_id, power_source,
                          encryption_mode, is_online, last_seen_at, day_baseline_sig
                   FROM app.devices WHERE home_id = %s AND short_ref = %s""",
                (home_id, selector),
            ).fetchall()
    return [_camera_record(row, home_id) for row in rows]


def active_ring_link(
    pool: ConnectionPool[Connection[tuple[object, ...]]], home_id: UUID
) -> UUID | None:
    """Return the active Ring link for one home without exposing its ID to callers."""
    with pool.connection() as connection:
        row = connection.execute(
            "SELECT id FROM app.ring_links WHERE home_id = %s AND status = 'active'",
            (home_id,),
        ).fetchone()
    if row is None:
        return None
    if not isinstance(row[0], UUID):
        raise RuntimeError("Postgres returned an invalid active Ring link")
    return row[0]


def media_sharing_state(
    pool: ConnectionPool[Connection[tuple[object, ...]]], home_id: UUID
) -> tuple[bool, bool, bool]:
    """Read photo/clip sharing flags and whether the home has an active emergency."""
    with pool.connection() as connection:
        row = connection.execute(
            """SELECT home.media_photos_enabled, home.media_clips_enabled,
                      EXISTS (SELECT 1 FROM app.emergencies AS emergency
                              WHERE emergency.home_id = home.id
                                AND emergency.status IN ('open', 'claimed', 'circle_unreached'))
               FROM app.homes AS home WHERE home.id = %s""",
            (home_id,),
        ).fetchone()
    if row is None or not all(type(value) is bool for value in row):
        raise RuntimeError("Postgres returned invalid home media settings")
    return cast(bool, row[0]), cast(bool, row[1]), cast(bool, row[2])


def _camera_record(row: tuple[object, ...], home_id: UUID) -> CameraRecord:
    (
        device_id,
        short_ref,
        name,
        ring_device_id,
        power_source,
        encryption_mode,
        is_online,
        last_seen_at,
        baseline_json,
    ) = row
    if not isinstance(device_id, UUID) or not all(
        isinstance(value, str)
        for value in (short_ref, name, ring_device_id, power_source, encryption_mode)
    ):
        raise RuntimeError("Postgres returned invalid camera metadata")
    if type(is_online) is not bool or (
        last_seen_at is not None and not isinstance(last_seen_at, datetime)
    ):
        raise RuntimeError("Postgres returned invalid camera status")
    baseline_signature = _baseline_bytes(baseline_json)
    return CameraRecord(
        home_id,
        device_id,
        cast(str, short_ref),
        cast(str, name),
        cast(str, ring_device_id),
        cast(str, power_source),
        cast(str, encryption_mode),
        is_online,
        last_seen_at,
        baseline_signature,
    )


def _baseline_bytes(value: object) -> bytes | None:
    if value is None:
        return None
    import base64

    if not isinstance(value, dict):
        raise RuntimeError("Stored camera baseline has an unknown encoding")
    fields = cast(dict[str, object], value)
    encoded = fields.get("value")
    if fields.get("encoding") != "base64-gray-signature-v1" or not isinstance(encoded, str):
        raise RuntimeError("Stored camera baseline is incomplete")
    try:
        return base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise RuntimeError("Stored camera baseline is invalid") from error
