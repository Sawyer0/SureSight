"""Nightly lens strike policy checks."""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from services.worker import camera_dark
from services.worker.camera_dark import apply_nightly_lens_result

from suresight_core.jobs.job_records import WorkerJob


class FakeCursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class FakeConnection:
    def __init__(self, row: tuple[object, ...] | None = None) -> None:
        self.row = row
        self.statements: list[str] = []

    def execute(self, query: str, params: object) -> FakeCursor:
        self.statements.append(query)
        return FakeCursor(self.row)


def _transition_recorder(
    transitions: list[dict[str, object]],
) -> Callable[..., bool]:
    def record(_connection: Connection[tuple[object, ...]], **values: object) -> bool:
        transitions.append(values)
        return True

    return record


def _quality_recorder(
    observations: list[dict[str, object]], strikes: int | None = 1
) -> Callable[..., int | None]:
    def record(
        _connection: Connection[tuple[object, ...]],
        home_id: object,
        device_id: object,
        observation_key: object,
        outcome: object,
        now: object,
        request_id: object = None,
    ) -> int | None:
        observations.append(
            {
                "home_id": home_id,
                "device_id": device_id,
                "observation_key": observation_key,
                "outcome": outcome,
                "now": now,
                "request_id": request_id,
            }
        )
        return strikes

    return record


def _job() -> WorkerJob:
    return WorkerJob(
        id=1,
        home_id=uuid4(),
        kind="camera_look",
        payload={"device_id": str(uuid4()), "sweep_date": "2026-12-09"},
        attempts=1,
        max_attempts=3,
        request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
        parent_job_id=2,
        pending_children=0,
    )


def test_only_bad_lens_frames_increment_nightly_strikes(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = FakeConnection()
    observations: list[dict[str, object]] = []
    monkeypatch.setattr(camera_dark, "apply_quality_observation", _quality_recorder(observations))
    monkeypatch.setattr(camera_dark, "update_virtual_sensor", _transition_recorder([]))

    job = _job()
    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], connection),
        job,
        {"status": "CAMERA_CANT_SEE"},
        datetime(2026, 12, 9, tzinfo=UTC),
    )

    assert observations[0]["observation_key"] == f"nightly:{job.id}"
    assert observations[0]["outcome"] == "CAMERA_CANT_SEE"


def test_clear_night_resets_strikes_and_fetch_failure_is_excluded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = FakeConnection()
    observations: list[dict[str, object]] = []
    monkeypatch.setattr(camera_dark, "apply_quality_observation", _quality_recorder(observations))
    monkeypatch.setattr(camera_dark, "update_virtual_sensor", _transition_recorder([]))
    job = _job()
    now = datetime(2026, 12, 9, tzinfo=UTC)

    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], connection),
        job,
        {"status": "clear"},
        now,
    )
    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], connection),
        job,
        {"status": "fetch_failed"},
        now,
    )

    assert len(observations) == 1
    assert observations[0]["outcome"] == "clear"


def test_nightly_camera_lens_results_update_virtual_sensors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 3.2: a second failed lens strike clears Watching."""
    transitions: list[dict[str, object]] = []
    watch_updates: list[dict[str, object]] = []
    observations: list[dict[str, object]] = []
    monkeypatch.setattr(
        camera_dark, "apply_quality_observation", _quality_recorder(observations, 2)
    )
    monkeypatch.setattr(
        camera_dark,
        "update_virtual_sensor",
        _transition_recorder(transitions),
    )

    def ignore_open_alert(_connection: Connection[tuple[object, ...]], **_kwargs: object) -> UUID:
        return uuid4()

    def ignore_resolved_alert(
        _connection: Connection[tuple[object, ...]], **_kwargs: object
    ) -> None:
        return None

    monkeypatch.setattr(camera_dark, "open_condition_alert", ignore_open_alert)
    monkeypatch.setattr(camera_dark, "resolve_condition_alert", ignore_resolved_alert)
    connection = FakeConnection((uuid4(), 2))
    job = _job()
    now = datetime(2026, 12, 9, tzinfo=UTC)

    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], connection),
        job,
        {"status": "CAMERA_CANT_SEE", "frame_too_dark": True},
        now,
    )

    assert watch_updates == []
    assert [values["sensor_kind"] for values in transitions] == ["camera_needs_light"]
    assert transitions[0]["state"] == "NOT_DETECTED"
    assert observations[0]["outcome"] == "CAMERA_CANT_SEE"


def test_nightly_lens_recovery_restores_watching_and_light_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 3.2: clear frames restore both camera sensors."""
    transitions: list[dict[str, object]] = []
    watch_updates: list[dict[str, object]] = []
    observations: list[dict[str, object]] = []
    monkeypatch.setattr(
        camera_dark, "apply_quality_observation", _quality_recorder(observations, 0)
    )
    monkeypatch.setattr(
        camera_dark,
        "update_virtual_sensor",
        _transition_recorder(transitions),
    )
    connection = FakeConnection()
    job = _job()
    now = datetime(2026, 12, 9, tzinfo=UTC)

    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], connection),
        job,
        {"status": "clear", "frame_too_dark": False},
        now,
    )

    assert watch_updates == []
    assert [transition["sensor_kind"] for transition in transitions] == ["camera_needs_light"]
    assert transitions[0]["state"] == "DETECTED"
    assert observations[0]["outcome"] == "clear"


def test_nightly_non_lens_result_does_not_transition_sensors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 3.2: security event output cannot trigger virtual sensors."""
    transitions: list[dict[str, object]] = []
    monkeypatch.setattr(
        camera_dark,
        "update_virtual_sensor",
        _transition_recorder(transitions),
    )

    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], FakeConnection()),
        _job(),
        {"status": "security_event", "frame_too_dark": False},
        datetime(2026, 12, 9, tzinfo=UTC),
    )

    assert transitions == []
