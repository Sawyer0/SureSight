"""UTC time validation used by durable worker operations."""

from __future__ import annotations

from datetime import datetime, timedelta


def require_utc(value: datetime) -> None:
    """Reject naive or non-UTC timestamps at worker persistence boundaries."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC timestamp")
