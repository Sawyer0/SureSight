"""Atomic per-home usage-counter increments."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from psycopg import Connection

UsageKind = Literal["extra_check_in", "invite_link", "camera_check", "battery_watch"]


def increment_usage_counter(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    kind: UsageKind,
    window_start: datetime,
) -> int:
    """Atomically increment and return the counter for a UTC usage window."""
    if window_start.tzinfo is None or window_start.utcoffset() != timedelta(0):
        raise ValueError("window_start must be a timezone-aware UTC timestamp")

    row = connection.execute(
        """
        INSERT INTO app.usage_counters (home_id, member_id, kind, window_start, count)
        VALUES (%s, %s, %s, %s, 1)
        ON CONFLICT (home_id, member_id, kind, window_start)
        DO UPDATE SET count = app.usage_counters.count + 1
        RETURNING count
        """,
        (home_id, member_id, kind, window_start),
    ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the incremented usage count")
    count = row[0]
    if not isinstance(count, int):
        raise RuntimeError("Postgres returned a non-integer usage count")
    return count
