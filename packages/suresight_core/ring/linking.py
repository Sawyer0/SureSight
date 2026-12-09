"""Ring device discovery and explicitly classified camera synchronization."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from psycopg import Connection
from pydantic import BaseModel, ConfigDict, ValidationError

from suresight_core.db.refs import allocate_short_ref
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient


class _RingDeviceAttributes(BaseModel):
    """Name fields returned for one opaque Ring device resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    name: str


class _RingDevice(BaseModel):
    """A device resource from Ring's JSON:API collection."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["devices"]
    id: str
    attributes: _RingDeviceAttributes


class _RingDeviceCollection(BaseModel):
    """Validated Ring device collection response."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: list[_RingDevice]


class _RingStatusAttributes(BaseModel):
    """Status fields needed to update a camera record."""

    model_config = ConfigDict(strict=True, extra="ignore")

    online: bool | None
    power_source: str | None = None


class _RingStatusData(BaseModel):
    """Validated device status resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["device-status"]
    attributes: _RingStatusAttributes


class _RingStatusResponse(BaseModel):
    """Ring status response envelope."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: _RingStatusData


class _EncryptionAttributes(BaseModel):
    """Encryption configuration returned by Ring."""

    model_config = ConfigDict(strict=True, extra="ignore")

    enabled: bool


class _RingConfigurationAttributes(BaseModel):
    """Configuration fields needed to identify TAKE cameras."""

    model_config = ConfigDict(strict=True, extra="ignore")

    e2e_encryption: _EncryptionAttributes | None = None


class _RingConfigurationData(BaseModel):
    """Validated device configuration resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["device-configurations"]
    attributes: _RingConfigurationAttributes


class _RingConfigurationResponse(BaseModel):
    """Ring configuration response envelope."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: _RingConfigurationData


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
    client: RingClient,
    camera_device_ids: frozenset[str],
    now: datetime,
) -> tuple[SyncedCamera, ...]:
    """Sync only Ring devices explicitly classified as cameras by a trusted caller."""
    inventory = _validate(
        _RingDeviceCollection,
        client.request_json("GET", "/v1/devices"),
        "Ring returned an invalid device inventory",
    )
    devices = {device.id: device for device in inventory.data}
    if len(devices) != len(inventory.data):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned duplicate device IDs")
    unavailable_ids = camera_device_ids.difference(devices)
    if unavailable_ids:
        raise SureSightError(
            "RING_DEVICE_NOT_AVAILABLE",
            "A selected camera is not available in the linked Ring account",
        )

    camera_data = [
        _load_camera(client, devices[device_id]) for device_id in sorted(camera_device_ids)
    ]
    with connection.transaction():
        link = connection.execute(
            "SELECT home_id FROM app.ring_links WHERE id = %s AND status = 'active' FOR UPDATE",
            (ring_link_id,),
        ).fetchone()
        if link is None or not isinstance(link[0], UUID):
            raise SureSightError("RING_LINK_BROKEN", "The Ring link is not active")
        home_id = link[0]
        return tuple(_save_camera(connection, home_id, camera, now) for camera in camera_data)


def _load_camera(client: RingClient, device: _RingDevice) -> tuple[str, str, str, bool, bool]:
    """Read status and configuration only for a device explicitly mapped as a camera."""
    escaped_id = quote(device.id, safe="")
    status = _validate(
        _RingStatusResponse,
        client.request_json("GET", f"/v1/devices/{escaped_id}/status"),
        "Ring returned invalid camera status",
    )
    configuration = _validate(
        _RingConfigurationResponse,
        client.request_json("GET", f"/v1/devices/{escaped_id}/configurations"),
        "Ring returned invalid camera configuration",
    )
    power_source = status.data.attributes.power_source
    return (
        device.id,
        device.attributes.name,
        power_source if power_source in {"battery", "wired"} else "battery",
        status.data.attributes.online is True,
        configuration.data.attributes.e2e_encryption.enabled
        if configuration.data.attributes.e2e_encryption is not None
        else False,
    )


def _save_camera(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    camera: tuple[str, str, str, bool, bool],
    now: datetime,
) -> SyncedCamera:
    """Insert or update a camera while preserving its local ID and reference."""
    ring_device_id, name, power_source, is_online, is_take = camera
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
                encryption_mode, is_online, last_seen_at, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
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
                is_online = %s, last_seen_at = CASE WHEN %s THEN %s ELSE last_seen_at END,
                updated_at = %s
            WHERE id = %s
            """,
            (
                name,
                power_source,
                "take" if is_take else "none",
                is_online,
                is_online,
                now,
                now,
                device_id,
            ),
        )
    return SyncedCamera(id=device_id, ring_device_id=ring_device_id, short_ref=short_ref, name=name)


def _validate[T: BaseModel](model: type[T], payload: object, message: str) -> T:
    """Validate one untrusted Ring response without exposing its contents."""
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        raise SureSightError("RING_INVALID_RESPONSE", message) from error
