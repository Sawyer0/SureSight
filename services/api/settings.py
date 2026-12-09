"""Ingress API configuration loaded from the process environment."""

from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Required database and health-listener settings for the API service."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_API_")

    database_url: str = Field()
    app_alembic_head: str = Field()
    health_host: str = "0.0.0.0"
    health_port: int = 8080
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

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required API settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
