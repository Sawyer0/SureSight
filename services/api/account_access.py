"""Verified account-holder access for home-scoped V1 settings."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException
from psycopg import Connection


def account_holder_member_id(
    connection: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> UUID:
    """Resolve the caller's accepted account-holder membership for this home."""
    row = connection.execute(
        """SELECT member.id FROM app.homes AS home
           JOIN app.members AS member ON member.home_id = home.id
           WHERE home.id = %s AND home.holder_user_id = %s
             AND member.user_id = %s AND member.role = 'holder'
             AND member.invite_status = 'accepted'
           FOR SHARE OF home, member""",
        (home_id, user_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="Active account-holder access is required")
    if not isinstance(row[0], UUID):
        raise RuntimeError("Postgres returned an invalid account-holder membership")
    return row[0]
