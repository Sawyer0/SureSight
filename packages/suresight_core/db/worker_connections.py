"""Bounded Postgres connection settings for durable worker operations."""

from __future__ import annotations

from typing import Any

from psycopg import Connection, connect


def connect_worker_database(
    database_url: str, *, autocommit: bool = True
) -> Connection[tuple[Any, ...]]:
    """Open a worker database connection with bounded connect and statement timeouts."""
    return connect(
        database_url,
        autocommit=autocommit,
        prepare_threshold=None,
        connect_timeout=5,
        options="-c statement_timeout=30000",
    )
