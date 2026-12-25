"""Unit checks for the disposable PostgreSQL harness contract."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.engine import make_url

import db_cloning
from db_cloning import build_database_url, clone_database, role_creation_sql, setup_empty_template
from factories import HomeIdentity


class _FakeQueryResult:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


class _FakeDatabaseConnection:
    def __init__(self, url: str, statements: list[tuple[str, str]]) -> None:
        self.url = url
        self.statements = statements

    def __enter__(self) -> _FakeDatabaseConnection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, statement: Any, _params: object = None) -> _FakeQueryResult:
        query = statement.as_string() if hasattr(statement, "as_string") else str(statement)
        self.statements.append((self.url, query))
        if query == "SELECT current_user":
            return _FakeQueryResult(("suresight_test_admin",))
        if "pg_auth_members" in query:
            return _FakeQueryResult(None)
        if "FROM pg_roles WHERE rolname" in query:
            return _FakeQueryResult(("suresight_test_admin", True, True, False))
        return _FakeQueryResult(None)


def test_test_admin_role_creation_is_guarded_and_minimally_privileged() -> None:
    """OpenSpec: Postgres template cloning creates a guarded test-only admin role."""
    statement = role_creation_sql("suresight_test_admin").as_string()

    assert "pg_roles" in statement
    assert "CREATE ROLE suresight_test_admin LOGIN CREATEDB" in statement
    assert "CREATEROLE" not in statement


def test_test_admin_role_is_absent_from_production_bootstrap() -> None:
    """OpenSpec: the disposable test-only role is not deployed to application databases."""
    bootstrap_path = Path(__file__).parents[1] / "packages/suresight_core/db/bootstrap_roles.sql"

    assert "suresight_test_admin" not in bootstrap_path.read_text(encoding="utf-8")


def test_worker_url_changes_only_the_selected_database() -> None:
    """OpenSpec: template cloning keeps each worker on its own cloned database."""
    source = "postgresql://test-role:private@localhost/maintenance?sslmode=disable"

    result = make_url(build_database_url(source, "test_gw2"))

    assert result.database == "test_gw2"
    assert result.username == "test-role"
    assert result.password == "private"
    assert result.query["sslmode"] == "disable"


def test_home_factory_generates_independent_row_ids() -> None:
    """OpenSpec: Tier 1B fixtures isolate committed rows with factory IDs."""
    first = HomeIdentity.create()
    second = HomeIdentity.create()

    first_ids = {
        first.home_id,
        first.holder_user_id,
        first.resident_user_id,
        first.holder_member_id,
        first.resident_member_id,
    }
    assert len(first_ids) == 5
    assert first.home_id != second.home_id


def test_template_and_worker_database_drops_use_superuser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec: restricted test admin creates clones while superuser drops old databases."""
    statements: list[tuple[str, str]] = []

    def fake_connect(url: str, **_kwargs: object) -> _FakeDatabaseConnection:
        return _FakeDatabaseConnection(url, statements)

    monkeypatch.setattr(db_cloning, "connect", fake_connect)
    superuser_url = "postgresql://postgres@db.test/postgres"
    admin_url = "postgresql://suresight_test_admin@db.test/postgres"

    setup_empty_template(superuser_url, admin_url)
    clone_database(superuser_url, admin_url, "test_gw0")

    drops = [(url, query) for url, query in statements if query.startswith("DROP DATABASE")]
    creates = [(url, query) for url, query in statements if query.startswith("CREATE DATABASE")]
    assert drops == [
        (superuser_url, 'DROP DATABASE IF EXISTS "suresight_template" WITH (FORCE)'),
        (superuser_url, 'DROP DATABASE IF EXISTS "test_gw0" WITH (FORCE)'),
    ]
    assert creates == [
        (
            admin_url,
            'CREATE DATABASE "suresight_template" OWNER suresight_test_admin TEMPLATE template0',
        ),
        (
            admin_url,
            'CREATE DATABASE "test_gw0" OWNER suresight_test_admin TEMPLATE "suresight_template"',
        ),
    ]
