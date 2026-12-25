"""Worker service configuration loaded from the process environment."""

from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.billing.settings import validate_billing_staging_override
from suresight_core.ring.crypto import TokenKeyring
from suresight_core.ring.keyrings import keyring_from_base64
from suresight_core.telemetry import validate_telemetry_configuration


class Settings(BaseSettings):
    """Required database and private health-listener settings for the worker."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_WORKER_", populate_by_name=True)

    database_url: str = Field()
    app_alembic_head: str = Field()
    app_env: Literal["local", "development", "test", "staging", "production"] = Field(
        default="development", validation_alias="APP_ENV"
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO", validation_alias="SURESIGHT_LOG_LEVEL"
    )
    billing_staging_override: bool = Field(
        default=False, validation_alias="SURESIGHT_BILLING_STAGING_OVERRIDE"
    )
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
    ring_token_expiry_interval_seconds: float = Field(default=60.0, gt=0)
    job_poll_interval_seconds: float = Field(default=1.0, gt=0)
    schedule_reconcile_interval_seconds: float = Field(default=60.0, gt=0)
    admin_operator_token: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_WORKER_ADMIN_OPERATOR_TOKEN"
    )
    agent_internal_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_WORKER_AGENT_INTERNAL_URL", "WORKER_AGENT_INTERNAL_URL"
        ),
    )
    agent_internal_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_WORKER_AGENT_INTERNAL_TOKEN", "WORKER_AGENT_INTERNAL_TOKEN"
        ),
    )
    ring_webhook_poll_interval_seconds: float = Field(default=1.0, gt=0)
    battery_health_sampling_enabled: bool = Field(
        default=False, validation_alias="SURESIGHT_WORKER_BATTERY_HEALTH_SAMPLING_ENABLED"
    )
    ring_kit_sensor_support_enabled: bool = Field(
        default=False, validation_alias="SURESIGHT_RING_KIT_SENSOR_SUPPORT_ENABLED"
    )
    ring_plug_control_enabled: bool = Field(
        default=False, validation_alias="SURESIGHT_RING_PLUG_CONTROL_ENABLED"
    )
    ring_switch_control_enabled: bool = Field(
        default=False, validation_alias="SURESIGHT_RING_SWITCH_CONTROL_ENABLED"
    )
    alexa_routine_control_enabled: bool = Field(
        default=False, validation_alias="SURESIGHT_ALEXA_ROUTINE_CONTROL_ENABLED"
    )
    weather_user_agent: str = Field(
        min_length=1,
        validation_alias="SURESIGHT_WEATHER_USER_AGENT",
    )
    weather_grid_cache_ttl_minutes: int = Field(default=360, gt=0)
    worker_id: str = Field(default_factory=lambda: f"worker-{uuid4()}")
    alexa_lwa_client_id: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_LWA_CLIENT_ID"
    )
    alexa_lwa_client_secret: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_LWA_CLIENT_SECRET"
    )
    alexa_token_keys: dict[int, SecretStr] | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_TOKEN_KEYS"
    )

    @field_validator("alexa_lwa_client_id", "alexa_lwa_client_secret", mode="before")
    @classmethod
    def normalize_optional_alexa_secret(cls, value: object) -> object:
        """Treat empty optional Compose credentials as unconfigured."""
        return None if value == "" else value

    @field_validator("agent_internal_url", "agent_internal_token", mode="before")
    @classmethod
    def normalize_optional_agent_setting(cls, value: object) -> object:
        """Treat empty optional Compose agent settings as unconfigured."""
        return None if value == "" else value

    @field_validator("alexa_token_keys", mode="before")
    @classmethod
    def normalize_optional_alexa_keys(cls, value: object) -> object:
        """Treat an empty optional key setting as unconfigured."""
        return None if value == "" else value

    @property
    def alexa_token_keyring(self) -> TokenKeyring:
        """Build the configured versioned LWA token keyring or fail when absent."""
        if not self.alexa_token_keys:
            raise ValueError("SURESIGHT_ALEXA_TOKEN_KEYS is required for Alexa Smart Home")
        return keyring_from_base64(
            max(self.alexa_token_keys),
            {version: key.get_secret_value() for version, key in self.alexa_token_keys.items()},
        )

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

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required worker settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
