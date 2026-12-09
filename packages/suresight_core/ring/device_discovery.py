"""Validate Ring JSON:API device resources and load selected camera state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, cast
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, ValidationError

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient


class RingDeviceAttributes(BaseModel):
    """Name fields returned for one opaque Ring device resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    name: str


class RingDeviceLocation(BaseModel):
    """JSON:API location relationship on one Ring device."""

    model_config = ConfigDict(strict=True, extra="ignore")

    id: str


class RingDeviceRelationshipData(BaseModel):
    """Location resource linked to a Ring device."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: RingDeviceLocation


class RingDeviceRelationships(BaseModel):
    """Relationships used to group explicitly mapped Ring devices."""

    model_config = ConfigDict(strict=True, extra="ignore")

    location: RingDeviceRelationshipData


class RingDevice(BaseModel):
    """A device resource from Ring's JSON:API collection."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["devices"]
    id: str
    attributes: RingDeviceAttributes
    relationships: RingDeviceRelationships


class RingDeviceCollection(BaseModel):
    """Validated Ring device collection response."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: list[RingDevice]


class RingStatusAttributes(BaseModel):
    """Status fields needed to update a camera record."""

    model_config = ConfigDict(strict=True, extra="ignore")

    online: bool | None
    power_source: str | None = None


class RingStatusData(BaseModel):
    """Validated device status resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["device-status"]
    attributes: RingStatusAttributes


class RingStatusResponse(BaseModel):
    """JSON:API status response envelope."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: RingStatusData


class EncryptionAttributes(BaseModel):
    """Encryption configuration returned by Ring."""

    model_config = ConfigDict(strict=True, extra="ignore")

    enabled: bool


class RingConfigurationAttributes(BaseModel):
    """Configuration fields needed to identify TAKE cameras."""

    model_config = ConfigDict(strict=True, extra="ignore")

    e2e_encryption: EncryptionAttributes | None = None


class RingConfigurationData(BaseModel):
    """Validated device configuration resource."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["device-configurations"]
    attributes: RingConfigurationAttributes


class RingConfigurationResponse(BaseModel):
    """JSON:API configuration response envelope."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: RingConfigurationData


class DiscoveredCamera(BaseModel):
    """Validated Ring state loaded before opening a local database transaction."""

    model_config = ConfigDict(frozen=True)

    ring_device_id: str
    location_id: str
    name: str
    power_source: str
    is_online: bool
    is_take: bool


def discover_cameras(
    client: RingClient, camera_ids: frozenset[str]
) -> tuple[DiscoveredCamera, ...]:
    """Load selected devices and details with no open local database connection."""
    inventory = _validate(
        RingDeviceCollection,
        client.request_json("GET", "/v1/devices"),
        "Ring returned an invalid device inventory",
    )
    devices = {device.id: device for device in inventory.data}
    if len(devices) != len(inventory.data):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned duplicate device IDs")
    if camera_ids.difference(devices):
        raise SureSightError(
            "RING_DEVICE_NOT_AVAILABLE",
            "A selected camera is not available in the linked Ring account",
        )
    selected = [devices[device_id] for device_id in sorted(camera_ids)]
    if len({device.relationships.location.data.id for device in selected}) != 1:
        raise SureSightError("VALIDATION", "Selected Ring cameras must belong to one location")
    return tuple(_load_camera(client, device) for device in selected)


def validate_ring_account(payload: object) -> str:
    """Extract the Ring account identifier from its user JSON:API resource."""
    try:
        if not isinstance(payload, Mapping):
            raise ValueError
        data = cast(Mapping[str, object], payload).get("data")
        if not isinstance(data, Mapping):
            raise ValueError
        data_fields = cast(Mapping[str, object], data)
        attributes = data_fields.get("attributes")
        account_id = data_fields.get("id")
        if isinstance(attributes, Mapping):
            account_id = cast(Mapping[str, object], attributes).get("account_id", account_id)
        if not isinstance(account_id, str) or not account_id:
            raise ValueError
        return account_id
    except ValueError as error:
        raise SureSightError("RING_INVALID_RESPONSE", "Ring user response is invalid") from error


def _load_camera(client: RingClient, device: RingDevice) -> DiscoveredCamera:
    """Read status and configuration only for a selected, explicitly mapped camera."""
    escaped_id = quote(device.id, safe="")
    status = _validate(
        RingStatusResponse,
        client.request_json("GET", f"/v1/devices/{escaped_id}/status"),
        "Ring returned invalid camera status",
    )
    configuration = _validate(
        RingConfigurationResponse,
        client.request_json("GET", f"/v1/devices/{escaped_id}/configurations"),
        "Ring returned invalid camera configuration",
    )
    power_source = status.data.attributes.power_source
    encryption = configuration.data.attributes.e2e_encryption
    return DiscoveredCamera(
        ring_device_id=device.id,
        location_id=device.relationships.location.data.id,
        name=device.attributes.name,
        power_source=power_source if power_source in {"battery", "wired"} else "battery",
        is_online=status.data.attributes.online is True,
        is_take=encryption.enabled if encryption is not None else False,
    )


def _validate[T: BaseModel](model: type[T], payload: object, message: str) -> T:
    """Validate one untrusted Ring response without exposing its contents."""
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        raise SureSightError("RING_INVALID_RESPONSE", message) from error
