"""Validated request and response contract for Ring account linking."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.linking import SyncedCamera

NONCE_WINDOW_MS = 600_000


class LinkRequest(BaseModel):
    """User-confirmed target home and explicitly mapped Ring camera IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    time: int = Field(ge=0)
    nonce: str
    home_id: UUID
    camera_device_ids: list[str] = Field(min_length=1)


def validate_link_request(body: LinkRequest, now: datetime) -> None:
    """Reject expired nonce timestamps and duplicate explicit camera mappings."""
    if abs(int(now.timestamp() * 1000) - body.time) > NONCE_WINDOW_MS:
        raise HTTPException(status_code=400, detail="Ring link nonce has expired")
    if len(set(body.camera_device_ids)) != len(body.camera_device_ids):
        raise HTTPException(status_code=422, detail="Camera device IDs must be unique")


def ring_link_http_error(error: SureSightError) -> HTTPException:
    """Map stable Ring domain codes to explicit HTTP response classes."""
    if error.code in {"CONFLICT", "RING_LINK_BROKEN"}:
        status_code = 409
    elif error.code in {"VALIDATION", "RING_DEVICE_NOT_AVAILABLE"}:
        status_code = 422
    elif error.code == "FORBIDDEN_ROLE":
        status_code = 403
    elif error.code == "RING_UNAVAILABLE":
        status_code = 503
    else:
        status_code = 502
    return HTTPException(status_code=status_code, detail=str(error))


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
