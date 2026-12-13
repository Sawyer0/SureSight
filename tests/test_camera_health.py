# pyright: reportPrivateUsage=false
"""OpenSpec task 3.4: every camera observation updates health idempotently."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection
from services.mcp import camera_check_tool
from services.worker import camera_dark, event_visual_checks, package_watch_jobs, watch_jobs

from suresight_core.alexa import camera_health
from suresight_core.jobs.job_records import WorkerJob


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _Connection:
    def __init__(self, *, strikes: int = 0, duplicate: bool = False) -> None:
        self.strikes = strikes
        self.duplicate = duplicate
        self.statements: list[str] = []
        self.observation_keys: set[object] = set()

    def execute(self, query: str, params: object) -> _Cursor:
        self.statements.append(query)
        if "INSERT INTO app.camera_health_observations" in query:
            observation_key = cast(tuple[object, ...], params)[2]
            if self.duplicate or observation_key in self.observation_keys:
                return _Cursor(None)
            self.observation_keys.add(observation_key)
            return _Cursor(("inserted",))
        if "lens_strikes = lens_strikes + 1" in query:
            self.strikes = min(self.strikes + 1, 2)
            return _Cursor((self.strikes,))
        if "SET lens_strikes = 0" in query:
            self.strikes = 0
            return _Cursor((0,))
        raise AssertionError(f"Unexpected SQL: {query}")


def _refresh_recorder(
    calls: list[dict[str, object]],
) -> Callable[..., bool]:
    def refresh(
        _connection: Connection[tuple[object, ...]],
        home_id: object,
        device_id: object,
        now: object,
        request_id: object = None,
    ) -> bool:
        calls.append(
            {
                "home_id": home_id,
                "device_id": device_id,
                "now": now,
                "request_id": request_id,
            }
        )
        return True

    return refresh


def test_bad_camera_observations_increment_strikes_and_dedupe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refreshes: list[dict[str, object]] = []
    monkeypatch.setattr(camera_health, "refresh_camera_watching", _refresh_recorder(refreshes))
    connection = _Connection(strikes=0)
    home_id = uuid4()
    device_id = uuid4()
    now = datetime(2026, 12, 12, tzinfo=UTC)

    first = camera_health.record_camera_quality_observation(
        cast(Connection[tuple[object, ...]], connection),
        home_id,
        device_id,
        "watch:job-1",
        "CAMERA_CANT_SEE",
        now,
        "request-1",
    )
    duplicate = camera_health.record_camera_quality_observation(
        cast(Connection[tuple[object, ...]], connection),
        home_id,
        device_id,
        "watch:job-1",
        "CAMERA_CANT_SEE",
        now,
        "request-1",
    )

    assert first == 1
    assert duplicate is None
    assert connection.strikes == 1
    assert len(refreshes) == 1


def test_one_bad_frame_remains_below_unhealthy_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 3.4: one poor frame cannot reach the two-strike threshold."""
    monkeypatch.setattr(camera_health, "refresh_camera_watching", _refresh_recorder([]))
    connection = _Connection(strikes=0)

    strikes = camera_health.record_camera_quality_observation(
        cast(Connection[tuple[object, ...]], connection),
        uuid4(),
        uuid4(),
        "frame:single-poor-frame",
        "CAMERA_CANT_SEE",
        datetime(2026, 12, 12, tzinfo=UTC),
    )

    assert strikes == 1
    assert connection.strikes == 1


def test_observation_paths_share_one_health_evaluator() -> None:
    """OpenSpec task 3.4: nightly, watch, event, and MCP paths share one evaluator."""
    assert camera_dark.record_camera_quality_observation is (
        camera_health.record_camera_quality_observation
    )
    assert watch_jobs.apply_quality_observation is camera_dark.apply_quality_observation
    assert event_visual_checks.apply_quality_observation is camera_dark.apply_quality_observation
    assert camera_check_tool.record_camera_quality_observation is (
        camera_health.record_camera_quality_observation
    )


def test_package_crop_uses_shared_health_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenSpec task 3.4: package crop quality passes through the shared adapter."""
    camera = package_watch_jobs._PackageCamera(
        id=uuid4(),
        home_id=uuid4(),
        ring_device_id="opaque-camera",
        power_source="wired",
        is_online=True,
        encryption_mode="none",
        enabled=True,
        crop_bbox=None,
        baseline_signature=None,
        crop_digest=None,
        package_present=False,
        consecutive_clear=0,
        last_confirmed_at=None,
        last_motion_look_at=None,
        last_look_outcome=None,
        watch_enabled_at=None,
        last_look_at=None,
        timezone="UTC",
    )
    job = WorkerJob(
        id=12,
        home_id=camera.home_id,
        kind="package_watch",
        payload={"device_id": str(camera.id), "event_id": "event-12"},
        attempts=1,
        max_attempts=3,
        request_id="request-12",
        parent_job_id=None,
        pending_children=0,
    )
    observations: list[tuple[object, ...]] = []

    def observe(*args: object) -> int | None:
        observations.append(args)
        return 1

    monkeypatch.setattr(camera_dark, "apply_quality_observation", observe)
    package_watch_jobs._observe_package_quality(
        cast(Connection[tuple[object, ...]], object()),
        camera,
        package_watch_jobs.PackageCropResult("CAMERA_CANT_SEE", "digest-12", None),
        job,
        datetime(2026, 12, 12, tzinfo=UTC),
    )

    assert len(observations) == 1
    assert observations[0][3] == "frame:digest-12"
    assert observations[0][4] == "CAMERA_CANT_SEE"


def test_clear_observation_resets_health_and_invalid_outcome_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refreshes: list[dict[str, object]] = []
    monkeypatch.setattr(camera_health, "refresh_camera_watching", _refresh_recorder(refreshes))
    connection = _Connection(strikes=2)
    home_id = uuid4()
    device_id = uuid4()
    now = datetime(2026, 12, 12, tzinfo=UTC)
    database = cast(Connection[tuple[object, ...]], connection)

    recovered = camera_health.record_camera_quality_observation(
        database, home_id, device_id, "event:clear-1", "clear", now
    )
    unknown = camera_health.record_camera_quality_observation(
        database, home_id, device_id, "event:unclear-1", "UNCLEAR", now
    )

    assert recovered == 0
    assert unknown is None
    assert connection.strikes == 0
    assert len(refreshes) == 1
    assert len(connection.statements) == 2


def test_mixed_sources_share_failure_threshold_and_clear_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 3.4: watch, event, and clear evidence share one deduplicated state."""
    refreshes: list[dict[str, object]] = []
    monkeypatch.setattr(camera_health, "refresh_camera_watching", _refresh_recorder(refreshes))
    connection = _Connection(strikes=0)
    database = cast(Connection[tuple[object, ...]], connection)
    home_id = uuid4()
    device_id = uuid4()
    now = datetime(2026, 12, 12, tzinfo=UTC)

    first_failure = camera_health.record_camera_quality_observation(
        database, home_id, device_id, "frame:shared-frame", "CAMERA_CANT_SEE", now
    )
    duplicate_event_frame = camera_health.record_camera_quality_observation(
        database, home_id, device_id, "frame:shared-frame", "CAMERA_CANT_SEE", now
    )
    second_failure = camera_health.record_camera_quality_observation(
        database, home_id, device_id, "event:ring-event-2", "CAMERA_MOVED", now
    )
    recovery = camera_health.record_camera_quality_observation(
        database, home_id, device_id, "frame:clear-frame", "clear", now
    )

    assert first_failure == 1
    assert duplicate_event_frame is None
    assert second_failure == 2
    assert recovery == 0
    assert connection.strikes == 0
    assert len(refreshes) == 3


def test_uncovered_camera_does_not_project_watching_to_alexa() -> None:
    """OpenSpec task 2.3: stale Ring coverage blocks Alexa camera state updates."""
    now = datetime(2026, 12, 12, tzinfo=UTC)

    class StaleCoverageConnection:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, query: str, _params: object) -> _Cursor:
            self.statements.append(query)
            assert "ring_device_coverage" in query
            return _Cursor(None)

    connection = StaleCoverageConnection()
    result = camera_health.refresh_camera_watching(
        cast(Connection[tuple[object, ...]], connection), uuid4(), uuid4(), now
    )

    assert result is False
    assert len(connection.statements) == 1
