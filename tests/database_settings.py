"""Configuration for real-Postgres integration tests."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseSettings(BaseSettings):
    """Required administrator DSN for Postgres integration tests."""

    model_config = SettingsConfigDict(env_prefix="SURESIGHT_TEST_")

    database_url: str

    @classmethod
    def load(cls) -> DatabaseSettings:
        """Load and validate the required test DSN from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.
