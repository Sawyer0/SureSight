"""Atomic per-home usage-counter increments."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg import Connection

from suresight_core.db.rate_limit_metrics import record_postgres_rate_limit_decision
from suresight_core.domain.errors import SureSightError

UsageKind = Literal["extra_check_in", "invite_link", "camera_check", "battery_watch"]
_USAGE_LIMITS: dict[str, int] = {"extra_check_in": 3, "invite_link": 2}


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


def consume_daily_usage(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    kind: Literal["extra_check_in", "invite_link"],
    now: datetime,
    timezone_name: str,
) -> int:
    """Atomically consume a capped home-local daily allowance."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    try:
        home_zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"Invalid home timezone: {timezone_name}") from error
    local_now = now.astimezone(home_zone)
    window_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0, fold=0).astimezone(
        UTC
    )
    limit = _USAGE_LIMITS[kind]
    row = connection.execute(
        """
        INSERT INTO app.usage_counters (home_id, member_id, kind, window_start, count)
        VALUES (%s, %s, %s, %s, 1)
        ON CONFLICT (home_id, member_id, kind, window_start)
        DO UPDATE SET count = app.usage_counters.count + 1
        WHERE app.usage_counters.count < %s
        RETURNING count
        """,
        (home_id, member_id, kind, window_start, limit),
    ).fetchone()
    if row is None:
        record_postgres_rate_limit_decision(kind, "rejected")
        raise UsageLimitError(kind, limit)
    count = row[0]
    if not isinstance(count, int):
        raise RuntimeError("Postgres returned a non-integer daily usage count")
    record_postgres_rate_limit_decision(kind, "allowed")
    return count


class UsageLimitError(SureSightError):
    """A deterministic daily allowance has been consumed."""

    def __init__(self, kind: str, limit: int) -> None:
        super().__init__("RATE_LIMITED", f"{kind} daily limit is {limit}")
