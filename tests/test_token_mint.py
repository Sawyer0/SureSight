"""Safety tests for the token_mint.py non-production guard."""

from __future__ import annotations

import pytest

from token_mint import validate_token_mint_environment


def test_token_mint_refuses_production_app_environment() -> None:
    """Requirement: Non-production guard on token_mint.py blocks production APP_ENV."""
    with pytest.raises(RuntimeError, match="APP_ENV is production"):
        validate_token_mint_environment(
            app_env="production",
            database_url_direct="postgresql://test-db:5432/suresight",
            production_database_host="prod-db.example.test",
        )


def test_token_mint_refuses_production_database_host() -> None:
    """Requirement: Non-production guard on token_mint.py blocks the production DB host."""
    with pytest.raises(RuntimeError, match="production database host"):
        validate_token_mint_environment(
            app_env="test",
            database_url_direct="postgresql://db-user@PROD-DB.example.test:5432/suresight",
            production_database_host="prod-db.example.test",
        )


@pytest.mark.parametrize(
    ("database_url_direct", "production_database_host", "error"),
    [
        ("", "prod-db.example.test", "DATABASE_URL_DIRECT is required"),
        (
            "postgresql://test-db:5432/suresight",
            "",
            "SURESIGHT_PRODUCTION_DATABASE_HOST is required",
        ),
        ("https://test-db/suresight", "prod-db.example.test", "must be a PostgreSQL URL"),
        ("postgresql:///suresight", "prod-db.example.test", "must include a hostname"),
    ],
)
def test_token_mint_requires_complete_database_safety_inputs(
    database_url_direct: str, production_database_host: str, error: str
) -> None:
    """Requirement: Non-production guard fails closed if it cannot compare DB hosts."""
    with pytest.raises(ValueError, match=error):
        validate_token_mint_environment(
            app_env="test",
            database_url_direct=database_url_direct,
            production_database_host=production_database_host,
        )
