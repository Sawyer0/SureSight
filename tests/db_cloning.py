"""Disposable PostgreSQL template setup for isolated pytest workers.

Enable this plugin with ``-p db_cloning --suresight-test-harness`` and set
the explicit superuser, test-admin, migrator, checkpointer, and runtime test
DSNs. The module never derives a privileged URL from the application DSN.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, Connection, connect, sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

_WORKSPACE = Path(__file__).resolve().parents[1]
_TEMPLATE_DATABASE = "suresight_template"
_MIGRATION_DATABASE = "test_migrations"
_APP_ROLES = (
    "suresight_migrator",
    "suresight_rw",
    "suresight_ro",
    "langgraph_rw",
    "langgraph_ro",
    "suresight_account_purge",
)
_ALL_TEST_ROLES = (*_APP_ROLES, "suresight_test_admin")


class HarnessConfigurationError(RuntimeError):
    """Raised when the disposable database harness is not safe to run."""


def _required_url(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise HarnessConfigurationError(f"{name} must name a dedicated test maintenance database")
    return value


def build_database_url(url: str, database: str) -> str:
    """Return a copy of a DSN targeting a named disposable database."""
    parsed = make_url(url)
    return parsed.set(database=database).render_as_string(hide_password=False)


def _admin_conninfo(url: str, database: str | None = None) -> str:
    parsed = make_url(url)
    if database is not None:
        parsed = parsed.set(database=database)
    return parsed.render_as_string(hide_password=False)


def role_creation_sql(role: str) -> sql.Composed:
    """Build an idempotent DO statement for a fixed harness role name."""
    attributes = sql.SQL("LOGIN CREATEDB") if role == "suresight_test_admin" else sql.SQL("LOGIN")
    return sql.SQL(
        "DO $role$ BEGIN "
        "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {role_literal}) THEN "
        "EXECUTE {create_sql}; END IF; END $role$"
    ).format(
        role_literal=sql.Literal(role),
        create_sql=sql.Literal(f"CREATE ROLE {role} {attributes.as_string()}"),
    )


def _verify_role_catalog(connection: Connection[Any]) -> None:
    result = connection.execute(
        """SELECT rolname, rolcanlogin, rolcreatedb, rolcreaterole
             FROM pg_roles WHERE rolname = 'suresight_test_admin'"""
    ).fetchone()
    if result is None or result[1] is not True or result[2] is not True or result[3] is True:
        raise HarnessConfigurationError(
            "suresight_test_admin must exist with CREATEDB and without CREATEROLE"
        )
    memberships = connection.execute(
        """SELECT 1 FROM pg_auth_members
             WHERE roleid = (SELECT oid FROM pg_roles WHERE rolname = 'suresight_test_admin')
                OR member = (SELECT oid FROM pg_roles WHERE rolname = 'suresight_test_admin')
             LIMIT 1"""
    ).fetchone()
    if memberships is not None:
        raise HarnessConfigurationError("suresight_test_admin must have no role memberships")


def _verify_production_bootstrap() -> None:
    bootstrap_file = _WORKSPACE / "packages/suresight_core/db/bootstrap_roles.sql"
    source = bootstrap_file.read_text(encoding="utf-8")
    if "suresight_test_admin" in source:
        raise HarnessConfigurationError(
            "test-only role suresight_test_admin must be absent from production bootstrap"
        )


def _setup_roles(superuser_url: str) -> None:
    with connect(superuser_url, autocommit=True) as connection:
        if connection.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone() != (True,):
            raise HarnessConfigurationError(
                "test superuser URL must connect as a PostgreSQL superuser"
            )
        for role in _ALL_TEST_ROLES:
            connection.execute(role_creation_sql(role))
        _verify_role_catalog(connection)


def setup_empty_template(superuser_url: str, admin_url: str) -> None:
    with connect(admin_url, autocommit=True) as admin_connection:
        if admin_connection.execute("SELECT current_user").fetchone() != ("suresight_test_admin",):
            raise HarnessConfigurationError(
                "test administrator URL must connect as suresight_test_admin"
            )
        _verify_role_catalog(admin_connection)
    with connect(superuser_url, autocommit=True) as superuser_connection:
        superuser_connection.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(_TEMPLATE_DATABASE)
            )
        )
    with connect(admin_url, autocommit=True) as admin_connection:
        admin_connection.execute(
            sql.SQL("CREATE DATABASE {} OWNER suresight_test_admin TEMPLATE template0").format(
                sql.Identifier(_TEMPLATE_DATABASE)
            )
        )
    with connect(_admin_conninfo(superuser_url, _TEMPLATE_DATABASE), autocommit=True) as connection:
        connection.execute("CREATE SCHEMA app AUTHORIZATION suresight_migrator")
        connection.execute("CREATE SCHEMA langgraph AUTHORIZATION langgraph_rw")
        connection.execute("GRANT USAGE, CREATE ON SCHEMA app TO suresight_migrator")
        connection.execute(
            "GRANT USAGE ON SCHEMA app TO suresight_rw, suresight_ro, suresight_account_purge"
        )
        connection.execute("GRANT USAGE, CREATE ON SCHEMA langgraph TO langgraph_rw")
        connection.execute("GRANT USAGE ON SCHEMA langgraph TO langgraph_ro")
        connection.execute("REVOKE ALL ON SCHEMA app FROM PUBLIC")
        connection.execute("REVOKE ALL ON SCHEMA langgraph FROM PUBLIC")
        connection.execute(
            """ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app
               GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO suresight_rw"""
        )
        connection.execute(
            """ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app
               GRANT USAGE, SELECT ON SEQUENCES TO suresight_rw"""
        )
        connection.execute(
            """ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app
               GRANT SELECT ON TABLES TO suresight_ro"""
        )
        connection.execute(
            """ALTER DEFAULT PRIVILEGES FOR ROLE langgraph_rw IN SCHEMA langgraph
               GRANT SELECT ON TABLES TO langgraph_ro"""
        )
        connection.execute("ALTER ROLE suresight_migrator SET search_path = app, pg_catalog")
        connection.execute("ALTER ROLE suresight_rw SET search_path = app, pg_catalog")
        connection.execute("ALTER ROLE suresight_ro SET search_path = app, pg_catalog")
        connection.execute("ALTER ROLE suresight_account_purge SET search_path = app, pg_catalog")
        connection.execute("ALTER ROLE langgraph_rw SET search_path = langgraph, pg_catalog")
        connection.execute("ALTER ROLE langgraph_ro SET search_path = langgraph, pg_catalog")


def _run_alembic(template_url: str) -> None:
    environment = os.environ.copy()
    migrator_url = build_database_url(template_url, _TEMPLATE_DATABASE)
    _require_current_user(migrator_url, "suresight_migrator")
    environment["DATABASE_URL_DIRECT"] = migrator_url
    subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"],
        cwd=_WORKSPACE,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


async def _setup_checkpointer(database_url: str) -> None:
    connection_url = build_database_url(database_url, _TEMPLATE_DATABASE)
    await _require_async_current_user(connection_url, "langgraph_rw")
    async with AsyncConnectionPool[AsyncConnection[DictRow]](
        conninfo=connection_url,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
        open=False,
    ) as pool:
        await pool.wait()
        await AsyncPostgresSaver(pool).setup()


def clone_database(
    superuser_url: str,
    admin_url: str,
    database: str,
    *,
    template: str = _TEMPLATE_DATABASE,
) -> None:
    with connect(superuser_url, autocommit=True) as superuser_connection:
        superuser_connection.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database))
        )
    with connect(admin_url, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE DATABASE {} OWNER suresight_test_admin TEMPLATE {}").format(
                sql.Identifier(database), sql.Identifier(template)
            )
        )


def _truncate_owned_schema(database_url: str, database: str, schema: str, owner: str) -> None:
    connection_url = build_database_url(database_url, database)
    _require_current_user(connection_url, owner)
    with connect(connection_url, autocommit=True) as connection:
        tables = connection.execute(
            """SELECT tablename FROM pg_tables
                 WHERE schemaname = %s AND tablename <> 'alembic_version'
                 ORDER BY tablename""",
            (schema,),
        ).fetchall()
        if not tables:
            return
        table_identifiers = sql.SQL(", ").join(
            sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(row[0]))
            for row in tables
        )
        connection.execute(
            sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY CASCADE").format(table_identifiers)
        )


def _truncate_worker_database(database: str) -> None:
    _truncate_owned_schema(
        _required_url("SURESIGHT_TEST_MIGRATOR_DATABASE_URL"),
        database,
        "app",
        "suresight_migrator",
    )
    _truncate_owned_schema(
        _required_url("SURESIGHT_TEST_LANGGRAPH_DATABASE_URL"),
        database,
        "langgraph",
        "langgraph_rw",
    )


def _require_current_user(database_url: str, expected_role: str) -> None:
    with connect(database_url, autocommit=True) as connection:
        current_user = connection.execute("SELECT current_user").fetchone()
        if current_user != (expected_role,):
            raise HarnessConfigurationError(
                f"database URL for {expected_role} connected as "
                f"{current_user[0] if current_user else 'unknown'}"
            )


async def _require_async_current_user(database_url: str, expected_role: str) -> None:
    async with AsyncConnectionPool[AsyncConnection[DictRow]](
        conninfo=database_url,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
        open=False,
    ) as pool:
        await pool.wait()
        async with pool.connection() as connection:
            current_user = await connection.execute("SELECT current_user AS role")
            actual_role = await current_user.fetchone()
            if actual_role is None or actual_role["role"] != expected_role:
                raise HarnessConfigurationError(
                    f"database URL for {expected_role} did not authenticate that role"
                )


def prepare_template() -> None:
    """Create the migrated template and checkpointer schema using owner roles."""
    _verify_production_bootstrap()
    superuser_url = _required_url("SURESIGHT_TEST_SUPERUSER_DATABASE_URL")
    admin_url = _required_url("SURESIGHT_TEST_ADMIN_DATABASE_URL")
    _setup_roles(superuser_url)
    setup_empty_template(superuser_url, admin_url)
    _run_alembic(_required_url("SURESIGHT_TEST_MIGRATOR_DATABASE_URL"))
    asyncio.run(_setup_checkpointer(_required_url("SURESIGHT_TEST_LANGGRAPH_DATABASE_URL")))


def prepare_worker_databases(admin_url: str, worker_ids: list[str]) -> dict[str, str]:
    """Clone one database per worker and a dedicated migration database."""
    superuser_url = _required_url("SURESIGHT_TEST_SUPERUSER_DATABASE_URL")
    databases = {worker_id: f"test_{worker_id}" for worker_id in worker_ids}
    for database in (*databases.values(), _MIGRATION_DATABASE):
        clone_database(superuser_url, admin_url, database)
    return databases


def _worker_ids(config: pytest.Config, specs: list[Any] | None = None) -> list[str]:
    if specs:
        return [str(spec.id) for spec in specs]
    workers = config.getoption("numprocesses", default=0)
    if isinstance(workers, int) and workers > 0:
        return [f"gw{index}" for index in range(workers)]
    return ["gw0"]


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_setupnodes(config: pytest.Config, specs: list[Any]) -> None:
    """Build all databases in the controller before xdist workers start."""
    if not config.getoption("suresight_test_harness", default=False):
        return
    admin_url = _required_url("SURESIGHT_TEST_ADMIN_DATABASE_URL")
    databases = prepare_worker_databases(admin_url, _worker_ids(config, specs))
    config._suresight_worker_databases = databases  # type: ignore[attr-defined]


@pytest.hookimpl(optionalhook=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    """Prepare the role-owned template in the controller before worker startup."""
    config = session.config
    if config.getoption("suresight_test_harness", default=False) and not hasattr(
        config, "workerinput"
    ):
        prepare_template()
        if not config.pluginmanager.hasplugin("xdist"):
            admin_url = _required_url("SURESIGHT_TEST_ADMIN_DATABASE_URL")
            databases = prepare_worker_databases(admin_url, ["gw0"])
            database_name = databases["gw0"]
            database_url = build_database_url(
                _required_url("SURESIGHT_TEST_SUPERUSER_DATABASE_URL"), database_name
            )
            readwrite_url = build_database_url(
                _required_url("SURESIGHT_TEST_RW_DATABASE_URL"), databases["gw0"]
            )
            os.environ["SURESIGHT_TEST_DATABASE_URL"] = database_url
            os.environ["SURESIGHT_TEST_RW_DATABASE_URL"] = readwrite_url
            config._suresight_worker_databases = databases  # type: ignore[attr-defined]


@pytest.hookimpl(optionalhook=True)
def pytest_configure(config: pytest.Config) -> None:
    """Point worker integration settings at the pre-created isolated database."""
    workerinput = getattr(config, "workerinput", {})
    database_url = workerinput.get("suresight_database_url")
    if database_url:
        os.environ["SURESIGHT_TEST_DATABASE_URL"] = str(database_url)
        os.environ["SURESIGHT_TEST_RW_DATABASE_URL"] = str(
            workerinput["suresight_readwrite_database_url"]
        )


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    """Send each worker its dedicated database name before it starts."""
    databases = getattr(node.config, "_suresight_worker_databases", None)
    if databases is not None:
        database_name = databases[node.gateway.id]
        node.workerinput["suresight_database_name"] = database_name
        node.workerinput["suresight_database_url"] = build_database_url(
            _required_url("SURESIGHT_TEST_SUPERUSER_DATABASE_URL"), database_name
        )
        node.workerinput["suresight_readwrite_database_url"] = build_database_url(
            _required_url("SURESIGHT_TEST_RW_DATABASE_URL"), database_name
        )


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("suresight database harness")
    group.addoption(
        "--suresight-test-harness",
        action="store_true",
        default=False,
        help="create disposable PostgreSQL databases for this test session",
    )


@pytest.fixture(scope="session")
def suresight_database_name(request: pytest.FixtureRequest) -> str:
    """Expose the already-cloned database assigned to this worker."""
    if not request.config.getoption("suresight_test_harness"):
        raise HarnessConfigurationError(
            "use --suresight-test-harness to request disposable databases"
        )
    workerinput = getattr(request.config, "workerinput", {})
    if "suresight_database_name" in workerinput:
        return str(workerinput["suresight_database_name"])
    database_map = getattr(request.config, "_suresight_worker_databases", None)
    if database_map is None:
        raise HarnessConfigurationError("controller did not prepare a worker database")
    return database_map["gw0"]


@pytest.fixture
def tier1a_connection(suresight_database_name: str) -> Any:
    """Yield a savepoint-isolated connection for single-connection tests."""
    database_url = build_database_url(
        _required_url("SURESIGHT_TEST_RW_DATABASE_URL"), suresight_database_name
    )
    _require_current_user(database_url, "suresight_rw")
    with connect(database_url, autocommit=True) as connection:
        connection.execute("BEGIN")
        connection.execute("SAVEPOINT tier1a")
        try:
            yield connection
        finally:
            connection.execute("ROLLBACK TO SAVEPOINT tier1a")
            connection.execute("RELEASE SAVEPOINT tier1a")
            connection.rollback()


@pytest.fixture
def tier1b_connection(suresight_database_name: str) -> Any:
    """Yield a committed-transaction connection for role and lock tests."""
    database_url = build_database_url(
        _required_url("SURESIGHT_TEST_RW_DATABASE_URL"), suresight_database_name
    )
    _require_current_user(database_url, "suresight_rw")
    _truncate_worker_database(suresight_database_name)
    try:
        with connect(database_url, autocommit=True) as connection:
            yield connection
    finally:
        _truncate_worker_database(suresight_database_name)


@pytest.fixture
def tier1b_role_connections(suresight_database_name: str) -> Any:
    """Yield committed connections authenticated as app and LangGraph roles."""
    role_urls = {
        "suresight_rw": _required_url("SURESIGHT_TEST_RW_DATABASE_URL"),
        "suresight_ro": _required_url("SURESIGHT_TEST_RO_DATABASE_URL"),
        "langgraph_rw": _required_url("SURESIGHT_TEST_LANGGRAPH_DATABASE_URL"),
    }
    _truncate_worker_database(suresight_database_name)
    try:
        with ExitStack() as stack:
            connections: dict[str, Any] = {}
            for role, base_url in role_urls.items():
                connection_url = build_database_url(base_url, suresight_database_name)
                _require_current_user(connection_url, role)
                connections[role] = stack.enter_context(connect(connection_url, autocommit=True))
            yield connections
    finally:
        _truncate_worker_database(suresight_database_name)
