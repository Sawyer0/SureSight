"""Validated request and response contract for Ring account linking."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from suresight_core.ring.linking import SyncedCamera
from suresight_core.ring.oauth import RING_NONCE_PATTERN

NONCE_WINDOW_MS = 600_000


class LinkRequest(BaseModel):
    """User-confirmed target home and explicitly mapped Ring camera IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    time: int = Field(ge=0)
    nonce: str
    home_id: UUID
    camera_device_ids: list[str] = Field(min_length=1)


class CameraCandidatesRequest(BaseModel):
    """Authenticated home and Ring nonce used to load eligible cameras."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    time: int = Field(ge=0)
    nonce: str
    home_id: UUID


class RingPasswordlessSessionRequest(BaseModel):
    """Ring Appstore nonce used to establish the matching browser session."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    time: int = Field(ge=0)
    nonce: str = Field(pattern=RING_NONCE_PATTERN)


class CameraCandidate(BaseModel):
    """One selectable Ring camera and its current subscription coverage."""

    model_config = ConfigDict(frozen=True)

    device_id: str
    name: str
    location_id: str
    subscription_covered: bool


class CameraCandidatesResponse(BaseModel):
    """Camera candidates exposed to the verified account holder."""

    cameras: list[CameraCandidate]


class ManagedCameraCandidate(CameraCandidate):
    """One discovered camera, current Ring coverage, and SureSight mapping state."""

    added_to_suresight: bool
    subscription_covered: bool


class ManagedCameraCandidatesResponse(BaseModel):
    """Discovered cameras for an active Ring link, including uncovered devices."""

    cameras: list[ManagedCameraCandidate]


class AddCameraRequest(BaseModel):
    """One holder-selected camera to add to an existing Ring link."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    device_id: str = Field(min_length=1)


def validate_link_request(body: LinkRequest, now: datetime) -> None:
    """Reject expired nonce timestamps and duplicate explicit camera mappings."""
    validate_link_timestamp(body.time, now)
    if len(set(body.camera_device_ids)) != len(body.camera_device_ids):
        raise HTTPException(status_code=422, detail="Camera device IDs must be unique")


def validate_link_timestamp(time_ms: int, now: datetime) -> None:
    """Reject Ring timestamps outside the documented past-only nonce window."""
    delta_ms = int(now.timestamp() * 1000) - time_ms
    if delta_ms < 0 or delta_ms > NONCE_WINDOW_MS:
        raise HTTPException(status_code=400, detail="Ring link nonce has expired")


def link_response(
    link_id: UUID,
    synced: tuple[SyncedCamera, ...],
    integration_status: str,
) -> dict[str, object]:
    """Build the /link response without exposing Ring resource IDs."""
    if integration_status not in {"completed", "pending"}:
        raise ValueError("Ring integration status must be completed or pending")
    return {
        "status": "active",
        "link_id": str(link_id),
        "camera_ids": [str(camera.id) for camera in synced],
        "integration_status": integration_status,
    }
