"""OpenSpec: home-activity-timeline / Persist timestamped sensor transitions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

import suresight_core.alexa.smart_home_store as smart_home_store
from suresight_core.alexa.smart_home_store import VirtualSensor


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _Connection:
    def __init__(self, current_state: str, seen_request: bool = False) -> None:
        self.sensor_id = uuid4()
        self.current_state = current_state
        self.seen_request = seen_request
        self.statements: list[tuple[str, object]] = []

    def execute(self, query: str, params: object = ()) -> _Cursor:
        self.statements.append((query, params))
        if "SELECT id, current_state, last_reported_at" in query:
            return _Cursor((self.sensor_id, self.current_state, None))
        if "FROM app.alexa_virtual_sensor_transitions" in query:
            return _Cursor((self.seen_request,))
        if "FROM app.alexa_smart_home_links" in query:
            return _Cursor((False,))
        return _Cursor(None)


def _stub_sensor_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    def consent_active(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> bool:
        return True

    def ensure_sensors(
        _connection: Connection[tuple[object, ...]], _home_id: UUID, _now: datetime
    ) -> tuple[VirtualSensor, ...]:
        return ()

    monkeypatch.setattr(smart_home_store, "virtual_sensor_consent_active", consent_active)
    monkeypatch.setattr(smart_home_store, "ensure_virtual_sensors", ensure_sensors)


def test_changed_sensor_state_appends_one_transition(monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenSpec: home-activity-timeline / Read bounded activity across cameras and sensors."""
    connection = _Connection("DETECTED")
    home_id = uuid4()
    now = datetime(2026, 12, 12, tzinfo=UTC)
    _stub_sensor_setup(monkeypatch)

    changed = smart_home_store.update_virtual_sensor(
        cast(Connection[tuple[object, ...]], connection),
        home_id=home_id,
        sensor_kind="package_waiting",
        state="NOT_DETECTED",
        now=now,
        request_id=None,
    )

    transition_statements = [
        params
        for query, params in connection.statements
        if "INSERT INTO app.alexa_virtual_sensor_transitions" in query
    ]
    assert changed
    assert len(transition_statements) == 1
    transition_values = cast(tuple[object, ...], transition_statements[0])
    assert transition_values[1:] == (
        home_id,
        connection.sensor_id,
        None,
        "DETECTED",
        "NOT_DETECTED",
        now,
    )


def test_duplicate_sensor_state_does_not_append_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec: home-activity-timeline / Transition writes are idempotent."""
    connection = _Connection("NOT_DETECTED")
    _stub_sensor_setup(monkeypatch)

    changed = smart_home_store.update_virtual_sensor(
        cast(Connection[tuple[object, ...]], connection),
        home_id=uuid4(),
        sensor_kind="package_waiting",
        state="NOT_DETECTED",
        now=datetime(2026, 12, 12, tzinfo=UTC),
        request_id=None,
    )

    assert not changed
    assert not any(
        "INSERT INTO app.alexa_virtual_sensor_transitions" in query
        for query, _params in connection.statements
    )


def test_replayed_request_does_not_append_a_second_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec: home-activity-timeline / Transition writes are idempotent."""
    connection = _Connection("DETECTED", seen_request=True)
    _stub_sensor_setup(monkeypatch)

    changed = smart_home_store.update_virtual_sensor(
        cast(Connection[tuple[object, ...]], connection),
        home_id=uuid4(),
        sensor_kind="package_waiting",
        state="NOT_DETECTED",
        now=datetime(2026, 12, 12, tzinfo=UTC),
        request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
    )

    assert not changed
    assert not any(
        "UPDATE app.alexa_virtual_sensors" in query
        or "INSERT INTO app.alexa_virtual_sensor_transitions" in query
        for query, _params in connection.statements
    )
