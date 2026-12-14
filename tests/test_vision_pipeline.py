from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast

import cv2
import numpy as np
import pytest
from numpy.typing import NDArray

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.capture import capture_frames
from suresight_core.vision.capture_contracts import (
    CapturedFrames,
    CapturePower,
    CaptureRequest,
)
from suresight_core.vision.ffmpeg_capture import split_jpeg_stream
from suresight_core.vision.lens_check import LensOutcome, check_frame
from suresight_core.vision.ring_watermark_mask import (
    RING_STAMP_LEFT_WIDTH_RATIO,
    RING_STAMP_RIGHT_WIDTH_RATIO,
    RING_STAMP_TOP_HEIGHT_RATIO,
    mask_ring_watermark_corners,
)


class FixtureFrameSource:
    def __init__(self, frame: bytes) -> None:
        self.frame = frame
        self.calls: list[str] = []

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        self.calls.append("latest")
        return self.frame

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        self.calls.append("events")
        return (1_800_000_000_000,)

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None:
        self.calls.append("timestamp")
        return self.frame

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None:
        self.calls.append("video")
        return None

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        self.calls.append("live")
        return (self.frame,)


def _jpeg(image: NDArray[np.uint8]) -> bytes:
    encoded, buffer = cv2.imencode(".jpg", image)
    assert encoded
    return buffer.tobytes()


def _request() -> CaptureRequest:
    return CaptureRequest(
        device_id="camera-1",
        since=datetime.now(UTC) - timedelta(minutes=2),
        power=CapturePower.BATTERY,
        stream_protocol="rtsps",
    )


def test_split_jpeg_stream_returns_only_complete_frames() -> None:
    frames = split_jpeg_stream(
        b"prefix\xff\xd8first\xff\xd9middle\xff\xd8second\xff\xd9tail\xff\xd8partial"
    )

    assert frames == (b"\xff\xd8first\xff\xd9", b"\xff\xd8second\xff\xd9")


def test_ring_corner_mask_changes_stamp_regions_and_preserves_center() -> None:
    """Camera checks protect captured frames (`camera-health-monitoring`)."""
    image = np.full((360, 640, 3), 110, dtype=np.uint8)
    cv2.putText(image, "RING", (5, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(image, "DEVICE 2026", (490, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
    original = cv2.imdecode(np.frombuffer(_jpeg(image), dtype=np.uint8), cv2.IMREAD_COLOR)

    masked_bytes = mask_ring_watermark_corners(_jpeg(image))
    masked = cv2.imdecode(np.frombuffer(masked_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert original is not None
    assert masked is not None

    top = round(image.shape[0] * RING_STAMP_TOP_HEIGHT_RATIO)
    left = round(image.shape[1] * RING_STAMP_LEFT_WIDTH_RATIO)
    right = round(image.shape[1] * RING_STAMP_RIGHT_WIDTH_RATIO)
    assert np.any(cv2.absdiff(original[:top, :left], masked[:top, :left]) != 0)
    assert np.any(cv2.absdiff(original[:top, -right:], masked[:top, -right:]) != 0)
    center = (image.shape[0] // 2, image.shape[1] // 2)
    center_diff = cast(NDArray[np.uint8], cv2.absdiff(original[center], masked[center]))
    assert np.all(center_diff <= 3)


@pytest.mark.asyncio
async def test_capture_uses_image_download_before_other_sources() -> None:
    source = FixtureFrameSource(b"jpeg-fixture")

    captured = await capture_frames(source, _request())

    assert captured == CapturedFrames((b"jpeg-fixture",), "latest_in_range")
    assert source.calls == ["latest"]


@pytest.mark.asyncio
async def test_capture_keeps_exact_timestamp_from_media_response() -> None:
    class TimestampedSource(FixtureFrameSource):
        async def latest_in_range_with_timestamp(
            self, device_id: str, start: datetime, end: datetime
        ) -> tuple[bytes, int]:
            self.calls.append("latest_with_timestamp")
            return self.frame, 1_800_000_000_123

    source = TimestampedSource(b"ring-image")

    captured = await capture_frames(source, _request())

    assert captured == CapturedFrames((b"ring-image",), "latest_in_range", 1_800_000_000_123)
    assert source.calls == ["latest_with_timestamp"]


@pytest.mark.asyncio
async def test_capture_falls_back_from_missing_image_to_event_timestamp() -> None:
    class EventSource(FixtureFrameSource):
        async def latest_in_range(
            self, device_id: str, start: datetime, end: datetime
        ) -> bytes | None:
            self.calls.append("latest")
            raise SureSightError("MEDIA_NOT_FOUND", "No media")

    source = EventSource(b"event-fixture")

    captured = await capture_frames(source, _request())

    assert captured.source == "event_history"
    assert captured.timestamp_ms is None
    assert source.calls == ["latest", "events", "timestamp"]


@pytest.mark.asyncio
async def test_event_timestamp_comes_from_ring_media_response_header() -> None:
    class TimestampedEventSource(FixtureFrameSource):
        async def latest_in_range(
            self, device_id: str, start: datetime, end: datetime
        ) -> bytes | None:
            return None

        async def at_timestamp_with_timestamp(
            self, device_id: str, timestamp_ms: int
        ) -> tuple[bytes, int]:
            self.calls.append("timestamp_with_metadata")
            return self.frame, 1_800_000_000_123

    source = TimestampedEventSource(b"ring-event-image")

    captured = await capture_frames(source, _request())

    assert captured.timestamp_ms == 1_800_000_000_123
    assert source.calls == ["events", "timestamp_with_metadata"]


@pytest.mark.asyncio
async def test_capture_fails_clearly_until_live_transport_is_kit_verified() -> None:
    class NoMediaSource(FixtureFrameSource):
        async def latest_in_range(
            self, device_id: str, start: datetime, end: datetime
        ) -> bytes | None:
            return None

        async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
            return ()

    with pytest.raises(SureSightError, match="requires Ring kit verification") as raised:
        await capture_frames(NoMediaSource(b"fixture"), _request())

    assert raised.value.code == "LIVE_TRANSPORT_UNVERIFIED"


def test_lens_check_emits_baseline_and_detects_changed_crop() -> None:
    pattern = np.indices((128, 128)).sum(axis=0) % 2
    image = np.where(pattern == 0, 50, 210).astype(np.uint8)
    image = cast(NDArray[np.uint8], cv2.cvtColor(image, cv2.COLOR_GRAY2BGR))
    first = check_frame(_jpeg(image), crop_bbox=(0.1, 0.1, 0.9, 0.9))

    changed = image.copy()
    cv2.rectangle(changed, (40, 40), (80, 80), (255, 255, 255), thickness=-1)
    second = check_frame(
        _jpeg(changed),
        baseline_signature=first.baseline_signature,
        previous_crop_digest=first.crop_digest,
        crop_bbox=(0.1, 0.1, 0.9, 0.9),
    )

    assert first.outcome is LensOutcome.CLEAR
    assert first.meaningful_change
    assert second.outcome is LensOutcome.CLEAR
    assert second.meaningful_change


def test_lens_check_reports_blackout_as_camera_cant_see() -> None:
    """OpenSpec task 3.2: distinguish a dark frame for Needs Light state."""
    dark = np.zeros((128, 128, 3), dtype=np.uint8)
    result = check_frame(_jpeg(dark))

    assert result.outcome is LensOutcome.CAMERA_CANT_SEE
    assert not result.meaningful_change
    assert result.frame_too_dark


def test_lens_check_reports_moved_camera_against_baseline() -> None:
    pattern = (np.indices((128, 128)).sum(axis=0) // 16) % 2
    first_image = np.where(pattern == 0, 50, 210).astype(np.uint8)
    second_image = np.roll(first_image, 8, axis=1)
    first = check_frame(
        _jpeg(cast(NDArray[np.uint8], cv2.cvtColor(first_image, cv2.COLOR_GRAY2BGR)))
    )
    second = check_frame(
        _jpeg(cast(NDArray[np.uint8], cv2.cvtColor(second_image, cv2.COLOR_GRAY2BGR))),
        baseline_signature=first.baseline_signature,
    )

    assert second.outcome is LensOutcome.CAMERA_MOVED
