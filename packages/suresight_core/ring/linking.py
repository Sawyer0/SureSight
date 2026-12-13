"""Ring device discovery and explicitly classified camera synchronization."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from psycopg import Connection
from pydantic import BaseModel, ConfigDict

from suresight_core.db.refs import allocate_short_ref
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import DiscoveredCamera, discover_cameras


class SyncedCamera(BaseModel):
    """A camera saved to SureSight with its stable local reference."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    ring_device_id: str
    short_ref: str
    name: str


def sync_devices(
    connection: Connection[tuple[object, ...]],
    ring_link_id: UUID,
    client: RingClient | None,
    camera_device_ids: frozenset[str],
    now: datetime,
    *,
    discovered_cameras: tuple[DiscoveredCamera, ...] | None = None,
) -> tuple[SyncedCamera, ...]:
    """Persist selected camera state, fetching it first when no snapshot is supplied."""
    if discovered_cameras is None:
        if client is None:
            raise ValueError("A Ring client is required when camera state is not preloaded")
        camera_data = discover_cameras(client, camera_device_ids)
    else:
        camera_data = discovered_cameras
    discovered_ids = {camera.ring_device_id for camera in camera_data}
    if frozenset(discovered_ids) != camera_device_ids:
        raise SureSightError("VALIDATION", "Discovered cameras do not match the selection")
    with connection.transaction():
        link = connection.execute(
            "SELECT home_id FROM app.ring_links WHERE id = %s AND status = 'active' FOR UPDATE",
            (ring_link_id,),
        ).fetchone()
        if link is None or not isinstance(link[0], UUID):
            raise SureSightError("RING_LINK_BROKEN", "The Ring link is not active")
        home_id = link[0]
        return tuple(_save_camera(connection, home_id, camera, now) for camera in camera_data)


def _save_camera(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    camera: DiscoveredCamera,
    now: datetime,
) -> SyncedCamera:
    """Insert or update a camera while preserving its local ID and reference."""
    ring_device_id = camera.ring_device_id
    name = camera.name
    power_source = camera.power_source
    is_online = camera.is_online
    is_take = camera.is_take
    existing = connection.execute(
        """
        SELECT id, short_ref FROM app.devices
        WHERE home_id = %s AND ring_device_id = %s FOR UPDATE
        """,
        (home_id, ring_device_id),
    ).fetchone()
    if existing is None:
        device_id = uuid4()
        short_ref = allocate_short_ref(connection, home_id, "device")
        connection.execute(
            """
            INSERT INTO app.devices (
                id, home_id, ring_device_id, short_ref, name, power_source,
                encryption_mode, is_online, last_seen_at, is_camera, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                device_id,
                home_id,
                ring_device_id,
                short_ref,
                name,
                power_source,
                "take" if is_take else "none",
                is_online,
                now if is_online else None,
                camera.is_camera,
                now,
                now,
            ),
        )
    else:
        device_id, short_ref = existing
        if not isinstance(device_id, UUID) or not isinstance(short_ref, str):
            raise RuntimeError("Postgres returned an invalid saved camera identity")
        connection.execute(
            """
            UPDATE app.devices
            SET name = %s, power_source = %s, encryption_mode = %s,
                is_online = %s, is_camera = %s,
                last_seen_at = CASE WHEN %s THEN %s ELSE last_seen_at END,
                updated_at = %s
            WHERE id = %s
            """,
            (
                name,
                power_source,
                "take" if is_take else "none",
                is_online,
                camera.is_camera,
                is_online,
                now,
                now,
                device_id,
            ),
        )
    return SyncedCamera(id=device_id, ring_device_id=ring_device_id, short_ref=short_ref, name=name)
