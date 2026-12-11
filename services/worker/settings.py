"""Worker service configuration loaded from the process environment."""

from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Required database and private health-listener settings for the worker."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_WORKER_", populate_by_name=True)

    database_url: str = Field()
    app_alembic_head: str = Field()
    app_env: Literal["local", "development", "test", "staging", "production"] = Field(
        default="development", validation_alias="APP_ENV"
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
    confirmation_expiry_interval_seconds: float = Field(default=60.0, gt=0)
    confirmation_expiry_batch_size: int = Field(default=100, gt=0)
    job_poll_interval_seconds: float = Field(default=1.0, gt=0)
    schedule_reconcile_interval_seconds: float = Field(default=60.0, gt=0)
    text_enabled: bool = Field(default=False, validation_alias="SURESIGHT_TEXT_ENABLED")
    admin_operator_token: SecretStr | None = Field(
        default=None, validation_alias="SURESIGHT_WORKER_ADMIN_OPERATOR_TOKEN"
    )
    ring_webhook_poll_interval_seconds: float = Field(default=1.0, gt=0)
    weather_user_agent: str = Field(
        min_length=1,
        validation_alias="SURESIGHT_WEATHER_USER_AGENT",
    )
    weather_grid_cache_ttl_minutes: int = Field(default=360, gt=0)
    worker_id: str = Field(default_factory=lambda: f"worker-{uuid4()}")
    agent_internal_url: str = Field(
        validation_alias=AliasChoices("AGENT_INTERNAL_URL", "SURESIGHT_WORKER_AGENT_INTERNAL_URL")
    )
    agent_internal_token: SecretStr = Field(
        validation_alias=AliasChoices(
            "SURESIGHT_AGENT_INTERNAL_TOKEN",
            "SURESIGHT_WORKER_AGENT_INTERNAL_TOKEN",
        )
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
        """Load and validate required worker settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.


class SloBudgetSettings(BaseSettings):
    """Required database configuration for the rolling SLO deploy gate."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_SLO_")

    database_url: str = Field(min_length=1)
