"""Bind Web Push subscriptions to members derived from verified user identity."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.domain.errors import SureSightError


def create_push_subscription(
    connection: Connection[tuple[object, ...]],
    *,
    user_id: UUID,
    home_id: UUID,
    endpoint: str,
    p256dh_key: str,
    auth_secret: str,
    now: datetime,
) -> UUID:
    """Persist one subscription for the unique active member in the selected home."""
    member_id = _member_id(connection, user_id, home_id)
    row = connection.execute(
        """INSERT INTO app.push_subscriptions
           (id, member_id, endpoint, p256dh_key, auth_secret, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (endpoint) DO UPDATE SET member_id = EXCLUDED.member_id,
               p256dh_key = EXCLUDED.p256dh_key, auth_secret = EXCLUDED.auth_secret,
               updated_at = EXCLUDED.updated_at
           WHERE app.push_subscriptions.member_id = EXCLUDED.member_id
           RETURNING id""",
        (uuid4(), member_id, endpoint, p256dh_key, auth_secret, now, now),
    ).fetchone()
    if row is None:
        raise SureSightError("CONFLICT", "Push endpoint is already bound to another member")
    if not isinstance(row[0], UUID):
        raise RuntimeError("Postgres returned an invalid push subscription ID")
    return row[0]


def remove_push_subscription(
    connection: Connection[tuple[object, ...]],
    *,
    user_id: UUID,
    home_id: UUID,
    endpoint: str,
) -> bool:
    """Remove only an endpoint owned by the verified member in the selected home."""
    member_id = _member_id(connection, user_id, home_id)
    cursor = connection.execute(
        "DELETE FROM app.push_subscriptions WHERE member_id = %s AND endpoint = %s",
        (member_id, endpoint),
    )
    return cursor.rowcount == 1


def _member_id(connection: Connection[tuple[object, ...]], user_id: UUID, home_id: UUID) -> UUID:
    rows = connection.execute(
        """SELECT id FROM app.members
           WHERE user_id = %s AND home_id = %s AND invite_status = 'accepted'
           ORDER BY id FOR SHARE""",
        (user_id, home_id),
    ).fetchall()
    if not rows:
        raise SureSightError("FORBIDDEN_ROLE", "No active member exists for this user and home")
    if len(rows) != 1:
        raise SureSightError("CONFLICT", "User has multiple active member records in this home")
    member_id = rows[0][0]
    if not isinstance(member_id, UUID):
        raise RuntimeError("Postgres returned an invalid member ID")
    return member_id
