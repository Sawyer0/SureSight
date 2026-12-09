"""Resolve local check-in schedules to deterministic UTC instants."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def scheduled_instant(day: date, local_time: time, timezone: str) -> datetime:
    """Resolve a wall-clock schedule using the first fold or first valid DST minute."""
    if local_time.tzinfo is not None:
        raise ValueError("local_time must not include timezone information")
    zone = ZoneInfo(timezone)
    naive = datetime.combine(day, local_time)
    first_fold = naive.replace(tzinfo=zone, fold=0)
    round_trip = first_fold.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
    if round_trip == naive:
        return first_fold.astimezone(UTC)

    candidate = naive.replace(second=0, microsecond=0)
    for _ in range(24 * 60 + 1):
        aware = candidate.replace(tzinfo=zone, fold=0)
        if aware.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == candidate:
            return aware.astimezone(UTC)
        candidate += timedelta(minutes=1)
    raise ValueError(f"No valid local instant found for {naive.isoformat()} in {timezone}")
