"""Tests for MCP's required invitation encryption key configuration."""

import pytest
from pydantic import SecretStr
from services.mcp.settings import Settings

from support_keys import SureSightTestKeys


def _settings(suresight_test_keys: SureSightTestKeys, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "postgresql://ro@example.test/db",
        "write_database_url": "postgresql://rw@example.test/db",
        "app_alembic_head": "005_confirmation_notice",
        "app_origin": "https://app.example.test",
        "session_signing_key": suresight_test_keys.secret("mcp-session-signing"),
        "invitation_token_encryption_keys": {
            1: SecretStr(suresight_test_keys.base64("mcp-invitation-encryption"))
        },
        "invitation_current_key_version": 1,
    }
    values.update(overrides)
    return Settings.model_validate(values)


def test_invitation_keyring_decodes_required_ring_encryption_key(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    settings = _settings(suresight_test_keys)

    assert settings.invitation_keyring.current_version == 1
    assert settings.invitation_keyring.keys == {
        1: suresight_test_keys.raw("mcp-invitation-encryption")
    }


def test_invitation_keyring_rejects_invalid_base64_without_exposing_value(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    settings = _settings(
        suresight_test_keys, invitation_token_encryption_keys={1: SecretStr("not-base64-secret")}
    )

    with pytest.raises(ValueError, match="not valid base64") as error:
        _ = settings.invitation_keyring
    assert "not-base64-secret" not in str(error.value)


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
