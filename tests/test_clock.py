"""Tests for the explicit SQL clock binding OpenSpec requirement."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from tests.clock import Clock, JumpableClock


def test_clock_reads_timezone_aware_utc_time() -> None:
    current_time = Clock().now()

    assert current_time.tzinfo is UTC


def test_jumpable_clock_advances_and_normalizes_to_utc() -> None:
    initial_time = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-5)))
    clock = JumpableClock(initial_time)

    assert clock.now() == datetime(2026, 1, 1, 17, tzinfo=UTC)
    assert clock.advance(timedelta(minutes=5)) == datetime(2026, 1, 1, 17, 5, tzinfo=UTC)


def test_jumpable_clock_rejects_naive_values() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        JumpableClock(datetime(2026, 1, 1))
