"""Nightly lens strike policy checks."""

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from psycopg import Connection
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


def test_only_bad_lens_frames_increment_nightly_strikes() -> None:
    connection = FakeConnection((uuid4(), 2))

    apply_nightly_lens_result(
        cast(Connection[tuple[object, ...]], connection),
        _job(),
        {"status": "CAMERA_CANT_SEE"},
        datetime(2026, 12, 9, tzinfo=UTC),
    )

    assert len(connection.statements) == 2
    assert "lens_strikes = lens_strikes + 1" in connection.statements[0]
    assert "checkins_enabled" in connection.statements[1]


def test_clear_night_resets_strikes_and_fetch_failure_is_excluded() -> None:
    connection = FakeConnection()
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

    assert len(connection.statements) == 1
    assert "lens_strikes = 0" in connection.statements[0]
