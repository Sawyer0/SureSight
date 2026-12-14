"""Default-off server gates for Ring hardware and Alexa routine capabilities."""

from __future__ import annotations

import pytest
from services.api.settings import Settings as ApiSettings
from services.worker.settings import Settings as WorkerSettings

_CAPABILITY_FLAGS = {
    "ring_kit_sensor_support_enabled": "SURESIGHT_RING_KIT_SENSOR_SUPPORT_ENABLED",
    "ring_plug_control_enabled": "SURESIGHT_RING_PLUG_CONTROL_ENABLED",
    "ring_switch_control_enabled": "SURESIGHT_RING_SWITCH_CONTROL_ENABLED",
    "alexa_routine_control_enabled": "SURESIGHT_ALEXA_ROUTINE_CONTROL_ENABLED",
}


def _api_settings() -> ApiSettings:
    return ApiSettings(
        database_url="postgresql://api@example.test/suresight",
        app_alembic_head="041_condition_alert_outbox",
    )


def _worker_settings() -> WorkerSettings:
    return WorkerSettings(
        database_url="postgresql://worker@example.test/suresight",
        app_alembic_head="041_condition_alert_outbox",
        weather_user_agent="SureSight capability flag tests",
    )


def test_unsupported_capability_flags_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """API and worker configurations leave every unverified path disabled by default."""
    for environment_name in _CAPABILITY_FLAGS.values():
        monkeypatch.delenv(environment_name, raising=False)

    for settings in (_api_settings(), _worker_settings()):
        for field_name in _CAPABILITY_FLAGS:
            assert getattr(settings, field_name) is False


@pytest.mark.parametrize(("field_name", "environment_name"), _CAPABILITY_FLAGS.items())
def test_capability_flags_are_explicitly_configurable(
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
    environment_name: str,
) -> None:
    """Each server setting accepts its dedicated environment switch."""
    monkeypatch.setenv(environment_name, "true")

    assert getattr(_api_settings(), field_name) is True
    assert getattr(_worker_settings(), field_name) is True
