"""MCP service configuration loaded from the process environment."""

from __future__ import annotations

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Required database and health-listener settings for MCP."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_MCP_")

    database_url: str = Field()
    write_database_url: str = Field()
    app_alembic_head: str = Field()
    session_signing_key: SecretStr
    token_issuer: str = "suresight-host"
    token_audience: str = "suresight-mcp"
    health_host: str = "0.0.0.0"
    health_port: int = 8080

    @field_validator("session_signing_key")
    @classmethod
    def validate_session_signing_key(cls, value: SecretStr) -> SecretStr:
        """Require a strong configured key for HMAC-SHA256 session tokens."""
        if len(value.get_secret_value().encode("utf-8")) < 32:
            raise ValueError("SURESIGHT_MCP_SESSION_SIGNING_KEY must contain 32 bytes")
        return value

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required MCP settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
