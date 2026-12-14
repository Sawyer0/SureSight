"""Tests for OpenSpec distributed-tracing-and-telemetry enqueue idempotency."""

from datetime import UTC, datetime
from typing import cast

from psycopg import Connection

from suresight_core.jobs.worker_jobs import enqueue_worker_job


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _RecordingConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self._rows: list[tuple[object, ...] | None] = [None, (17,)]

    def execute(self, query: str, params: tuple[object, ...]) -> _Cursor:
        del params
        self.statements.append(query)
        return _Cursor(self._rows.pop(0))


def test_ring_invalid_grant_can_ignore_duplicate_idempotency_key() -> None:
    connection = _RecordingConnection()

    job_id = enqueue_worker_job(
        cast(Connection[tuple[object, ...]], connection),
        kind="ring_link_lapsed",
        payload={"link_id": "link-1"},
        run_at=datetime.now(UTC),
        request_id="01ARZ3NDEKTSV4RRFFQ69G5FAV",
        idempotency_key="ring-link-lapsed:link-1",
        ignore_duplicate_idempotency_key=True,
    )

    assert job_id == 17
    assert "ON CONFLICT (idempotency_key) DO NOTHING" in connection.statements[0]
    assert connection.statements[1] == ("SELECT id FROM app.worker_jobs WHERE idempotency_key = %s")


def test_duplicate_conflict_option_requires_idempotency_key() -> None:
    try:
        enqueue_worker_job(
            cast(Connection[tuple[object, ...]], _RecordingConnection()),
            kind="ring_link_lapsed",
            payload={},
            run_at=datetime.now(UTC),
            ignore_duplicate_idempotency_key=True,
        )
    except ValueError as error:
        assert str(error) == "idempotency_key is required when duplicate conflicts are ignored"
    else:
        raise AssertionError("missing idempotency key must fail before database access")


def test_enqueue_rejects_invalid_traceparent_before_database_access() -> None:
    connection = _RecordingConnection()

    try:
        enqueue_worker_job(
            cast(Connection[tuple[object, ...]], connection),
            kind="ring_link_lapsed",
            payload={},
            run_at=datetime.now(UTC),
            traceparent="00-00000000000000000000000000000000-0123456789abcdef-01",
        )
    except ValueError as error:
        assert "valid W3C version 00 traceparent" in str(error)
    else:
        raise AssertionError("invalid trace context must fail before database access")

    assert connection.statements == []
