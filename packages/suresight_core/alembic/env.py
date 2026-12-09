"""Alembic environment targeting the direct Postgres database URL."""

from __future__ import annotations

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from suresight_core.db.migration_settings import MigrationSettings

config = context.config


def run_migrations_offline() -> None:
    """Generate SQL using the configured direct database URL."""
    settings = MigrationSettings.load()
    context.configure(
        url=settings.sqlalchemy_url,
        target_metadata=None,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema="app",
        include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Apply migrations using a non-pooled direct database connection."""
    settings = MigrationSettings.load()
    engine = create_engine(settings.sqlalchemy_url, poolclass=NullPool)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=None,
            version_table_schema="app",
            include_schemas=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
