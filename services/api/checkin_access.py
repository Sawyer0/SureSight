"""Database membership checks shared by the API check-in endpoints."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from psycopg import Connection


def active_member(
    conn: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> tuple[UUID, str]:
    """Return the caller's accepted membership in a home."""
    row = conn.execute(
        """SELECT id, role FROM app.members
           WHERE home_id = %s AND user_id = %s AND invite_status = 'accepted'
           ORDER BY CASE role WHEN 'person_at_home' THEN 0 WHEN 'holder' THEN 1 ELSE 2 END
           LIMIT 1""",
        (home_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="Active home membership is required")
    if not isinstance(row[0], UUID) or not isinstance(row[1], str):
        raise RuntimeError("Postgres returned an invalid membership")
    return row[0], row[1]
