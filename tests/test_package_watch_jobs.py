# pyright: reportPrivateUsage=false
"""OpenSpec: package-waiting / Apply package-look resource and quality gates."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from services.worker.camera_contracts import CameraLookRequest
from services.worker.package_watch_jobs import (
    PackageCropResult,
    PackageDetector,
    _classify_package_crop,
    _eligibility_status,
    _event_timestamp,
    _mark_unconfirmed_if_due,
    _PackageCamera,
    _persist_classification,
    _prepare_package_camera,
    dispatch_package_delivery,
    dispatch_package_watch,
    package_subtype_eligible,
)
from services.worker.settings import Settings
from services.worker.watch_state import BATTERY_WATCH_LIMIT, WatchLimitReached

from suresight_core.billing.coverage import DeviceCoverage
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.vision.package_detection import PackageClassification


class FakeConnection:
    def __init__(self, package_wait_hours: int = 3) -> None:
        self.calls: list[tuple[str, object]] = []
        self.package_wait_hours = package_wait_hours

    def execute(self, query: str, params: object = None) -> FakeConnection:
        self.calls.append((query, params))
        return self

    def fetchone(self) -> tuple[int] | None:
        query, _params = self.calls[-1]
        if "SELECT package_wait_hours FROM app.homes" in query:
            return (self.package_wait_hours,)
        return None

    @contextmanager
    def transaction(self):
        yield self


@pytest.fixture(autouse=True)
def covered_test_cameras(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep package job unit tests focused on package behavior, not coverage SQL."""

    def covered(_connection: object, _device_id: UUID, now: datetime) -> DeviceCoverage:
        return DeviceCoverage(True, "active", now, now, True)

    import services.worker.package_watch_jobs as jobs

    monkeypatch.setattr(jobs, "load_device_coverage", covered)


class FakeDetector:
    def __init__(self, result: PackageClassification | Exception) -> None:
        self.result = result
        self.frames: list[bytes] = []

    def classify(self, frame: bytes) -> PackageClassification:
        self.frames.append(frame)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeExecutor:
    def __init__(self, crop: PackageCropResult) -> None:
        self.crop = crop
        self.requests: list[CameraLookRequest] = []

    def capture_package_crop(self, request: CameraLookRequest) -> PackageCropResult:
        self.requests.append(request)
        return self.crop


def _always_consented(*_args: object) -> bool:
    return True


def _stub_package_alerts(
    monkeypatch: pytest.MonkeyPatch, *, wait_hours: int = 3
) -> list[dict[str, object]]:
    import services.worker.package_watch_jobs as jobs

    opened: list[dict[str, object]] = []

    def fixed_wait_hours(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> int:
        return wait_hours

    def record_open_alert(_connection: Connection[tuple[object, ...]], **kwargs: object) -> UUID:
        opened.append(kwargs)
        return uuid4()

    def ignore_resolved_alert(
        _connection: Connection[tuple[object, ...]], **_kwargs: object
    ) -> None:
        return None

    monkeypatch.setattr(jobs, "_package_wait_hours", fixed_wait_hours)
    monkeypatch.setattr(jobs, "open_condition_alert", record_open_alert)
    monkeypatch.setattr(jobs, "resolve_condition_alert", ignore_resolved_alert)
    return opened


def _camera(
    *,
    present: bool = False,
    clears: int = 0,
    confirmed: datetime | None = None,
    enabled_at: datetime | None = None,
    digest: str | None = "old-digest",
    baseline_signature: bytes | None = None,
    present_signature: bytes | None = None,
) -> _PackageCamera:
    now = datetime(2026, 12, 1, tzinfo=UTC)
    return _PackageCamera(
        id=uuid4(),
        home_id=uuid4(),
        ring_device_id="ring-device",
        power_source="wired",
        is_online=True,
        encryption_mode="none",
        enabled=True,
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
        baseline_crop_signature=baseline_signature,
        present_signature=present_signature,
    )


def _rect_crop_signature(
    *, x: int = 20, y: int = 20, width: int = 20, height: int = 20, value: int = 200
) -> bytes:
    values = bytearray(64 * 64)
    for row in range(y, y + height):
        for column in range(x, x + width):
            values[row * 64 + column] = value
    return bytes(values)


def _localized_crop_signature() -> bytes:
    return _rect_crop_signature()


def _worker_job(
    camera: _PackageCamera,
    *,
    trigger: str = "ring_event",
    event_subtype: str | None = "motion",
    provider_timestamp: object = None,
) -> WorkerJob:
    return WorkerJob(
        id=1,
        home_id=camera.home_id,
        kind="package_watch",
        payload={
            "device_id": str(camera.id),
            "trigger": trigger,
            "event_type": "motion_detected",
            "event_subtype": event_subtype,
            "event_id": "provider-event-id",
            **({} if provider_timestamp is None else {"provider_timestamp": provider_timestamp}),
        },
        attempts=1,
        max_attempts=3,
        request_id="request-id",
        parent_job_id=None,
        pending_children=0,
    )


def test_package_delivery_candidate_classifies_and_unchanged_crop_skips_model() -> None:
    connection = FakeConnection()
    camera = _camera(baseline_signature=bytes([0]) * 4096)
    detector = FakeDetector(PackageClassification.PACKAGE_PRESENT)
    frame = b"cropped-jpeg-in-memory"
    classification, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "new-digest", frame, _localized_crop_signature()),
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, detector),
    )
    assert classification is PackageClassification.PACKAGE_PRESENT
    assert status == "classified"
    assert detector.frames == [frame]

    same_detector = FakeDetector(PackageClassification.NO_PACKAGE)
    classification, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear_no_change", camera.crop_digest, None),
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, same_detector),
    )
    assert classification is None
    assert status == "skipped_unchanged_crop"
    assert same_detector.frames == []


def test_missing_package_baseline_is_seeded_without_calling_nova() -> None:
    connection = FakeConnection()
    detector = FakeDetector(PackageClassification.PACKAGE_PRESENT)
    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        _camera(),
        PackageCropResult("clear", "first-digest", b"frame", _localized_crop_signature()),
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, detector),
    )

    assert result is None
    assert status == "seeded_package_baseline"
    assert detector.frames == []
    assert "package_baseline_signature = %s" in connection.calls[-1][0]


def test_still_waiting_uses_original_present_reference_across_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec package-waiting / Require package-area change before classification."""
    _stub_package_alerts(monkeypatch)
    connection = FakeConnection()
    present_reference = bytes(64 * 64)
    changed_crop = _localized_crop_signature()
    first_camera = _camera(
        present=True,
        baseline_signature=changed_crop,
        present_signature=present_reference,
    )
    detector = FakeDetector(PackageClassification.NO_PACKAGE)
    crop = PackageCropResult("clear", "event-one", b"frame-one", changed_crop)
    classification, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        first_camera,
        crop,
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, detector),
    )

    assert classification is PackageClassification.NO_PACKAGE
    assert status == "classified"
    state = _persist_classification(
        cast(Connection[tuple[object, ...]], connection),
        first_camera,
        crop,
        classification,
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    persisted = cast(tuple[object, ...], connection.calls[-1][1])
    assert state == (True, 1)
    assert persisted[7] == present_reference

    second_camera = replace(
        first_camera,
        consecutive_clear=1,
        baseline_crop_signature=changed_crop,
        present_signature=present_reference,
    )
    next_classification, next_status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        second_camera,
        PackageCropResult("clear", "event-two", b"frame-two", changed_crop),
        datetime(2026, 12, 1, 0, 1, tzinfo=UTC),
        cast(PackageDetector, detector),
    )
    assert next_classification is PackageClassification.NO_PACKAGE
    assert next_status == "classified"
    assert detector.frames == [b"frame-one", b"frame-two"]


def test_package_incident_followup_cap_resets_only_when_waiting_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec package-waiting: keep incidents active and cap them at three look pairs."""
    _stub_package_alerts(monkeypatch)
    connection = FakeConnection()
    camera = _camera()

    opened, clear_count = _persist_classification(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "present", b"frame", _localized_crop_signature()),
        PackageClassification.PACKAGE_PRESENT,
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    open_params = cast(tuple[object, ...], connection.calls[-1][1])
    incident_id = open_params[-5]
    assert opened is True and clear_count == 0
    assert isinstance(incident_id, UUID)
    assert open_params[-4] == 0

    active = replace(
        camera,
        package_present=True,
        consecutive_clear=0,
        package_incident_id=incident_id,
        followup_pair_count=3,
    )
    first_clear = _persist_classification(
        cast(Connection[tuple[object, ...]], connection),
        active,
        PackageCropResult("clear", "clear-one", b"frame-one", _localized_crop_signature()),
        PackageClassification.NO_PACKAGE,
        datetime(2026, 12, 1, 0, 1, tzinfo=UTC),
    )
    first_clear_params = cast(tuple[object, ...], connection.calls[-1][1])
    assert first_clear == (True, 1)
    assert first_clear_params[-5] == incident_id
    assert first_clear_params[-4] == 3

    closed = _persist_classification(
        cast(Connection[tuple[object, ...]], connection),
        replace(active, consecutive_clear=1),
        PackageCropResult("clear", "clear-two", b"frame-two", _localized_crop_signature()),
        PackageClassification.NO_PACKAGE,
        datetime(2026, 12, 1, 0, 2, tzinfo=UTC),
    )
    closed_params = cast(tuple[object, ...], connection.calls[-1][1])
    assert closed == (False, 2)
    assert closed_params[-5] is None
    assert closed_params[-4] == 0


def test_full_frame_fallback_is_classified_without_a_localized_change() -> None:
    """Unclear automatic crop location falls back to package classification of the full frame."""
    connection = FakeConnection()
    reference = _localized_crop_signature()
    camera = _camera(
        present=True,
        clears=1,
        baseline_signature=reference,
        present_signature=reference,
    )
    detector = FakeDetector(PackageClassification.NO_PACKAGE)

    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "same-frame", b"frame", reference, True),
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(PackageDetector, detector),
    )

    assert result is PackageClassification.NO_PACKAGE
    assert status == "classified"
    assert detector.frames == [b"frame"]


def test_scheduled_package_jobs_fail_loudly() -> None:
    """OpenSpec package-waiting / Apply package-look resource and quality gates."""
    camera = _camera()
    executor = FakeExecutor(PackageCropResult("clear", "digest", b"frame"))
    with pytest.raises(ValueError, match="invalid trigger"):
        dispatch_package_watch(
            cast(Connection[tuple[object, ...]], FakeConnection()),
            _worker_job(camera, trigger="scheduled"),
            datetime(2026, 12, 1, tzinfo=UTC),
            cast(Settings, object()),
            executor,
            cast(PackageDetector, FakeDetector(PackageClassification.PACKAGE_PRESENT)),
        )
    assert executor.requests == []


@pytest.mark.parametrize(
    "provider_timestamp",
    ["not-a-timestamp", "2026-12-01T12:00:00"],
)
def test_malformed_present_ring_timestamp_fails_loudly(provider_timestamp: str) -> None:
    """OpenSpec package-waiting / Apply package-look resource and quality gates."""
    with pytest.raises(ValueError, match="Ring provider timestamp"):
        _event_timestamp(_worker_job(_camera(), provider_timestamp=provider_timestamp))


def test_epoch_millisecond_text_from_ring_job_is_parsed() -> None:
    """OpenSpec ring-event-ingestion: worker jobs accept preserved epoch-ms text."""
    timestamp_text = "1699457230000"
    assert _event_timestamp(
        _worker_job(_camera(), provider_timestamp=timestamp_text)
    ) == datetime.fromtimestamp(1_699_457_230_000 / 1000, UTC)


def test_non_utc_iso_ring_timestamp_is_normalized_to_utc() -> None:
    """Keep prior support for timezone-aware provider timestamps."""
    assert _event_timestamp(
        _worker_job(_camera(), provider_timestamp="2026-12-01T12:00:00+05:00")
    ) == datetime(2026, 12, 1, 7, tzinfo=UTC)


def test_absent_ring_timestamp_remains_missing_evidence() -> None:
    """OpenSpec package-waiting / Apply package-look resource and quality gates."""
    assert _event_timestamp(_worker_job(_camera())) is None


def test_unchanged_healthy_crop_refreshes_confirmation_timestamp() -> None:
    connection = FakeConnection()
    camera = _camera(confirmed=datetime(2026, 12, 1, tzinfo=UTC))
    now = datetime(2026, 12, 2, 1, tzinfo=UTC)
    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear_no_change", camera.crop_digest, None),
        now,
        cast(PackageDetector, FakeDetector(PackageClassification.NO_PACKAGE)),
    )
    assert result is None
    assert status == "skipped_unchanged_crop"
    query, params = connection.calls[-1]
    assert "package_last_confirmed_at = CASE WHEN %s = 'UNCHANGED'" in query
    assert cast(tuple[object, ...], params)[4] == now


def test_no_package_requires_two_consecutive_definite_results_to_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_package_alerts(monkeypatch)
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
    camera = _camera(present=True, clears=1)
    connection = FakeConnection()
    detector = FakeDetector(PackageClassification.UNCLEAR)
    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("clear", "new-digest", b"frame"),
        now,
        cast(PackageDetector, detector),
    )
    assert result is None
    assert status == "held_unclear"
    assert camera.package_present is True
    params = cast(tuple[object, ...], connection.calls[-1][1])
    assert params[2] == "UNCLEAR"
    assert params[5] == "UNCLEAR"
    assert "package_consecutive_clear = CASE WHEN %s = 'UNCLEAR'" in connection.calls[-1][0]

    previous_clear_count = camera.consecutive_clear
    result, status = _classify_package_crop(
        cast(Connection[tuple[object, ...]], connection),
        camera,
        PackageCropResult("CAMERA_MOVED", None, None),
        now,
        cast(PackageDetector, detector),
    )
    assert result is None
    assert status == "camera_moved"
    assert camera.package_present is True
    assert camera.consecutive_clear == previous_clear_count
    assert cast(tuple[object, ...], connection.calls[-1][1])[2] == "CAMERA_MOVED"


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
        datetime(2026, 12, 2, tzinfo=UTC),
    )

    assert prepared is None
    assert skipped == "skipped_last_look_quality_failure"
    assert "package_last_look_outcome = NULL" in connection.calls[-1][0]
    assert _eligibility_status(replace(camera, last_look_outcome=None)) is None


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
        datetime(2026, 12, 2, tzinfo=UTC),
    )
    assert prepared is None
    assert skipped == "skipped_package_watch_disabled"
    assert marker_called is False


def test_ring_event_cooldown_has_exact_boundary_and_does_not_defer_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec package-waiting / Apply package-look resource and quality gates."""
    import services.worker.package_watch_jobs as jobs

    event_time = datetime(2026, 12, 1, tzinfo=UTC)
    camera = _camera(baseline_signature=bytes([0]) * 4096)
    camera = replace(camera, last_motion_look_at=event_time)
    connection = FakeConnection()
    executor = FakeExecutor(
        PackageCropResult("clear", "frame-digest", b"frame", _localized_crop_signature())
    )
    job = _worker_job(camera)

    def load_camera(*_args: object) -> _PackageCamera:
        return camera

    def observe_quality(*_args: object) -> None:
        return None

    monkeypatch.setattr(jobs, "virtual_sensor_consent_active", _always_consented)
    monkeypatch.setattr(jobs, "look_in_consent_active", _always_consented)
    monkeypatch.setattr(jobs, "_load_package_camera", load_camera)
    monkeypatch.setattr(jobs, "_observe_package_quality", observe_quality)

    before_boundary = dispatch_package_watch(
        cast(Connection[tuple[object, ...]], connection),
        job,
        event_time + timedelta(seconds=59, microseconds=999_999),
        cast(Settings, object()),
        cast(jobs.PackageSnapshotExecutor, executor),
        cast(PackageDetector, FakeDetector(PackageClassification.UNCLEAR)),
    )
    assert before_boundary == {"status": "skipped_motion_cooldown"}
    assert executor.requests == []

    at_boundary = dispatch_package_watch(
        cast(Connection[tuple[object, ...]], connection),
        job,
        event_time + timedelta(seconds=60),
        cast(Settings, object()),
        cast(jobs.PackageSnapshotExecutor, executor),
        cast(PackageDetector, FakeDetector(PackageClassification.UNCLEAR)),
    )
    assert at_boundary == {"status": "held_unclear"}
    assert len(executor.requests) == 1
    assert not any("INSERT INTO app.worker_jobs" in query for query, _ in connection.calls)


def test_package_look_reservation_enforces_twelve_battery_looks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec package-waiting / Apply package-look resource and quality gates."""
    import services.worker.package_watch_jobs as jobs

    camera = replace(_camera(), power_source="battery")
    connection = FakeConnection()
    reserved = 0

    def reserve_battery_look(*_args: object) -> None:
        nonlocal reserved
        if reserved == BATTERY_WATCH_LIMIT:
            raise WatchLimitReached("Battery camera watch cap reached")
        reserved += 1

    def load_camera(*_args: object) -> _PackageCamera:
        return camera

    monkeypatch.setattr(jobs, "_load_package_camera", load_camera)
    monkeypatch.setattr(jobs, "consume_battery_look", reserve_battery_look)

    eligible = [
        _prepare_package_camera(
            cast(Connection[tuple[object, ...]], connection),
            camera.id,
            camera.home_id,
            datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=index),
        )
        for index in range(BATTERY_WATCH_LIMIT + 1)
    ]

    assert sum(prepared is not None for prepared, _ in eligible) == BATTERY_WATCH_LIMIT
    assert eligible[-1] == (None, "skipped_battery_cap")
    assert reserved == BATTERY_WATCH_LIMIT


def test_detector_error_records_hold_without_state_change() -> None:
    connection = FakeConnection()
    detector = FakeDetector(RuntimeError("model unavailable"))
    with pytest.raises(RuntimeError, match="model unavailable"):
        _classify_package_crop(
            cast(Connection[tuple[object, ...]], connection),
            _camera(present=True, baseline_signature=bytes([0]) * 4096),
            PackageCropResult("clear", "new-digest", b"frame", _localized_crop_signature()),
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
    ("event_subtype", "eligible"),
    [
        ("human", True),
        ("motion", True),
        ("package_delivery", True),
        ("unfamiliar_provider_value", True),
        (None, True),
        ("other_motion", False),
        ("vehicle", False),
    ],
)
def test_package_waiting_routes_preserved_ring_subtypes(
    event_subtype: str | None, eligible: bool
) -> None:
    """OpenSpec task 2.2: only other_motion and vehicle skip package work."""
    assert package_subtype_eligible(event_subtype) is eligible


@pytest.mark.parametrize("event_subtype", ["other_motion", "vehicle"])
def test_irrelevant_subtypes_skip_package_capture(
    event_subtype: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenSpec task 2.2: irrelevant subtypes retain events without package capture."""
    import services.worker.package_watch_jobs as jobs

    camera = _camera()
    executor = FakeExecutor(PackageCropResult("clear", "digest", b"frame"))
    connection = FakeConnection()
    template = _worker_job(camera, event_subtype=event_subtype)
    job = replace(
        template,
        payload={**template.payload, "event_id": str(uuid4())},
    )
    monkeypatch.setattr(jobs, "virtual_sensor_consent_active", _always_consented)
    monkeypatch.setattr(jobs, "look_in_consent_active", _always_consented)

    result = dispatch_package_watch(
        cast(Connection[tuple[object, ...]], connection),
        job,
        datetime(2026, 12, 1, tzinfo=UTC),
        cast(Settings, object()),
        cast(jobs.PackageSnapshotExecutor, executor),
        cast(PackageDetector, FakeDetector(PackageClassification.PACKAGE_PRESENT)),
    )

    assert result == {"status": "skipped_package_subtype"}
    assert executor.requests == []


def test_package_delivery_opens_waiting_without_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec package-waiting / Open Package Waiting from Ring's package subtype."""
    import services.worker.package_watch_jobs as jobs

    opened_alerts = _stub_package_alerts(monkeypatch, wait_hours=5)
    camera = _camera()
    connection = FakeConnection()
    job = WorkerJob(
        id=1,
        home_id=camera.home_id,
        kind="package_watch",
        payload={
            "device_id": str(camera.id),
            "trigger": "ring_event",
            "event_type": "motion_detected",
            "event_subtype": "package_delivery",
            "event_id": "provider-event-id",
        },
        attempts=1,
        max_attempts=3,
        request_id="request-id",
        parent_job_id=None,
        pending_children=0,
    )

    def consent_active(*_args: object) -> bool:
        return True

    def load_camera(*_args: object) -> object:
        return camera

    sensor_updates: list[tuple[object, ...]] = []

    def update_home_sensor(*args: object) -> None:
        sensor_updates.append(args)
        return None

    def consent_disabled(*_args: object) -> bool:
        return False

    monkeypatch.setattr(jobs, "virtual_sensor_consent_active", consent_disabled)
    monkeypatch.setattr(jobs, "look_in_consent_active", consent_active)
    monkeypatch.setattr(jobs, "_load_package_camera", load_camera)
    monkeypatch.setattr(jobs, "_update_home_sensor", update_home_sensor)

    result = dispatch_package_delivery(
        cast(Connection[tuple[object, ...]], connection),
        job,
        datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert result["status"] == "package_waiting_opened"
    open_query, open_params = connection.calls[-1]
    assert "package_present = TRUE" in open_query
    assert "package_incident_id = %s" in open_query
    assert isinstance(open_params, tuple) and isinstance(open_params[2], UUID)
    assert open_params[3] == 0
    assert len(sensor_updates) == 0
    assert len(opened_alerts) == 1
    assert opened_alerts[0]["due_at"] == datetime(2026, 12, 1, tzinfo=UTC) + timedelta(hours=5)


def test_package_wait_hours_reads_home_setting() -> None:
    import services.worker.package_watch_jobs as jobs

    connection = FakeConnection(package_wait_hours=7)
    assert jobs._package_wait_hours(cast(Connection[tuple[object, ...]], connection), uuid4()) == 7
    assert "SELECT package_wait_hours FROM app.homes" in connection.calls[-1][0]


def test_followup_pair_bypasses_motion_cooldown_only_for_matching_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import services.worker.package_watch_jobs as jobs

    now = datetime(2026, 12, 1, 0, 1, tzinfo=UTC)
    incident_id = uuid4()
    camera = replace(
        _camera(present=True),
        package_incident_id=incident_id,
        last_motion_look_at=now - timedelta(seconds=10),
    )
    connection = FakeConnection()

    def load_package_camera(
        _connection: Connection[tuple[object, ...]], _device_id: UUID, _home_id: UUID
    ) -> _PackageCamera:
        return camera

    monkeypatch.setattr(jobs, "_load_package_camera", load_package_camera)

    prepared, skipped = _prepare_package_camera(
        cast(Connection[tuple[object, ...]], connection),
        camera.id,
        camera.home_id,
        now,
        allow_followup_pair=True,
        expected_incident_id=incident_id,
    )
    assert prepared is camera and skipped is None

    stale_camera, stale_status = _prepare_package_camera(
        cast(Connection[tuple[object, ...]], connection),
        camera.id,
        camera.home_id,
        now,
        allow_followup_pair=True,
        expected_incident_id=uuid4(),
    )
    assert stale_camera is None
    assert stale_status == "skipped_package_incident_closed"
