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
from services.worker.camera_executor import (
    RingCameraLookExecutor,
    _encode_package_crop,
    _package_crop_result,
)

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.bedrock_vision import VisionAnswer
from suresight_core.vision.capture_contracts import CapturedFrames
from suresight_core.vision.package_detection import (
    package_change_qualifies,
    package_change_region,
    package_crop_signature,
)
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
def test_package_crop_uses_full_frame_when_change_region_is_unclear() -> None:
    """A missing localized change must keep the whole image available for classification."""
    frame = _jpeg()
    masked_frame = mask_ring_watermark_corners(frame)
    request = replace(
        _request(),
        package_reference_signature=package_crop_signature(masked_frame),
    )

    result = _package_crop_result(CapturedFrames((frame,), "event_history", 1), request)

    assert result.outcome == "clear"
    assert result.frame == masked_frame
    assert result.full_frame_fallback is True


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_package_crop_uses_the_automatically_detected_change_region() -> None:
    """A localized package-sized change selects its own analysis region."""
    baseline = np.full((128, 128, 3), 80, dtype=np.uint8)
    changed = baseline.copy()
    changed[52:76, 52:76] = 230
    baseline_signature = package_crop_signature(_jpeg_from_pixels(baseline))
    changed_frame = _jpeg_from_pixels(changed)
    changed_signature = package_crop_signature(changed_frame)

    region = package_change_region(changed_signature, baseline_signature)

    assert region is not None
    assert package_change_qualifies(changed_signature, baseline_signature)
    result = _encode_package_crop(changed_frame, region, "changed")
    assert result.frame is not None
    assert result.crop_signature is not None


def _jpeg_from_pixels(pixels: np.ndarray) -> bytes:
    encoded, data = cv2.imencode(".jpg", pixels)
    if not encoded:
        raise RuntimeError("Could not encode test image")
    return data.tobytes()
