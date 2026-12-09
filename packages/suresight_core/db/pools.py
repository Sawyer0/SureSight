"""PostgreSQL connection pools configured for direct and pooled endpoints."""

from __future__ import annotations

from psycopg_pool import ConnectionPool


def create_runtime_pool(
    dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
) -> ConnectionPool:
    """Create a PgBouncer-safe runtime pool for an explicitly selected role."""
    if not dsn:
        raise ValueError("A PostgreSQL DSN is required to create a connection pool")
    if min_size < 0 or max_size < 1 or min_size > max_size:
        raise ValueError("Pool sizes must satisfy 0 <= min_size <= max_size")

    return ConnectionPool(
        conninfo=dsn,
        min_size=min_size,
        max_size=max_size,
        kwargs={"autocommit": True, "prepare_threshold": None},
        open=True,
    )


def create_migration_pool(
    direct_dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 2,
) -> ConnectionPool:
    """Create a pool for migrations using the direct, non-pooler DSN."""
    if not direct_dsn:
        raise ValueError("DATABASE_URL_DIRECT is required for migration connections")
    return create_runtime_pool(direct_dsn, min_size=min_size, max_size=max_size)


def create_read_pool(
    readonly_dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
) -> ConnectionPool:
    """Create a runtime pool from the explicitly configured read-only role DSN."""
    if not readonly_dsn:
        raise ValueError("A read-only PostgreSQL DSN is required")
    return create_runtime_pool(readonly_dsn, min_size=min_size, max_size=max_size)


def create_write_pool(
    readwrite_dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
) -> ConnectionPool:
    """Create a runtime pool from the explicitly configured read-write role DSN."""
    if not readwrite_dsn:
        raise ValueError("A read-write PostgreSQL DSN is required")
    return create_runtime_pool(readwrite_dsn, min_size=min_size, max_size=max_size)
