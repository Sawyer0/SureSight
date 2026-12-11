"""OpenSpec: alexa-smart-home-virtual-sensors check-in trigger requirements."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from pydantic import SecretStr
from services.worker import checkin_jobs
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.jobs.job_records import WorkerJob


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _Connection:
    def __init__(
        self,
        enabled: bool = True,
        checkin_status: str = "scheduled",
        snooze_run_at: datetime | None = None,
    ) -> None:
        self.enabled = enabled
        self.checkin_status = checkin_status
        self.snooze_run_at = snooze_run_at
        self.statements: list[str] = []

    def execute(self, query: str, _params: object = ()) -> _Cursor:
        self.statements.append(query)
        if "virtual_sensor_checkin_enabled" in query:
            return _Cursor((self.enabled,))
        if "SELECT check_in.status" in query:
            return _Cursor((self.checkin_status, self.snooze_run_at is not None))
        if "FROM app.check_ins" in query:
            return _Cursor((datetime(2026, 12, 11, 12, 0, tzinfo=UTC),))
        if "FROM app.members" in query:
            return _Cursor(None)
        raise AssertionError(f"Unexpected SQL in trigger test: {query}")

    def transaction(self):
        return nullcontext()


def _job(payload: Mapping[str, object] | None = None) -> WorkerJob:
    return WorkerJob(
        id=1,
        home_id=uuid4(),
        kind="check_in_due",
        payload=dict(payload or {"check_in_id": str(uuid4())}),
        attempts=1,
        max_attempts=3,
        request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
        parent_job_id=None,
        pending_children=0,
    )


def _settings() -> Settings:
    return Settings(
        database_url="postgresql://local/test",
        app_alembic_head="026_alexa_smart_home_sensors",
        weather_user_agent="SureSight test",
        agent_internal_url="http://agent",
        agent_internal_token=SecretStr("test-only"),
    )


def test_due_checkin_opens_sensor_and_schedules_one_minute_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    checkin = uuid4()
    job = _job({"check_in_id": str(checkin)})
    connection = _Connection()
    transitions: list[dict[str, object]] = []
    scheduled: list[dict[str, object]] = []

    def consent_active(_connection: Connection[tuple[object, ...]], _home_id: object) -> bool:
        return True

    def prepare_delivery(
        _connection: Connection[tuple[object, ...]],
        _checkin_id: object,
        _home_id: object,
        *,
        delivery_retry: bool,
        later_snooze: bool,
        now: datetime,
    ) -> tuple[datetime, None]:
        assert not delivery_retry
        assert not later_snooze
        return now, None

    monkeypatch.setattr(checkin_jobs, "check_in_consent_active", consent_active)
    monkeypatch.setattr(checkin_jobs, "_prepare_check_in_delivery", prepare_delivery)

    def update_sensor(_connection: Connection[tuple[object, ...]], **values: object) -> bool:
        transitions.append(values)
        return True

    def enqueue(_connection: Connection[tuple[object, ...]], **values: object) -> int:
        scheduled.append(values)
        return 1

    monkeypatch.setattr(checkin_jobs, "update_virtual_sensor", update_sensor)
    monkeypatch.setattr(checkin_jobs, "enqueue_worker_job", enqueue)

    result = checkin_jobs.dispatch_check_in_due(
        cast(Connection[tuple[object, ...]], connection),
        job,
        now,
        _settings(),
        cast(Mapping[Channel, NotificationProvider], {}),
        WorkerMetrics(),
    )

    assert result == {"status": "prompted"}
    assert len(transitions) == 1
    assert transitions[0]["sensor_kind"] == "check_in_trigger"
    assert transitions[0]["state"] == "NOT_DETECTED"
    assert len(scheduled) == 1
    assert scheduled[0]["kind"] == "check_in_due"
    assert scheduled[0]["payload"] == {
        "check_in_id": str(checkin),
        "check_in_sensor_reset": True,
    }
    assert scheduled[0]["run_at"] == now + timedelta(seconds=60)


def test_checkin_sensor_reset_restores_detected_state(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 12, 11, 12, 1, tzinfo=UTC)
    transitions: list[dict[str, object]] = []

    def update_sensor(_connection: Connection[tuple[object, ...]], **values: object) -> bool:
        transitions.append(values)
        return True

    monkeypatch.setattr(checkin_jobs, "update_virtual_sensor", update_sensor)

    result = checkin_jobs.dispatch_check_in_due(
        cast(Connection[tuple[object, ...]], _Connection()),
        _job({"check_in_id": str(uuid4()), "check_in_sensor_reset": True}),
        now,
        _settings(),
        cast(Mapping[Channel, NotificationProvider], {}),
        WorkerMetrics(),
    )

    assert result == {"status": "sensor_reset"}
    assert len(transitions) == 1
    assert transitions[0]["sensor_kind"] == "check_in_trigger"
    assert transitions[0]["state"] == "DETECTED"


def test_disabled_checkin_sensor_does_not_create_virtual_sensor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    transitions: list[dict[str, object]] = []
    scheduled: list[dict[str, object]] = []

    def consent_active(_connection: Connection[tuple[object, ...]], _home_id: object) -> bool:
        return True

    def prepare_delivery(
        _connection: Connection[tuple[object, ...]],
        _checkin_id: object,
        _home_id: object,
        *,
        delivery_retry: bool,
        later_snooze: bool,
        now: datetime,
    ) -> tuple[datetime, None]:
        assert not delivery_retry
        assert not later_snooze
        return now, None

    def update_sensor(_connection: Connection[tuple[object, ...]], **values: object) -> bool:
        transitions.append(values)
        return True

    def enqueue(_connection: Connection[tuple[object, ...]], **values: object) -> int:
        scheduled.append(values)
        return 1

    monkeypatch.setattr(checkin_jobs, "check_in_consent_active", consent_active)
    monkeypatch.setattr(checkin_jobs, "_prepare_check_in_delivery", prepare_delivery)
    monkeypatch.setattr(checkin_jobs, "update_virtual_sensor", update_sensor)
    monkeypatch.setattr(checkin_jobs, "enqueue_worker_job", enqueue)

    result = checkin_jobs.dispatch_check_in_due(
        cast(Connection[tuple[object, ...]], _Connection(enabled=False)),
        _job(),
        now,
        _settings(),
        cast(Mapping[Channel, NotificationProvider], {}),
        WorkerMetrics(),
    )

    assert result == {"status": "prompted"}
    assert transitions == []
    assert scheduled == []


def test_later_snooze_reprompts_without_clearing_the_one_time_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 11, 12, 30, tzinfo=UTC)
    connection = _Connection(enabled=False)

    def consent_active(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> bool:
        return True

    monkeypatch.setattr(
        checkin_jobs,
        "check_in_consent_active",
        consent_active,
    )

    result = checkin_jobs.dispatch_check_in_due(
        cast(Connection[tuple[object, ...]], connection),
        _job({"check_in_id": str(uuid4()), "check_in_later_snooze": True}),
        now=now,
        settings=_settings(),
        providers=cast(Mapping[Channel, NotificationProvider], {}),
        metrics=WorkerMetrics(),
    )

    assert result == {"status": "prompted"}
    assert any(
        "FROM app.check_ins" in query and "status = 'later_used'" in query
        for query in connection.statements
    )
    assert not any(
        "UPDATE app.check_ins SET status = 'prompted'" in query for query in connection.statements
    )


def test_claimed_missed_checkin_is_fenced_while_later_snooze_is_pending() -> None:
    now = datetime(2026, 12, 11, 12, 25, tzinfo=UTC)
    checkin_id = uuid4()
    job = WorkerJob(
        id=1,
        home_id=uuid4(),
        kind="check_in_missed",
        payload={"check_in_id": str(checkin_id)},
        attempts=1,
        max_attempts=3,
        request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
        parent_job_id=None,
        pending_children=0,
    )

    result = checkin_jobs.dispatch_missed_check_in(
        cast(
            Connection[tuple[object, ...]],
            _Connection(
                checkin_status="later_used",
                snooze_run_at=now + timedelta(minutes=5),
            ),
        ),
        job,
        now,
    )

    assert result == {"status": "skipped_later_snooze"}
