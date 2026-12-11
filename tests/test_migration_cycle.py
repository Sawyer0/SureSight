"""OpenSpec: Five-step direct-URL template cloning keeps migration URLs isolated."""

from scripts.run_migration_cycle import database_url_for


def test_migration_cycle_url_targets_only_the_dedicated_database() -> None:
    actual = database_url_for(
        "postgresql://migrator:placeholder@localhost/maintenance?sslmode=disable"
    )

    assert actual == ("postgresql://migrator:placeholder@localhost/test_migrations?sslmode=disable")
