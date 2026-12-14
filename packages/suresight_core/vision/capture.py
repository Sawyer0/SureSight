"""Bounded camera capture orchestration with Ring's read-only media fast path."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.capture_contracts import (
    BATTERY_CAPTURE_TIMEOUT_SECONDS,
    MAX_IMAGE_RANGE,
    WIRED_CAPTURE_TIMEOUT_SECONDS,
    CapturedFrames,
    CapturePower,
    CaptureRequest,
    FrameSource,
)
from suresight_core.vision.ffmpeg_capture import extract_video_frames

MAX_CONCURRENT_CAPTURES = 3
_CAPTURE_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_CAPTURES)


class _TimestampedImageSource(Protocol):
    async def latest_in_range_with_timestamp(
        self, device_id: str, start: datetime, end: datetime
    ) -> tuple[bytes | None, int | None]: ...

    async def at_timestamp_with_timestamp(
        self, device_id: str, timestamp_ms: int
    ) -> tuple[bytes | None, int | None]: ...


async def capture_frames(source: FrameSource, request: CaptureRequest) -> CapturedFrames:
    """Try recent Ring media before a bounded live stream capture.

    The source is injected so tests can use local frame bytes. RTSPS and WHEP
    transport behavior remains ``assumed`` until verified against the Ring kit.
    """
    _validate_request(request)
    async with _CAPTURE_SEMAPHORE:
        current_time = datetime.now(UTC)
        start = max(request.since.astimezone(UTC), current_time - MAX_IMAGE_RANGE)
        timestamp_ms: int | None = None
        timestamped_method = getattr(source, "latest_in_range_with_timestamp", None)
        if callable(timestamped_method):
            latest, timestamp_ms = await cast(
                _TimestampedImageSource, source
            ).latest_in_range_with_timestamp(request.device_id, start, current_time)
        else:
            latest = await _try_latest_image(source, request.device_id, start, current_time)
        if latest is not None:
            return CapturedFrames((latest,), "latest_in_range", timestamp_ms)
        event_frame = await _try_event_image(source, request.device_id, start)
        if event_frame is not None:
            image, timestamp_ms = event_frame
            return CapturedFrames((image,), "event_history", timestamp_ms)
        recorded_frames = await _try_recorded_video(source, request)
        if recorded_frames is not None:
            return recorded_frames

        if not request.live_transport_verified:
            transport_name = (
                request.stream_protocol.upper()
                if request.stream_protocol is not None
                else "Live camera transport"
            )
            raise SureSightError(
                "LIVE_TRANSPORT_UNVERIFIED",
                f"{transport_name} capture is assumed and requires Ring kit verification",
            )
        if request.stream_protocol is None:
            raise SureSightError(
                "LIVE_TRANSPORT_UNVERIFIED",
                "Live camera capture requires an explicitly configured stream protocol",
            )
        timeout = (
            BATTERY_CAPTURE_TIMEOUT_SECONDS
            if request.power is CapturePower.BATTERY
            else WIRED_CAPTURE_TIMEOUT_SECONDS
        )
        try:
            frames = await asyncio.wait_for(
                source.live_frames(
                    request.device_id,
                    protocol=request.stream_protocol,
                    timeout_seconds=timeout,
                ),
                timeout=timeout,
            )
        except TimeoutError as error:
            raise SureSightError(
                "DEVICE_OFFLINE", "Camera capture exceeded its time limit"
            ) from error
        if not frames:
            raise SureSightError("DEVICE_OFFLINE", "Camera did not provide any frames")
        return CapturedFrames(frames, "live_stream")


async def image_at_timestamp_with_metadata(
    source: FrameSource, device_id: str, timestamp_ms: int
) -> tuple[bytes | None, int | None]:
    """Fetch one image and return only a timestamp reported by Ring itself."""
    timestamped_method = getattr(source, "at_timestamp_with_timestamp", None)
    if callable(timestamped_method):
        return await cast(_TimestampedImageSource, source).at_timestamp_with_timestamp(
            device_id, timestamp_ms
        )
    return await source.at_timestamp(device_id, timestamp_ms), None


async def _try_latest_image(
    source: FrameSource, device_id: str, start: datetime, end: datetime
) -> bytes | None:
    """Read the latest image, treating only documented absence/consent errors as misses."""
    try:
        return await source.latest_in_range(device_id, start, end)
    except SureSightError as error:
        if error.code in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
            return None
        raise


async def _try_event_image(
    source: FrameSource, device_id: str, start: datetime
) -> tuple[bytes, int | None] | None:
    """Use the newest authorized event timestamp to find a decodeable frame."""
    try:
        event_times = await source.event_history(device_id, start)
    except SureSightError as error:
        if error.code == "TIME_RANGE_NOT_AUTHORIZED":
            return None
        raise
    for timestamp_ms in sorted(event_times, reverse=True):
        try:
            image, captured_timestamp_ms = await image_at_timestamp_with_metadata(
                source, device_id, timestamp_ms
            )
        except SureSightError as error:
            if error.code not in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
                raise
            continue
        if image is not None:
            return image, captured_timestamp_ms
    return None


async def _try_recorded_video(
    source: FrameSource, request: CaptureRequest
) -> CapturedFrames | None:
    """Extract bounded keyframes from a requested recorded MP4 when available."""
    if request.recorded_at_ms is None:
        return None
    try:
        video = await source.recorded_mp4(request.device_id, request.recorded_at_ms)
    except SureSightError as error:
        if error.code in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
            return None
        raise
    if video is None:
        return None
    frames = await extract_video_frames(video)
    if not frames:
        return None
    return CapturedFrames(frames, "recorded_mp4", request.recorded_at_ms)


def _validate_request(request: CaptureRequest) -> None:
    """Reject unsafe time windows and unverified transport names explicitly."""
    if not request.device_id:
        raise ValueError("device_id is required")
    if request.since.tzinfo is None or request.since.utcoffset() is None:
        raise ValueError("since must be timezone-aware")
    if request.stream_protocol is not None and request.stream_protocol.lower() not in {
        "rtsps",
        "whep",
    }:
        raise ValueError("stream_protocol must be RTSPS or WHEP")
    if request.since > datetime.now(UTC) + timedelta(seconds=5):
        raise ValueError("since cannot be in the future")
