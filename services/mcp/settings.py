"""MCP service configuration loaded from the process environment."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.billing.settings import validate_billing_staging_override
from suresight_core.ring.crypto import TokenKeyring
from suresight_core.ring.keyrings import keyring_from_base64
from suresight_core.telemetry import validate_telemetry_configuration


class Settings(BaseSettings):
    """Required database and health-listener settings for MCP."""

    model_config = SettingsConfigDict(
        env_prefix="SURESIGHT_MCP_",
        populate_by_name=True,
    )

    database_url: str = Field()
    write_database_url: str = Field()
    app_alembic_head: str = Field()
    app_env: Literal["local", "development", "test", "staging", "production"] = Field(
        default="development", validation_alias="APP_ENV"
    )
    billing_staging_override: bool = Field(
        default=False, validation_alias="SURESIGHT_BILLING_STAGING_OVERRIDE"
    )
    app_origin: str = Field()
    session_signing_key: SecretStr
    live_view_signing_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_MCP_LIVE_VIEW_SIGNING_KEY", "SURESIGHT_LIVE_VIEW_SIGNING_KEY"
        ),
    )
    invitation_token_encryption_keys: dict[int, SecretStr] = Field(
        validation_alias=AliasChoices(
            "SURESIGHT_RING_TOKEN_ENCRYPTION_KEYS",
            "SURESIGHT_MCP_INVITATION_TOKEN_ENCRYPTION_KEYS",
        )
    )
    invitation_current_key_version: int = Field(
        validation_alias=AliasChoices(
            "SURESIGHT_RING_CURRENT_KEY_VERSION",
            "SURESIGHT_MCP_INVITATION_CURRENT_KEY_VERSION",
        )
    )
    token_issuer: str = "suresight-host"
    token_audience: str = "suresight-mcp"
    health_host: str = "0.0.0.0"
    health_port: int = 8080
    otlp_endpoint: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"),
    )
    otlp_headers: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_OTLP_HEADERS", "OTEL_EXPORTER_OTLP_HEADERS"),
    )

    @field_validator("session_signing_key")
    @classmethod
    def validate_session_signing_key(cls, value: SecretStr) -> SecretStr:
        """Require a strong configured key for HMAC-SHA256 session tokens."""
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_MCP_SESSION_SIGNING_KEY must contain 32 bytes")
        return value

    @model_validator(mode="after")
    def validate_billing_staging_override(self) -> Settings:
        """Require an explicit non-production environment for staging billing bypass."""
        validate_billing_staging_override(
            app_env=self.app_env,
            enabled=self.billing_staging_override,
            app_env_is_set="app_env" in self.model_fields_set,
        )
        validate_telemetry_configuration(self.app_env, self.otlp_endpoint)
        return self

    @property
    def invitation_keyring(self) -> TokenKeyring:
        """Build the invitation envelope keyring from the configured Ring keys."""
        return keyring_from_base64(
            self.invitation_current_key_version,
            {
                version: secret.get_secret_value()
                for version, secret in self.invitation_token_encryption_keys.items()
            },
        )

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required MCP settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
