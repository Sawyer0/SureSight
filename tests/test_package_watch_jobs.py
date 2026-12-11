# pyright: reportPrivateUsage=false
"""OpenSpec: alexa-virtual-sensors task 3.5 Package Waiting requirements."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection
from services.worker.package_watch_jobs import (
    PackageCropResult,
    PackageDetector,
    _classify_package_crop,
    _mark_unconfirmed_if_due,
    _PackageCamera,
    _persist_classification,
)

from suresight_core.ring.webhook_followups import _package_motion_trigger
from suresight_core.vision.package_detection import PackageClassification


class FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def execute(self, query: str, params: object = None) -> FakeConnection:
        self.calls.append((query, params))
        return self


class FakeDetector:
    def __init__(self, result: PackageClassification | Exception) -> None:
        self.result = result
        self.frames: list[bytes] = []
        self.delivery_flags: list[bool] = []

    def classify(self, frame: bytes, *, package_delivery: bool = False) -> PackageClassification:
        self.frames.append(frame)
        self.delivery_flags.append(package_delivery)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _camera(
    *,
    present: bool = False,
    clears: int = 0,
    confirmed: datetime | None = None,
    enabled_at: datetime | None = None,
    digest: str | None = "old-digest",
) -> _PackageCamera:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    return _PackageCamera(
        id=uuid4(),
        home_id=uuid4(),
        ring_device_id="ring-device",
        power_source="wired",
        is_online=True,
        encryption_mode="encrypted",
        enabled=True,
        crop_bbox=(0.1, 0.1, 0.9, 0.9),
        baseline_signature=None,
        crop_digest=digest,
        package_present=present,
        consecutive_clear=clears,
        last_confirmed_at=confirmed,
        last_motion_look_at=None,
        last_look_outcome=None,
        watch_enabled_at=enabled_at or now,
        last_look_at=None,
        timezone="UTC",
    )


def test_package_delivery_bypasses_detector_prefilter_and_crop_diff_skips_detector() -> None:
    connection = FakeConnection()
    camera = _camera()
    detector = FakeDetector(PackageClassification.PACKAGE_PRESENT)
    frame = b"cropped-jpeg-in-memory"
    classification, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "new-digest", frame),
        "package_delivery",
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, detector),
    )
    assert classification is PackageClassification.PACKAGE_PRESENT
    assert status == "classified"
    assert detector.frames == [frame]
    assert detector.delivery_flags == [True]

    same_detector = FakeDetector(PackageClassification.NO_PACKAGE)
    classification, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", camera.crop_digest, frame),
        "scheduled",
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, same_detector),
    )
    assert classification is None
    assert status == "skipped_unchanged_crop"
    assert same_detector.frames == []


def test_no_package_requires_two_consecutive_definite_results_to_close() -> None:
    connection = FakeConnection()
    camera = _camera(present=True)
    first_state = _persist_classification(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "digest-1", b"frame"),
        PackageClassification.NO_PACKAGE,
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert first_state == (True, 1)

    next_camera = _camera(present=first_state[0], clears=first_state[1])
    second_state = _persist_classification(
        cast(Connection[tuple[object, ...]], connection),
        next_camera,
        PackageCropResult("clear", "digest-2", b"frame"),
        PackageClassification.NO_PACKAGE,
        datetime(2026, 12, 1, 0, 15, tzinfo=UTC),
    )
    assert second_state == (False, 2)


def test_unclear_and_quality_failures_hold_package_state() -> None:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    camera = _camera(present=True)
    connection = FakeConnection()
    detector = FakeDetector(PackageClassification.UNCLEAR)
    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "new-digest", b"frame"),
        "motion",
        now,
        cast(PackageDetector, detector),
    )
    assert result is None
    assert status == "held_unclear"
    assert camera.package_present is True
    params = cast(tuple[object, ...], connection.calls[-1][1])
    assert params[2] == "UNCLEAR"

    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("CAMERA_MOVED", None, None),
        "motion",
        now,
        cast(PackageDetector, detector),
    )
    assert result is None
    assert status == "camera_moved"
    assert camera.package_present is True


def test_detector_error_records_hold_without_state_change() -> None:
    connection = FakeConnection()
    detector = FakeDetector(RuntimeError("model unavailable"))
    with pytest.raises(RuntimeError, match="model unavailable"):
        _classify_package_crop(
            cast(Connection[tuple[object, ...]], connection),
            _camera(present=True),
            PackageCropResult("clear", "new-digest", b"frame"),
            "scheduled",
            datetime(2026, 12, 1, tzinfo=UTC),
            cast(PackageDetector, detector),
        )
    params = cast(tuple[object, ...], connection.calls[-1][1])
    assert params[2] == "ERROR"


def test_cannot_confirm_is_written_after_24_hours_without_confirmation() -> None:
    enabled_at = datetime(2026, 12, 1, tzinfo=UTC)
    connection = FakeConnection()
    _mark_unconfirmed_if_due(
        cast(Connection[tuple[object, ...]], connection),
        _camera(enabled_at=enabled_at),
        enabled_at + timedelta(hours=24),
    )
    assert "package_last_look_outcome = 'CANT_CONFIRM'" in connection.calls[-1][0]


@pytest.mark.parametrize(
    ("sub_type", "expected"),
    [("package_delivery", "package_delivery"), ("motion", "motion"), (None, "motion")],
)
def test_ring_subtype_selects_package_delivery_cooldown_bypass(
    sub_type: str | None, expected: str
) -> None:
    assert _package_motion_trigger({"data": {"attributes": {"sub_type": sub_type}}}) == expected
