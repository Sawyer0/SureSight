"""Run the application migration round trip on the harness-owned test database."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from psycopg import connect
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
MIGRATION_DATABASE = "test_migrations"


def database_url_for(database_url: str, database: str = MIGRATION_DATABASE) -> str:
    """Retarget a direct PostgreSQL URL to the harness migration clone."""
    return make_url(database_url).set(database=database).render_as_string(hide_password=False)


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} must point to the disposable migration harness")
    return value


def _verify_migration_database(admin_url: str, migrator_url: str) -> str:
    migration_admin_url = database_url_for(admin_url)
    migration_url = database_url_for(migrator_url)
    with connect(migration_admin_url, autocommit=True) as connection:
        owner = connection.execute(
            """SELECT current_user, pg_get_userbyid(datdba)
                 FROM pg_database WHERE datname = current_database()"""
        ).fetchone()
    if owner != ("suresight_test_admin", "suresight_test_admin"):
        raise RuntimeError("test_migrations must be owned by suresight_test_admin")
    with connect(migration_url, autocommit=True) as connection:
        identity = connection.execute("SELECT current_user, current_database()").fetchone()
    if identity != ("suresight_migrator", MIGRATION_DATABASE):
        raise RuntimeError("migration URL must connect as suresight_migrator to test_migrations")
    return migration_url


def run_migration_cycle() -> None:
    """Run upgrade, one-step downgrade, then upgrade again in test_migrations."""
    migration_url = _verify_migration_database(
        _required_environment("SURESIGHT_TEST_ADMIN_DATABASE_URL"),
        _required_environment("SURESIGHT_TEST_MIGRATOR_DATABASE_URL"),
    )
    environment = os.environ.copy()
    environment["DATABASE_URL_DIRECT"] = migration_url
    environment["SURESIGHT_TEST_DATABASE_URL"] = migration_url
    for arguments in (("upgrade", "head"), ("downgrade", "-1"), ("upgrade", "head")):
        command = [sys.executable, "-m", "alembic", "-c", "alembic.ini", *arguments]
        print(f"$ {' '.join(command)}", flush=True)
        subprocess.run(command, cwd=ROOT, env=environment, check=True)


if __name__ == "__main__":
    run_migration_cycle()
