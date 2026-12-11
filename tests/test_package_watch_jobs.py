# pyright: reportPrivateUsage=false
"""OpenSpec: alexa-virtual-sensors task 3.5 Package Waiting requirements."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from services.worker.package_watch_jobs import (
    PackageCropResult,
    PackageDetector,
    _classify_package_crop,
    _eligibility_status,
    _mark_unconfirmed_if_due,
    _PackageCamera,
    _persist_classification,
    _prepare_package_camera,
)

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.webhook_followups import _package_motion_trigger
from suresight_core.vision.package_detection import PackageClassification


class FakeConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def execute(self, query: str, params: object = None) -> FakeConnection:
        self.calls.append((query, params))
        return self

    @contextmanager
    def transaction(self):
        yield self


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


def test_unchanged_healthy_crop_refreshes_confirmation_timestamp() -> None:
    connection = FakeConnection()
    camera = _camera(confirmed=datetime(2026, 12, 1, tzinfo=UTC))
    now = datetime(2026, 12, 2, 1, tzinfo=UTC)
    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear_no_change", camera.crop_digest, None),
        "scheduled",
        now,
        cast(PackageDetector, FakeDetector(PackageClassification.NO_PACKAGE)),
    )
    assert result is None
    assert status == "skipped_unchanged_crop"
    query, params = connection.calls[-1]
    assert "package_last_confirmed_at = CASE WHEN %s = 'UNCHANGED'" in query
    assert cast(tuple[object, ...], params)[4] == now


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


@pytest.mark.parametrize("outcome", ["CAMERA_CANT_SEE", "CAMERA_MOVED"])
def test_quality_failure_skips_one_run_then_allows_a_recovery_probe(
    outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import services.worker.package_watch_jobs as jobs

    camera = replace(_camera(), encryption_mode="none", last_look_outcome=outcome)
    connection = FakeConnection()

    def load_camera(
        _connection: Connection[tuple[object, ...]], _device_id: UUID, _home_id: UUID
    ) -> _PackageCamera:
        return camera

    def keep_package_state(
        _connection: Connection[tuple[object, ...]], _camera: _PackageCamera, _now: datetime
    ) -> None:
        return None

    monkeypatch.setattr(jobs, "_load_package_camera", load_camera)
    monkeypatch.setattr(jobs, "_mark_unconfirmed_if_due", keep_package_state)

    prepared, skipped = _prepare_package_camera(
        cast(Connection[tuple[object, ...]], connection),
        camera.id,
        camera.home_id,
        "scheduled",
        datetime(2026, 12, 2, tzinfo=UTC),
    )

    assert prepared is None
    assert skipped == "skipped_last_look_quality_failure"
    assert "package_last_look_outcome = NULL" in connection.calls[-1][0]
    assert _eligibility_status(replace(camera, last_look_outcome=None), "scheduled") is None


def test_disabled_package_watch_does_not_require_confirmation_anchor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import services.worker.package_watch_jobs as jobs

    camera = replace(_camera(), enabled=False, watch_enabled_at=None)

    def load_camera(
        _connection: Connection[tuple[object, ...]], _device_id: UUID, _home_id: UUID
    ) -> _PackageCamera:
        return camera

    monkeypatch.setattr(jobs, "_load_package_camera", load_camera)
    marker_called = False

    def mark_unconfirmed(*_args: object) -> None:
        nonlocal marker_called
        marker_called = True

    monkeypatch.setattr(jobs, "_mark_unconfirmed_if_due", mark_unconfirmed)
    prepared, skipped = _prepare_package_camera(
        cast(Connection[tuple[object, ...]], FakeConnection()),
        camera.id,
        camera.home_id,
        "scheduled",
        datetime(2026, 12, 2, tzinfo=UTC),
    )
    assert prepared is None
    assert skipped == "skipped_package_watch_disabled"
    assert marker_called is False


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
@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_ring_subtype_selects_package_delivery_cooldown_bypass(
    sub_type: str | None, expected: str
) -> None:
    """Assumed: Ring subtypes map package deliveries to the watch trigger class."""
    assert _package_motion_trigger({"data": {"attributes": {"sub_type": sub_type}}}) == expected
