"""Tests for MCP's authentication and deployment configuration."""

import pytest
from services.mcp.settings import Settings

from support_keys import SureSightTestKeys


def _settings(suresight_test_keys: SureSightTestKeys, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql://ro@example.test/db",
        "write_database_url": "postgresql://rw@example.test/db",
        "app_alembic_head": "005_confirmation_notice",
        "app_origin": "https://app.example.test",
        "session_signing_key": suresight_test_keys.secret("mcp-session-signing"),
    }
    values.update(overrides)
    return Settings.model_validate(values)


def test_billing_staging_override_requires_explicit_non_production_environment(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    with pytest.raises(ValueError, match="APP_ENV must be configured"):
        _settings(suresight_test_keys, billing_staging_override=True)
    with pytest.raises(ValueError, match="forbidden in production"):
        _settings(suresight_test_keys, app_env="production", billing_staging_override=True)
    assert _settings(
        suresight_test_keys,
        app_env="staging",
        otlp_endpoint="http://collector.example.test:4318",
        billing_staging_override=True,
    ).billing_staging_override
