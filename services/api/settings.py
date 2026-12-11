"""Ingress API configuration loaded from the process environment."""

from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    alexa_skill_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_ALEXA_SKILL_ID", "SURESIGHT_API_ALEXA_SKILL_ID"),
    )

    @model_validator(mode="after")
    def validate_billing_staging_override(self) -> Settings:
        """Require an explicit non-production environment for staging billing bypass."""
        if self.billing_staging_override:
            if "app_env" not in self.model_fields_set:
                raise ValueError("APP_ENV must be configured when the billing override is enabled")
            if self.app_env == "production":
                raise ValueError("SURESIGHT_BILLING_STAGING_OVERRIDE is forbidden in production")
        return self

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required API settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
