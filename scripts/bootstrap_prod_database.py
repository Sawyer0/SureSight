#!/usr/bin/env python3
"""Bootstrap Neon schemas and default privileges using their owning roles."""

from __future__ import annotations

import os
import sys

from psycopg import connect

APP_STATEMENTS = (
    "CREATE SCHEMA IF NOT EXISTS app",
    "GRANT USAGE ON SCHEMA app TO suresight_rw, suresight_ro, suresight_account_purge",
    "ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app "
    "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO suresight_rw",
    "ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app "
    "GRANT USAGE, SELECT ON SEQUENCES TO suresight_rw",
    "ALTER DEFAULT PRIVILEGES FOR ROLE suresight_migrator IN SCHEMA app "
    "GRANT SELECT ON TABLES TO suresight_ro",
    "ALTER ROLE suresight_migrator SET search_path = app, pg_catalog",
)

LANGGRAPH_STATEMENTS = (
    "CREATE SCHEMA IF NOT EXISTS langgraph",
    "GRANT USAGE ON SCHEMA langgraph TO langgraph_ro",
    "ALTER DEFAULT PRIVILEGES FOR ROLE langgraph_rw IN SCHEMA langgraph "
    "GRANT SELECT ON TABLES TO langgraph_ro",
    "ALTER ROLE langgraph_rw SET search_path = langgraph, pg_catalog",
)


def _run_as_role(variable: str, expected_role: str, statements: tuple[str, ...]) -> None:
    dsn = os.environ.get(variable)
    if not dsn:
        raise ValueError(f"{variable} must be configured")

    with connect(dsn, autocommit=True) as connection:
        actual_role = connection.execute("SELECT current_user").fetchone()[0]
        if actual_role != expected_role:
            raise ValueError(
                f"{variable} connected as {actual_role!r}; expected {expected_role!r}"
            )
        for statement in statements:
            connection.execute(statement)
            if statement.startswith("CREATE SCHEMA IF NOT EXISTS "):
                schema_name = statement.rsplit(" ", maxsplit=1)[-1]
                owner = connection.execute(
                    "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = %s",
                    (schema_name,),
                ).fetchone()[0]
                if owner != expected_role:
                    raise ValueError(
                        f"Schema {schema_name!r} is owned by {owner!r}; "
                        f"expected {expected_role!r}"
                    )


def main() -> int:
    try:
        _run_as_role("DATABASE_URL_DIRECT", "suresight_migrator", APP_STATEMENTS)
        _run_as_role(
            "SURESIGHT_AGENT_DATABASE_URL_DIRECT", "langgraph_rw", LANGGRAPH_STATEMENTS
        )
    except Exception as error:
        print(f"Production database bootstrap failed: {error}", file=sys.stderr)
        return 1

    print("Production database schemas and default privileges are ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
