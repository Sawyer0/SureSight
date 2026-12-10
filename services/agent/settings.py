"""Agent service configuration loaded from the process environment."""

from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Required database and health-listener settings for the agent service."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_AGENT_")

    database_url: str = Field()
    database_url_direct: str = Field()
    internal_token: SecretStr = Field()
    mcp_url: str = Field()
    session_signing_key: SecretStr = Field(validation_alias="SURESIGHT_MCP_SESSION_SIGNING_KEY")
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

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required agent settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
