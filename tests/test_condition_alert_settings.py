"""OpenSpec: proactive-condition-alerts, explicit channels and timing preferences."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from pydantic import ValidationError
from services.api.routes import condition_alert_settings as routes
from services.api.routes.condition_alert_settings import (
    ConditionAlertSettingsInput,
    QuietHoursInput,
    update_condition_alert_settings_endpoint,
)
from services.api.settings import Settings


class _Rows:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self.rows)


class _Connection:
    def __init__(self, pending_alerts: list[tuple[UUID, datetime]]) -> None:
        self.pending_alerts = pending_alerts
        self.calls: list[tuple[str, object]] = []

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()

    def execute(self, query: str, params: object) -> _Rows:
        self.calls.append((query, params))
        if "UPDATE app.condition_alert_outbox" in query:
            return _Rows(self.pending_alerts)
        return _Rows([])


def _request(user_id: UUID) -> Request:
    return Request(
        {
            "type": "http",
            "method": "PUT",
            "path": "/",
            "headers": [],
            "state": {"user_id": user_id},
        }
    )


def _api_settings() -> Settings:
    return Settings(database_url="postgresql://unit-test", app_alembic_head="test")


def test_account_holder_alert_settings_validate_channels_and_few_hour_default() -> None:
    settings = ConditionAlertSettingsInput.model_validate(
        {
            "push_enabled": True,
            "email_enabled": True,
            "quiet_hours": {"start": "22:00", "end": "07:00"},
            "package_wait_hours": 3,
        }
    )
    assert settings.package_wait_hours == 3
    assert settings.quiet_hours == QuietHoursInput(start="22:00", end="07:00")


@pytest.mark.parametrize(
    "bounds",
    [
        {"start": "9:00", "end": "07:00"},
        {"start": "25:00", "end": "07:00"},
        {"start": "07:00", "end": "07:00"},
    ],
)
def test_quiet_hours_require_local_hhmm(bounds: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        QuietHoursInput.model_validate(bounds)


def test_package_wait_rejects_out_of_range_settings() -> None:
    with pytest.raises(ValidationError):
        ConditionAlertSettingsInput.model_validate(
            {
                "push_enabled": True,
                "email_enabled": False,
                "quiet_hours": None,
                "package_wait_hours": 0,
            }
        )


def test_holder_package_wait_setting_reschedules_pending_incident_alerts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A holder's new package wait applies to existing queued package notifications."""
    home_id, user_id, member_id, outbox_id = (uuid4() for _ in range(4))
    due_at = datetime(2026, 12, 1, 15, tzinfo=UTC)
    connection = _Connection([(outbox_id, due_at)])
    captured: dict[str, Any] = {}

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    def allow_holder(_connection: object, selected_home: UUID, selected_user: UUID) -> UUID:
        captured["holder_scope"] = (selected_home, selected_user)
        return member_id

    monkeypatch.setattr(routes, "connect", fake_connect)
    monkeypatch.setattr(routes, "account_holder_member_id", allow_holder)

    result = update_condition_alert_settings_endpoint(_api_settings())(
        home_id,
        ConditionAlertSettingsInput.model_validate(
            {
                "push_enabled": True,
                "email_enabled": False,
                "quiet_hours": None,
                "package_wait_hours": 5,
            }
        ),
        _request(user_id),
    )

    assert result["package_wait_hours"] == 5
    assert captured["holder_scope"] == (home_id, user_id)
    home_update = next(call for call in connection.calls if "UPDATE app.homes" in call[0])
    assert "package_wait_hours = %s" in home_update[0]
    home_params = home_update[1]
    assert isinstance(home_params, tuple) and home_params[0] == 5
    outbox_update = next(
        call for call in connection.calls if "UPDATE app.condition_alert_outbox" in call[0]
    )
    assert "incident.opened_at + (%s * INTERVAL '1 hour')" in outbox_update[0]
    outbox_params = outbox_update[1]
    assert isinstance(outbox_params, tuple) and outbox_params[0] == 5
    job_update = next(call for call in connection.calls if "UPDATE app.worker_jobs" in call[0])
    job_params = job_update[1]
    assert (
        isinstance(job_params, tuple)
        and job_params[0] == due_at
        and job_params[2] == f"condition-alert:{outbox_id}"
    )
