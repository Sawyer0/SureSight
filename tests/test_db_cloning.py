"""Unit checks for the disposable PostgreSQL harness contract."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.engine import make_url

from db_cloning import build_database_url, role_creation_sql
from factories import HomeIdentity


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
