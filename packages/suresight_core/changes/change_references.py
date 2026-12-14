"""Change references for atomic confirmed change application."""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection

from suresight_core.changes.application_errors import ChangeApplicationError


def resolve_change_ref(
    connection: Connection[tuple[object, ...]], home_id: UUID, change_ref: str
) -> UUID:
    """Resolve one caller-visible ``ch-*`` reference inside its home."""
    row = connection.execute(
        "SELECT id FROM app.change_log WHERE home_id = %s AND short_ref = %s",
        (home_id, change_ref),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise ChangeApplicationError("NOT_FOUND", "The change reference is not in this home")
    return row[0]
