"""Direct database connection configuration for Alembic migrations."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class MigrationSettings(BaseSettings):
    """Require the non-pooler database URL used by schema migrations."""

    model_config = SettingsConfigDict()

    database_url_direct: str

    @classmethod
    def load(cls) -> MigrationSettings:
        """Load and validate DATABASE_URL_DIRECT from the process environment."""
        return cls()  # pyright: ignore[reportCallIssue]  # BaseSettings reads required fields from env.

    @property
    def sqlalchemy_url(self) -> str:
        """Return a SQLAlchemy URL using the installed psycopg 3 driver."""
        if self.database_url_direct.startswith("postgresql://"):
            return self.database_url_direct.replace("postgresql://", "postgresql+psycopg://", 1)
        if self.database_url_direct.startswith("postgres://"):
            return self.database_url_direct.replace("postgres://", "postgresql+psycopg://", 1)
        return self.database_url_direct
