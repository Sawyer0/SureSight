"""Agent service configuration loaded from the process environment."""

from __future__ import annotations

import os
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from suresight_core.telemetry import validate_telemetry_configuration


class InspectSettingsError(ValueError):
    """Safe configuration error suitable for display by the inspection CLI."""


class InspectSettings(BaseSettings):
    """Database-only settings for the on-demand checkpoint inspection CLI."""

    model_config = SettingsConfigDict(env_prefix="")

    database_url: str

    @classmethod
    def load(cls) -> InspectSettings:
        """Load the required inspection database URL from the environment."""
        database_url = os.environ.get("DATABASE_URL")
        if not database_url:
            raise InspectSettingsError("DATABASE_URL must be configured")
        return cls(database_url=database_url)

    @staticmethod
    def reveal_allowed() -> bool:
        """Return whether this operator session explicitly allows checkpoint reveal."""
        return os.environ.get("SURESIGHT_INSPECT_ALLOW_REVEAL") == "1"


class Settings(BaseSettings):
    """Required database and health-listener settings for the agent service."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_AGENT_")

    database_url: str = Field()
    database_url_direct: str = Field()
    internal_token: SecretStr = Field()
    mcp_url: str = Field()
    session_signing_key: SecretStr = Field(validation_alias="SURESIGHT_MCP_SESSION_SIGNING_KEY")
    app_env: Literal["local", "development", "test", "staging", "production"] = Field(
        default="development", validation_alias="APP_ENV"
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO", validation_alias="SURESIGHT_LOG_LEVEL"
    )
    token_issuer: str = "suresight-host"
    token_audience: str = "suresight-mcp"
    langsmith_tracing: bool = Field(
        default=False,
        validation_alias=AliasChoices("SURESIGHT_AGENT_LANGSMITH_TRACING", "LANGSMITH_TRACING"),
    )
    langsmith_project_name: str = "suresight-agent"
    bedrock_model_id: str | None = None
    bedrock_fallback_model_id: str | None = None
    aws_region: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SURESIGHT_AGENT_AWS_REGION", "AWS_REGION"),
    )
    max_model_calls: int = Field(default=8, ge=2, le=50)
    max_tool_calls: int = Field(default=12, ge=1, le=100)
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

    @field_validator("internal_token")
    @classmethod
    def validate_internal_token(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_AGENT_INTERNAL_TOKEN must contain 32 bytes")
        return value

    @field_validator("session_signing_key")
    @classmethod
    def validate_session_signing_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_MCP_SESSION_SIGNING_KEY must contain 32 bytes")
        return value

    @model_validator(mode="after")
    def validate_telemetry(self) -> Settings:
        """Require central telemetry in staging and production deployments."""
        validate_telemetry_configuration(self.app_env, self.otlp_endpoint)
        return self

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required agent settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
