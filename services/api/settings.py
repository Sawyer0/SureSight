"""Ingress API configuration loaded from the process environment."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.alexa.endpoints import validated_alexa_endpoint
from suresight_core.billing.settings import validate_billing_staging_override
from suresight_core.ring.crypto import TokenKeyring
from suresight_core.ring.keyrings import keyring_from_base64
from suresight_core.telemetry import validate_telemetry_configuration


class Settings(BaseSettings):
    """Required database and health-listener settings for the API service."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_API_", populate_by_name=True)

    database_url: str = Field()
    app_alembic_head: str = Field()
    app_env: Literal["local", "development", "test", "staging", "production"] = Field(
        default="development", validation_alias="APP_ENV"
    )
    billing_staging_override: bool = Field(
        default=False, validation_alias="SURESIGHT_BILLING_STAGING_OVERRIDE"
    )
    app_origin: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_API_APP_ORIGIN", "SURESIGHT_API_WEB_ORIGIN"),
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
    agent_internal_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("AGENT_INTERNAL_URL", "SURESIGHT_API_AGENT_INTERNAL_URL"),
    )
    agent_internal_token: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_AGENT_INTERNAL_TOKEN", "SURESIGHT_AGENT_INTERNAL_TOKEN"
        ),
    )
    resend_webhook_secret: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_RESEND_WEBHOOK_SECRET", "SURESIGHT_RESEND_WEBHOOK_SECRET"
        ),
    )
    web_session_signing_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_WEB_SESSION_SIGNING_KEY", "SURESIGHT_WEB_SESSION_SIGNING_KEY"
        ),
    )
    live_view_signing_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_LIVE_VIEW_SIGNING_KEY", "SURESIGHT_LIVE_VIEW_SIGNING_KEY"
        ),
    )
    account_purge_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_ACCOUNT_PURGE_DATABASE_URL",
            "SURESIGHT_ACCOUNT_PURGE_DATABASE_URL",
        ),
    )
    langgraph_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_LANGGRAPH_DATABASE_URL",
            "SURESIGHT_AGENT_DATABASE_URL",
        ),
    )
    media_s3_bucket: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_API_MEDIA_S3_BUCKET", "SURESIGHT_MEDIA_S3_BUCKET"),
    )
    aws_region: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_API_AWS_REGION", "AWS_REGION"),
    )
    sms_inbound_enabled: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "SURESIGHT_API_SMS_INBOUND_ENABLED", "SURESIGHT_SMS_INBOUND_ENABLED"
        ),
    )
    sms_inbound_signing_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "SURESIGHT_API_SMS_INBOUND_SIGNING_KEY",
            "SURESIGHT_SMS_INBOUND_SIGNING_KEY",
        ),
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
    alexa_skill_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_ALEXA_SKILL_ID", "SURESIGHT_API_ALEXA_SKILL_ID"),
    )
    alexa_smart_home_skill_id: str | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_SMART_HOME_SKILL_ID"
    )
    alexa_smart_home_bridge_secret: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_SMART_HOME_BRIDGE_SECRET"
    )
    alexa_lwa_client_id: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_LWA_CLIENT_ID"
    )
    alexa_lwa_client_secret: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_LWA_CLIENT_SECRET"
    )
    alexa_event_gateway_url: str | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_EVENT_GATEWAY_URL"
    )
    alexa_token_keys: dict[int, SecretStr] | None = Field(
        default=None, validation_alias="SURESIGHT_ALEXA_TOKEN_KEYS"
    )

    @field_validator(
        "alexa_skill_id", "alexa_smart_home_skill_id", "alexa_event_gateway_url", mode="before"
    )
    @classmethod
    def normalize_optional_alexa_text(cls, value: object) -> object:
        """Treat empty optional Compose values as absent so Smart Home stays disabled."""
        return None if value == "" else value

    @field_validator("alexa_lwa_client_id", "alexa_lwa_client_secret", mode="before")
    @classmethod
    def normalize_optional_alexa_secret(cls, value: object) -> object:
        """Treat empty optional Compose credentials as absent."""
        return None if value == "" else value

    @field_validator("alexa_token_keys", mode="before")
    @classmethod
    def normalize_optional_alexa_keys(cls, value: object) -> object:
        """Treat an empty optional key setting as unconfigured."""
        return None if value == "" else value

    @field_validator("alexa_smart_home_bridge_secret")
    @classmethod
    def validate_alexa_bridge_secret(cls, value: SecretStr | None) -> SecretStr | None:
        """Require a bridge key with enough entropy to authenticate relay requests."""
        if value is not None and not value.get_secret_value():
            return None
        if value is not None and len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_ALEXA_SMART_HOME_BRIDGE_SECRET must contain 32 bytes")
        return value

    @field_validator("alexa_event_gateway_url")
    @classmethod
    def validate_alexa_event_gateway_url(cls, value: str | None) -> str | None:
        """Restrict configured event delivery to an approved Alexa regional host."""
        if value:
            return validated_alexa_endpoint(value)
        return None

    @property
    def alexa_token_keyring(self) -> TokenKeyring:
        """Build the configured versioned LWA token keyring or fail when absent."""
        if not self.alexa_token_keys:
            raise ValueError("SURESIGHT_ALEXA_TOKEN_KEYS is required for Alexa Smart Home")
        current_version = max(self.alexa_token_keys)
        return keyring_from_base64(
            current_version,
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
        """Load and validate required API settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
