"""Durable worker camera domain behavior."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CameraLookRequest:
    """Validated camera and stored watch context for one capture request."""

    home_id: UUID
    device_id: UUID
    ring_device_id: str
    power_source: str
    question: str | None
    crop_bbox: tuple[float, float, float, float] | None
    baseline_signature: bytes | None
    previous_crop_digest: str | None
    request_id: str
    package_reference_signature: bytes | None = None
    event_timestamp: datetime | None = None


@dataclass(frozen=True, slots=True)
class CameraLookResult:
    """Privacy-safe result and compact signatures returned by the vision pipeline."""

    outcome: str
    summary: str
    baseline_signature: bytes | None
    crop_digest: str | None
    first_frame_bbox: tuple[float, float, float, float] | None
    answer: str | None = None
    frame_too_dark: bool = False


class CameraLookExecutor(Protocol):
    """Run the configured capture, OpenCV, and optional Bedrock pipeline."""

    def look(self, request: CameraLookRequest) -> CameraLookResult:
        """Capture and analyze a camera without persisting an undelivered frame."""
        ...
