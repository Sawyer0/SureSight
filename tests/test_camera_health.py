"""OpenSpec task 3.4: every camera observation updates health idempotently."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection

from suresight_core.alexa import camera_health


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
