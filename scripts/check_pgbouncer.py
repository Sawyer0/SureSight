"""Send runtime-role and checkpointer traffic through transaction-mode PgBouncer."""

from __future__ import annotations

import asyncio
import os

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from scripts.check_pgbouncer_safety import scan_violations

from suresight_core.db.pools import create_read_pool, create_write_pool


def _required_url(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} must target the disposable PostgreSQL test database")
    return value


def _check_app_traffic() -> None:
    readonly_url = _required_url("SURESIGHT_TEST_PGBOUNCER_RO_DATABASE_URL")
    readwrite_url = _required_url("SURESIGHT_TEST_PGBOUNCER_RW_DATABASE_URL")
    with create_read_pool(readonly_url, min_size=1, max_size=1) as read_pool:
        read_pool.wait(timeout=30)
        with read_pool.connection() as connection:
            if not connection.autocommit or connection.prepare_threshold is not None:
                raise RuntimeError("App read pool must use autocommit with prepared statements off")
            identity = connection.execute(
                "SELECT current_user AS role, current_database() AS database, "
                "current_schema() AS schema"
            ).fetchone()
            if identity != ("suresight_ro", "test_gw0", "app"):
                raise RuntimeError(f"Unexpected app read connection identity: {identity}")
            connection.execute("SELECT count(*) FROM app.homes").fetchone()

    with create_write_pool(readwrite_url, min_size=1, max_size=1) as write_pool:
        write_pool.wait(timeout=30)
        with write_pool.connection() as connection:
            if not connection.autocommit or connection.prepare_threshold is not None:
                raise RuntimeError(
                    "App write pool must use autocommit with prepared statements off"
                )
            schema = connection.execute("SELECT current_schema()").fetchone()
            if schema != ("app",):
                raise RuntimeError(
                    f"App write role did not use its role-level search_path: {schema}"
                )
            connection.execute("SELECT count(*) FROM app.homes").fetchone()


async def _check_checkpointer_traffic() -> None:
    database_url = _required_url("SURESIGHT_TEST_PGBOUNCER_LANGGRAPH_DATABASE_URL")
    async with AsyncConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=1,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
        open=False,
    ) as pool:
        await pool.wait()
        async with pool.connection() as connection:
            if not connection.autocommit or connection.prepare_threshold is not None:
                raise RuntimeError(
                    "Checkpointer pool must use autocommit with prepared statements off"
                )
            cursor = await connection.execute(
                "SELECT current_user AS role, current_database() AS database, "
                "current_schema() AS schema"
            )
            identity = await cursor.fetchone()
            if identity is None or (
                identity["role"],
                identity["database"],
                identity["schema"],
            ) != ("langgraph_rw", "test_gw0", "langgraph"):
                raise RuntimeError(f"Unexpected checkpointer connection identity: {identity}")
            await connection.execute("SELECT count(*) FROM langgraph.checkpoints")


def main() -> None:
    source_failures = scan_violations()
    if source_failures:
        raise RuntimeError("; ".join(source_failures))
    _check_app_traffic()
    asyncio.run(_check_checkpointer_traffic())
    print("PgBouncer transaction-mode smoke check passed")


if __name__ == "__main__":
    main()
