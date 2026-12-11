"""Offline tests for the production camera executor's safety gates."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import uuid4

import cv2
import numpy as np
from services.worker.camera_contracts import CameraLookRequest
from services.worker.camera_executor import RingCameraLookExecutor

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.settings import VisionSettings


class FixtureFrameSource:
    """Supply one local image or force the safe no-live-transport outcome."""

    def __init__(self, frame: bytes | None) -> None:
        self.frame = frame
        self.live_called = False

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        return self.frame

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        return ()

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None:
        return None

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
