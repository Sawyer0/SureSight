"""Database probes used by service readiness endpoints."""

from __future__ import annotations

from psycopg import Connection


def check_app_readiness(connection: Connection[tuple[object, ...]], expected_head: str) -> None:
    """Fail unless the application schema is available at its expected head."""
    connection.execute("SELECT 1").fetchone()
    row = connection.execute("SELECT version_num FROM app.alembic_version").fetchone()
    if row is None or row[0] != expected_head:
        raise RuntimeError("The app schema is not at the configured Alembic head")


def check_agent_readiness(connection: Connection[tuple[object, ...]]) -> None:
    """Fail unless Postgres and all required LangGraph checkpoint tables exist."""
    connection.execute("SELECT 1").fetchone()
    rows = connection.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'langgraph'
          AND table_name IN (
              'checkpoints',
              'checkpoint_blobs',
              'checkpoint_writes',
              'checkpoint_migrations'
          )
        """
    ).fetchall()
    if len(rows) != 4:
        raise RuntimeError("LangGraph checkpoint tables are not initialized")
