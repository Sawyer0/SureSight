"""PostgreSQL role isolation and pool configuration integration tests."""

from __future__ import annotations

from typing import Protocol
from uuid import uuid4

import pytest
from psycopg import connect, sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import InsufficientPrivilege
from psycopg_pool import ConnectionPool
from services.mcp.database import ToolDatabasePools

from database_settings import DatabaseSettings
from suresight_core.db.pools import create_migration_pool, create_runtime_pool


class PoolFactory(Protocol):
    """Factory signature shared by runtime and migration connection pools."""

    def __call__(
        self,
        dsn: str,
        *,
        min_size: int,
        max_size: int,
    ) -> ConnectionPool: ...


def test_bootstrap_roles_and_default_privileges() -> None:
    """Verify production roles, app grants, and future-object privileges."""
    dsn = DatabaseSettings.load().database_url
    suffix = uuid4().hex
    table_name = f"role_probe_{suffix}"
    sequence_name = f"role_probe_{suffix}_id_seq"
    graph_table_name = f"checkpoint_role_probe_{suffix}"

    try:
        with connect(dsn, autocommit=True) as connection:
            role_rows = connection.execute(
                """
                SELECT rolname, rolsuper, rolconfig
                FROM pg_roles
                WHERE rolname = ANY(%s)
                """,
                [
                    [
                        "suresight_migrator",
                        "suresight_rw",
                        "suresight_ro",
                        "langgraph_rw",
                        "langgraph_ro",
                        "suresight_account_purge",
                    ]
                ],
            ).fetchall()
            assert len(role_rows) == 6
            assert all(not row[1] for row in role_rows)
            assert (
                connection.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname = 'suresight_test_admin'"
                ).fetchone()
                is None
            )

            expected_paths = {
                "suresight_migrator": "search_path=app, pg_catalog",
                "suresight_rw": "search_path=app, pg_catalog",
                "suresight_ro": "search_path=app, pg_catalog",
                "suresight_account_purge": "search_path=app, pg_catalog",
                "langgraph_rw": "search_path=langgraph, pg_catalog",
                "langgraph_ro": "search_path=langgraph, pg_catalog",
            }
            role_configs = {row[0]: row[2] for row in role_rows}
            for role_name, expected_path in expected_paths.items():
                assert role_configs[role_name] is not None
                assert expected_path in role_configs[role_name]

            connection.execute("SET ROLE suresight_migrator")
            connection.execute(
                sql.SQL("CREATE SEQUENCE app.{} ").format(sql.Identifier(sequence_name))
            )
            connection.execute(
                sql.SQL("CREATE TABLE app.{} (id BIGINT DEFAULT nextval({}))").format(
                    sql.Identifier(table_name), sql.Literal(f"app.{sequence_name}")
                )
            )
            connection.execute("RESET ROLE")
            connection.execute("SET ROLE langgraph_rw")
            connection.execute(
                sql.SQL("CREATE TABLE langgraph.{} (id BIGINT PRIMARY KEY, value TEXT)").format(
                    sql.Identifier(graph_table_name)
                )
            )
            connection.execute("RESET ROLE")

        probe_table = sql.Identifier("app", table_name)
        probe_sequence = sql.Identifier("app", sequence_name)
        with connect(dsn, autocommit=True) as connection:
            connection.execute("SET ROLE suresight_ro")
            assert connection.execute(
                sql.SQL("SELECT count(*) FROM {}").format(probe_table)
            ).fetchone() == (0,)
            with pytest.raises(InsufficientPrivilege):
                connection.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(probe_table))

        with connect(dsn, autocommit=True) as connection:
            connection.execute("SET ROLE suresight_rw")
            assert connection.execute(
                sql.SQL("INSERT INTO {} DEFAULT VALUES RETURNING id").format(probe_table)
            ).fetchone() == (1,)
            assert connection.execute(
                sql.SQL("SELECT last_value FROM {}").format(probe_sequence)
            ).fetchone() == (1,)

        with connect(dsn, autocommit=True) as connection:
            connection.execute("SET ROLE langgraph_rw")
            with pytest.raises(InsufficientPrivilege):
                connection.execute(sql.SQL("SELECT id FROM {}").format(probe_table))

        graph_table = sql.Identifier("langgraph", graph_table_name)
        with connect(dsn, autocommit=True) as connection:
            connection.execute("SET ROLE langgraph_ro")
            assert connection.execute(
                sql.SQL("SELECT count(*) FROM {}").format(graph_table)
            ).fetchone() == (0,)
            with pytest.raises(InsufficientPrivilege):
                connection.execute(
                    sql.SQL("INSERT INTO {} (id, value) VALUES (1, 'blocked')").format(graph_table)
                )
            with pytest.raises(InsufficientPrivilege):
                connection.execute(sql.SQL("SELECT id FROM {}").format(probe_table))

        with connect(dsn, autocommit=True) as connection:
            connection.execute("SET ROLE suresight_account_purge")
            with pytest.raises(InsufficientPrivilege):
                connection.execute(sql.SQL("SELECT id FROM {}").format(probe_table))
    finally:
        with connect(dsn, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP TABLE IF EXISTS app.{} ").format(sql.Identifier(table_name))
            )
            connection.execute(
                sql.SQL("DROP SEQUENCE IF EXISTS app.{} ").format(sql.Identifier(sequence_name))
            )
            connection.execute(
                sql.SQL("DROP TABLE IF EXISTS langgraph.{} ").format(
                    sql.Identifier(graph_table_name)
                )
            )


@pytest.mark.parametrize("pool_factory", [create_runtime_pool, create_migration_pool])
def test_database_pool_uses_pooler_safe_connection_options(
    pool_factory: PoolFactory,
) -> None:
    """Verify runtime and direct-migration pools use safe psycopg options."""
    dsn = DatabaseSettings.load().database_url
    pool = pool_factory(dsn, min_size=1, max_size=1)
    try:
        with pool.connection() as connection:
            assert connection.autocommit is True
            assert connection.prepare_threshold is None
            assert connection.execute("SELECT 1").fetchone() == (1,)
    finally:
        pool.close()


def test_mcp_tool_pool_router_uses_readonly_and_readwrite_roles() -> None:
    """The fixed MCP tool mapping connects with the least-privilege DB roles."""
    base_dsn = DatabaseSettings.load().database_url
    pools = ToolDatabasePools(
        make_conninfo(base_dsn, user="suresight_ro"),
        make_conninfo(base_dsn, user="suresight_rw"),
    )
    try:
        with pools.for_tool("home_read").connection() as connection:
            assert connection.execute("SELECT current_user").fetchone() == ("suresight_ro",)
            with pytest.raises(InsufficientPrivilege):
                connection.execute(
                    "INSERT INTO app.users (id, display_name) VALUES (%s, %s)",
                    (uuid4(), "MCP pool role probe"),
                )

        with pools.for_tool("change").connection() as connection:
            assert connection.execute("SELECT current_user").fetchone() == ("suresight_rw",)

        with pytest.raises(ValueError, match="No database role is configured"):
            pools.for_tool("unknown_tool")
    finally:
        pools.close()
