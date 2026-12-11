"""System and controllable UTC clocks for deterministic tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class Clock:
    """Read current UTC time from the operating system."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class JumpableClock(Clock):
    """A UTC clock that tests can advance without sleeping."""

    def __init__(self, initial_time: datetime) -> None:
        self._current_time = _as_utc(initial_time)

    def now(self) -> datetime:
        return self._current_time

    def advance(self, amount: timedelta) -> datetime:
        self._current_time += amount
        return self._current_time

    def set(self, value: datetime) -> datetime:
        self._current_time = _as_utc(value)
        return self._current_time


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Clock values must be timezone-aware")
    return value.astimezone(UTC)
