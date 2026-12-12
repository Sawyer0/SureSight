"""Shared staging billing override validation across service settings."""

from __future__ import annotations

import pytest
from services.api.settings import Settings as ApiSettings
from services.worker.settings import Settings as WorkerSettings

from support_keys import SureSightTestKeys


def test_api_settings_reject_override_without_explicit_environment() -> None:
    """Stage 4 billing overrides require an explicit non-production environment."""
    with pytest.raises(ValueError, match="APP_ENV must be configured"):
        ApiSettings.model_validate(
            {
                "database_url": "postgresql://api@example.test/db",
                "app_alembic_head": "head",
                "billing_staging_override": True,
            }
        )


def test_worker_settings_rejects_production_billing_override(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Stage 4 billing overrides are rejected for production workers."""
    with pytest.raises(ValueError, match="forbidden in production"):
        WorkerSettings.model_validate(
            {
                "database_url": "postgresql://worker@example.test/db",
                "app_alembic_head": "head",
                "app_env": "production",
                "billing_staging_override": True,
                "weather_user_agent": "SureSight test worker",
                "agent_internal_url": "http://agent",
                "agent_internal_token": suresight_test_keys.secret("billing-settings-agent"),
            }
        )


def test_worker_settings_accepts_explicit_staging_billing_override(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Stage 4 staging workers may explicitly enable billing test overrides."""
    settings = WorkerSettings.model_validate(
        {
            "database_url": "postgresql://worker@example.test/db",
            "app_alembic_head": "head",
            "app_env": "staging",
            "otlp_endpoint": "http://collector.example.test:4318",
            "billing_staging_override": True,
            "weather_user_agent": "SureSight test worker",
            "agent_internal_url": "http://agent",
            "agent_internal_token": suresight_test_keys.secret("billing-settings-agent"),
        }
    )

    assert settings.billing_staging_override is True
