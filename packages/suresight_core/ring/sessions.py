"""Durable lifecycle operations for Ring-backed media sessions."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection


def register_ring_media_session(
    connection: Connection[tuple[object, ...]],
    session_id: UUID,
    ring_link_id: UUID,
    device_id: UUID,
    expires_at: datetime,
    now: datetime,
) -> UUID:
    """Persist an active session only while its link and camera belong together."""
    _require_utc(expires_at, "expires_at")
    _require_utc(now, "now")
    if expires_at <= now:
        raise ValueError("expires_at must be later than now")
    row = connection.execute(
        """
        INSERT INTO app.ring_media_sessions (
            id, home_id, ring_link_id, device_id, status, expires_at, created_at
        )
        SELECT %s, link.home_id, link.id, device.id, 'active', %s, %s
        FROM app.ring_links AS link
        JOIN app.devices AS device ON device.home_id = link.home_id
        WHERE link.id = %s AND device.id = %s AND device.is_camera IS TRUE
          AND link.status = 'active'
        ON CONFLICT (id) DO UPDATE
        SET expires_at = EXCLUDED.expires_at
        WHERE app.ring_media_sessions.ring_link_id = EXCLUDED.ring_link_id
          AND app.ring_media_sessions.device_id = EXCLUDED.device_id
          AND app.ring_media_sessions.status = 'active'
        RETURNING id
        """,
        (session_id, expires_at, now, ring_link_id, device_id),
    ).fetchone()
    if row is None:
        raise ValueError("The Ring link or device is unavailable for media work")
    if row[0] != session_id:
        raise RuntimeError("Postgres returned an invalid Ring media session ID")
    return session_id


def terminate_ring_media_sessions(
    connection: Connection[tuple[object, ...]],
    ring_link_id: UUID,
    now: datetime,
) -> int:
    """Mark every active session for one unlinked Ring account as terminated."""
    _require_utc(now, "now")
    result = connection.execute(
        """
        UPDATE app.ring_media_sessions
        SET status = 'terminated', ended_at = %s
        WHERE ring_link_id = %s AND status = 'active'
        """,
        (now, ring_link_id),
    )
    return result.rowcount


def ring_media_session_is_active(
    connection: Connection[tuple[object, ...]],
    session_id: UUID,
    now: datetime,
) -> bool:
    """Check persisted session and Ring-link state before each media request."""
    _require_utc(now, "now")
    row = connection.execute(
        """
        SELECT 1
        FROM app.ring_media_sessions AS session
        JOIN app.ring_links AS link ON link.id = session.ring_link_id
        WHERE session.id = %s AND session.status = 'active'
          AND session.expires_at > %s AND link.status = 'active'
        """,
        (session_id, now),
    ).fetchone()
    return row is not None


def _require_utc(value: datetime, name: str) -> None:
    """Reject naive and non-UTC timestamps used by durable session lifecycle rules."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be a timezone-aware UTC timestamp")
