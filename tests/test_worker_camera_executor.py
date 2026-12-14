# pyright: reportPrivateUsage=false
"""Offline tests for the production camera executor's safety gates."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import cv2
import numpy as np
from services.worker.camera_contracts import CameraLookRequest
from services.worker.camera_executor import RingCameraLookExecutor, _encode_package_crop

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.bedrock_vision import VisionAnswer
from suresight_core.vision.capture_contracts import CapturedFrames
from suresight_core.vision.package_detection import package_change_qualifies
from suresight_core.vision.ring_watermark_mask import mask_ring_watermark_corners
from suresight_core.vision.settings import VisionSettings


class FixtureFrameSource:
    """Supply one local image or force the safe no-live-transport outcome."""

    def __init__(self, frame: bytes | None, event_frame: bytes | None = None) -> None:
        self.frame = frame
        self.event_frame = event_frame
        self.live_called = False
        self.latest_called = False
        self.requested_timestamps: list[int] = []

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        self.latest_called = True
        return self.frame

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        return ()

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None:
        self.requested_timestamps.append(timestamp_ms)
        return self.event_frame

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None:
        return None

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        self.live_called = True
        raise AssertionError("Unverified live capture must not be attempted")


def _jpeg() -> bytes:
    generator = np.random.default_rng(21)
    pixels = generator.integers(0, 255, size=(240, 320, 3), dtype=np.uint8)
    encoded, data = cv2.imencode(".jpg", pixels)
    if not encoded:
        raise RuntimeError("Could not encode test image")
    return data.tobytes()


def _request(question: str | None = None) -> CameraLookRequest:
    return CameraLookRequest(
        home_id=uuid4(),
        device_id=uuid4(),
        ring_device_id="fixture-camera",
        power_source="battery",
        question=question,
        crop_bbox=None,
        baseline_signature=None,
        previous_crop_digest=None,
        request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
    )


def _ring_settings() -> RingSettings:
    return cast(RingSettings, object())


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_live_transport_stays_unverified_after_fast_paths_miss() -> None:
    """Assumed: Ring live transport remains unused until its behavior is verified."""
    source = FixtureFrameSource(None)
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(stream_protocol=None),
        frame_source_factory=lambda request: source,
    )

    result = executor.look(_request())

    assert result.outcome == "skipped_live_transport_unverified"
    assert not source.live_called


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_automated_look_keeps_first_frame_as_normalized_baseline_only() -> None:
    """Assumed: Ring camera analysis uses its first fixture frame as the baseline."""
    source = FixtureFrameSource(_jpeg())
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(stream_protocol=None),
        frame_source_factory=lambda request: source,
    )

    result = executor.look(_request())

    assert result.outcome == "clear"
    assert result.baseline_signature is not None
    assert len(result.baseline_signature) == 64 * 64
    assert result.crop_digest is not None
    assert result.first_frame_bbox == (0.0, 0.0, 1.0, 1.0)


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_automated_vision_receives_masked_frame_while_source_bytes_stay_unchanged() -> None:
    """Camera checks protect captured frames (`camera-health-monitoring`)."""
    """Assumed: Ring's display stamp is excluded from in-memory camera analysis."""

    class FakeVision:
        frame: bytes | None = None

        async def answer(self, frame: bytes, question: str) -> VisionAnswer:
            self.frame = frame
            return VisionAnswer(answer="The view is clear.")

    pixels = np.random.default_rng(31).integers(0, 255, size=(240, 320, 3), dtype=np.uint8)
    cv2.putText(pixels, "RING", (2, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    encoded, buffer = cv2.imencode(".jpg", pixels)
    assert encoded
    original = buffer.tobytes()
    source_frame = original
    vision = FakeVision()
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(bedrock_enabled=True, bedrock_model_id="test-model", aws_region="us-east-1"),
        bedrock=vision,  # type: ignore[arg-type]
    )

    result = executor._analyze(
        CapturedFrames((source_frame,), "latest_in_range"),
        _request(question="What changed?"),
    )

    assert result.outcome == "completed"
    assert vision.frame == mask_ring_watermark_corners(original)
    assert vision.frame != original
    assert source_frame == original


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_event_visual_check_uses_only_the_event_associated_frame() -> None:
    """Assumed: event visual checks never substitute a latest camera frame."""
    event_time = datetime(2026, 12, 1, tzinfo=UTC)
    source = FixtureFrameSource(_jpeg(), _jpeg())
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(stream_protocol=None),
        frame_source_factory=lambda request: source,
    )

    result = executor.look(replace(_request(), event_timestamp=event_time))

    assert result.outcome == "clear"
    assert source.requested_timestamps == [int(event_time.timestamp() * 1000)]
    assert not source.latest_called


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_event_visual_check_returns_unclear_when_associated_frame_is_absent() -> None:
    """OpenSpec task 3.2: a missing event frame cannot fall back to a later image."""
    event_time = datetime(2026, 12, 1, tzinfo=UTC)
    source = FixtureFrameSource(_jpeg(), event_frame=None)
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(stream_protocol=None),
        frame_source_factory=lambda request: source,
    )

    result = executor.look(replace(_request(), event_timestamp=event_time))

    assert result.outcome == "UNCLEAR"
    assert "No frame associated" in result.summary
    assert source.requested_timestamps == [int(event_time.timestamp() * 1000)]
    assert not source.latest_called


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_package_capture_uses_only_the_event_associated_timestamp() -> None:
    """Assumed: Ring event media can be requested at its provider timestamp."""
    event_time = datetime(2026, 12, 1, tzinfo=UTC)
    source = FixtureFrameSource(_jpeg())
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(stream_protocol=None),
        frame_source_factory=lambda request: source,
    )
    request = replace(
        _request(),
        crop_bbox=(0.0, 0.0, 1.0, 1.0),
        event_timestamp=event_time,
    )

    result = executor.capture_package_crop(request)

    assert result.outcome == "UNCLEAR"
    assert source.requested_timestamps == [int(event_time.timestamp() * 1000)]


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_package_capture_without_a_parseable_event_timestamp_uses_no_fallback() -> None:
    """Assumed: missing Ring timestamps cannot select an unrelated frame."""
    source = FixtureFrameSource(_jpeg())
    executor = RingCameraLookExecutor(
        "postgresql://test.invalid/suresight",
        _ring_settings(),
        VisionSettings(stream_protocol=None),
        frame_source_factory=lambda request: source,
    )

    result = executor.capture_package_crop(
        CameraLookRequest(
            home_id=uuid4(),
            device_id=uuid4(),
            ring_device_id="fixture-camera",
            power_source="battery",
            question=None,
            crop_bbox=(0.0, 0.0, 1.0, 1.0),
            baseline_signature=None,
            previous_crop_digest=None,
            request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
        )
    )

    assert result.outcome == "UNCLEAR"
    assert source.requested_timestamps == []


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_package_crop_change_gate_ignores_pixels_outside_configured_drop_zone() -> None:
    """OpenSpec package-waiting / Require package-area change before classification."""
    baseline = np.full((128, 128, 3), 80, dtype=np.uint8)
    outside_change = baseline.copy()
    outside_change[4:20, 4:20] = 230
    inside_change = baseline.copy()
    inside_change[52:76, 52:76] = 230
    box = (0.25, 0.25, 0.75, 0.75)

    baseline_crop = _encode_package_crop(_jpeg_from_pixels(baseline), box, "baseline")
    outside_crop = _encode_package_crop(_jpeg_from_pixels(outside_change), box, "outside")
    inside_crop = _encode_package_crop(_jpeg_from_pixels(inside_change), box, "inside")

    assert baseline_crop.crop_signature is not None
    assert outside_crop.crop_signature == baseline_crop.crop_signature
    assert inside_crop.crop_signature is not None
    assert package_change_qualifies(inside_crop.crop_signature, baseline_crop.crop_signature)


def _jpeg_from_pixels(pixels: np.ndarray) -> bytes:
    encoded, data = cv2.imencode(".jpg", pixels)
    if not encoded:
        raise RuntimeError("Could not encode test image")
    return data.tobytes()
