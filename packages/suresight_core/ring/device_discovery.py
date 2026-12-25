"""Validate Ring JSON:API device resources and load selected camera state."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from typing import Literal, cast
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient

logger = logging.getLogger(__name__)


def _device_id_hash(device_id: str) -> str:
    """Return a stable short hash suitable for device diagnostics."""
    return hashlib.sha256(device_id.encode()).hexdigest()[:12]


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

    data: RingDeviceLocation | None = None


class RingDeviceRelationships(BaseModel):
    """Relationships used to group explicitly mapped Ring devices."""

    model_config = ConfigDict(strict=True, extra="ignore")

    location: RingDeviceRelationshipData | None = None


class RingDevice(BaseModel):
    """A device resource from Ring's JSON:API collection."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["devices"]
    id: str
    attributes: RingDeviceAttributes
    relationships: RingDeviceRelationships | None = Field(default_factory=RingDeviceRelationships)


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
    is_camera: bool = True


class RingCameraCandidate(BaseModel):
    """A camera confirmed by the replaceable Ring capability classifier."""

    model_config = ConfigDict(frozen=True)

    ring_device_id: str
    location_id: str
    name: str


def is_ring_camera(capabilities: object, *, device_id: str | None = None) -> bool:
    """Classify cameras using the configured replaceable capability predicate."""
    device_id_hash = _device_id_hash(device_id) if device_id else None
    if not isinstance(capabilities, Mapping):
        logger.warning(
            "ring_device_camera_classification_ambiguous",
            extra={"device_id_hash": device_id_hash, "failed_check": "capabilities_missing"},
        )
        return False
    capability_fields = cast(Mapping[str, object], capabilities)
    video = capability_fields.get("video")
    if not isinstance(video, Mapping):
        logger.warning(
            "ring_device_camera_classification_ambiguous",
            extra={"device_id_hash": device_id_hash, "failed_check": "video_capabilities_missing"},
        )
        return False
    video_fields = cast(Mapping[str, object], video)
    resolution = video_fields.get("max_resolution")
    codecs = video_fields.get("codecs")
    if type(resolution) is not int or resolution <= 0:
        logger.warning(
            "ring_device_camera_classification_ambiguous",
            extra={
                "device_id_hash": device_id_hash,
                "failed_check": "max_resolution_missing_or_invalid",
            },
        )
        return False
    if not isinstance(codecs, list) or not codecs:
        logger.warning(
            "ring_device_camera_classification_ambiguous",
            extra={"device_id_hash": device_id_hash, "failed_check": "codecs_missing_or_empty"},
        )
        return False
    codec_values = cast(list[object], codecs)
    if any(not isinstance(codec, str) or not codec.strip() for codec in codec_values):
        logger.warning(
            "ring_device_camera_classification_ambiguous",
            extra={"device_id_hash": device_id_hash, "failed_check": "codec_entry_invalid"},
        )
        return False
    return True


def discover_camera_inventory(client: RingClient) -> tuple[int, tuple[RingCameraCandidate, ...]]:
    """Fetch Ring inventory and return raw device count alongside camera candidates."""
    payload = client.request_json("GET", "/v1/devices?include=capabilities,status")
    raw_data, included = _inventory_parts(payload)
    capabilities_by_id = _capability_index(included)
    candidates: list[RingCameraCandidate] = []
    seen: set[str] = set()
    for item in raw_data:
        candidate = _camera_candidate(item, capabilities_by_id, seen)
        if candidate is not None:
            candidates.append(candidate)
    logger.info(
        "ring_device_inventory_filtered",
        extra={
            "raw_device_count": len(raw_data),
            "camera_count": len(candidates),
            "dropped_non_camera_count": len(raw_data) - len(candidates),
        },
    )
    return len(raw_data), tuple(candidates)


def discover_camera_candidates(client: RingClient) -> tuple[RingCameraCandidate, ...]:
    """Fetch Ring inventory and keep only devices accepted by the classifier."""
    _, candidates = discover_camera_inventory(client)
    return candidates


def _inventory_parts(payload: object) -> tuple[list[object], list[object]]:
    """Validate the top-level arrays of a Ring compound document."""
    if not isinstance(payload, Mapping):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid device inventory")
    fields = cast(Mapping[str, object], payload)
    raw_data = fields.get("data")
    included = fields.get("included", [])
    if not isinstance(raw_data, list) or not isinstance(included, list):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid device inventory")
    return cast(list[object], raw_data), cast(list[object], included)


def _capability_index(included: list[object]) -> dict[str, object]:
    """Index capability resources by their JSON:API IDs."""
    capabilities_by_id: dict[str, object] = {}
    for item in included:
        if isinstance(item, Mapping):
            fields = cast(Mapping[str, object], item)
            if fields.get("type") != "device-capabilities":
                continue
            item_id, attrs = fields.get("id"), fields.get("attributes")
            if isinstance(item_id, str) and isinstance(attrs, Mapping):
                capabilities_by_id[item_id] = attrs
    return capabilities_by_id


def _camera_candidate(
    item: object, capabilities_by_id: Mapping[str, object], seen: set[str]
) -> RingCameraCandidate | None:
    """Validate and classify one inventory row."""
    if not isinstance(item, Mapping):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid device inventory")
    fields = cast(Mapping[str, object], item)
    if fields.get("type") != "devices":
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid device inventory")
    device_id, attrs, relationships = (
        fields.get("id"),
        fields.get("attributes"),
        fields.get("relationships"),
    )
    if not isinstance(device_id, str) or not isinstance(attrs, Mapping):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid device inventory")
    attribute_fields = cast(Mapping[str, object], attrs)
    if relationships is not None and not isinstance(relationships, Mapping):
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid device inventory")
    relationship_fields = (
        cast(Mapping[str, object], relationships)
        if isinstance(relationships, Mapping)
        else cast(Mapping[str, object], {})
    )
    if device_id in seen:
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned duplicate device IDs")
    seen.add(device_id)
    location = relationship_fields.get("location")
    location_data = (
        cast(Mapping[str, object], location).get("data") if isinstance(location, Mapping) else None
    )
    location_id = (
        cast(Mapping[str, object], location_data).get("id")
        if isinstance(location_data, Mapping)
        else None
    )
    cap_rel = relationship_fields.get("capabilities")
    cap_data = (
        cast(Mapping[str, object], cap_rel).get("data") if isinstance(cap_rel, Mapping) else None
    )
    cap_id = (
        cast(Mapping[str, object], cap_data).get("id") if isinstance(cap_data, Mapping) else None
    )
    capabilities = capabilities_by_id.get(cap_id) if isinstance(cap_id, str) else None
    if not is_ring_camera(capabilities, device_id=device_id):
        return None
    if not isinstance(location_id, str) or not location_id:
        logger.warning(
            "ring_device_location_missing",
            extra={"device_id_hash": _device_id_hash(device_id)},
        )
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid camera resource")
    name = attribute_fields.get("name")
    if not isinstance(name, str) or not name:
        raise SureSightError("RING_INVALID_RESPONSE", "Ring returned an invalid camera resource")
    return RingCameraCandidate(ring_device_id=device_id, location_id=location_id, name=name)


def discover_cameras(
    client: RingClient,
    camera_ids: frozenset[str],
    *,
    candidates: tuple[RingCameraCandidate, ...] | None = None,
) -> tuple[DiscoveredCamera, ...]:
    """Load selected devices and details with no open local database connection."""
    inventory = discover_camera_candidates(client) if candidates is None else candidates
    devices = {camera.ring_device_id: camera for camera in inventory}
    if camera_ids.difference(devices):
        raise SureSightError(
            "RING_DEVICE_NOT_AVAILABLE",
            "A selected camera is not available in the linked Ring account",
        )
    selected = [devices[device_id] for device_id in sorted(camera_ids)]
    if len({device.location_id for device in selected}) != 1:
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


def _load_camera(client: RingClient, device: RingCameraCandidate) -> DiscoveredCamera:
    """Read status and configuration only for a selected, explicitly mapped camera."""
    escaped_id = quote(device.ring_device_id, safe="")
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
        ring_device_id=device.ring_device_id,
        location_id=device.location_id,
        name=device.name,
        power_source=power_source if power_source in {"battery", "wired"} else "battery",
        is_online=status.data.attributes.online is True,
        is_take=encryption.enabled if encryption is not None else False,
        is_camera=True,
    )


def _validate[T: BaseModel](model: type[T], payload: object, message: str) -> T:
    """Validate one untrusted Ring response without exposing its contents."""
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        raise SureSightError("RING_INVALID_RESPONSE", message) from error
