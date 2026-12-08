"""Worker service configuration loaded from the process environment."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Required database and private health-listener settings for the worker."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_WORKER_")

    database_url: str = Field()
    app_alembic_head: str = Field()
    health_host: str = "0.0.0.0"
    health_port: int = 8080

    @classmethod
    def load(cls) -> Settings:
        """Load and validate required worker settings from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
