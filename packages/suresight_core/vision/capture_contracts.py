"""Typed contracts and request records for camera media capture."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

BATTERY_CAPTURE_TIMEOUT_SECONDS = 30
WIRED_CAPTURE_TIMEOUT_SECONDS = 60
MAX_IMAGE_RANGE = timedelta(hours=24)


class CapturePower(StrEnum):
    """Power classes used to bound live stream capture duration."""

    BATTERY = "battery"
    WIRED = "wired"


class FrameSource(Protocol):
    """Injectable boundary for Ring media and a fixture source in tests."""

    async def latest_in_range(
        self, device_id: str, start: datetime, end: datetime
    ) -> bytes | None: ...

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]: ...

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None: ...

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None: ...

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]: ...


class LiveStreamUrlProvider(Protocol):
    """Provide a pre-authorized live stream URL from the Ring live-session flow."""

    def url_for(self, device_id: str, protocol: str) -> str: ...


class CaptureRequest(BaseModel):
    """Validated request window and stream metadata for one camera look."""

    model_config = ConfigDict(frozen=True, strict=True)

    device_id: str
    since: datetime
    power: CapturePower
    stream_protocol: str | None
    recorded_at_ms: int | None = None
    live_transport_verified: bool = False


@dataclass(frozen=True)
class CapturedFrames:
    """Frame bytes held only in process memory, with source provenance."""

    frames: tuple[bytes, ...]
    source: str
    timestamp_ms: int | None = None
