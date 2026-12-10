"""Deterministic daylight-saving schedule resolution tests."""

from datetime import UTC, date, datetime, time

import pytest
from services.worker.schedule_time import scheduled_instant


@pytest.mark.parametrize(
    ("day", "local_time", "expected"),
    (
        (date(2027, 3, 14), time(2, 30), datetime(2027, 3, 14, 7, 0, tzinfo=UTC)),
        (date(2027, 3, 14), time(2, 30, 30), datetime(2027, 3, 14, 7, 0, tzinfo=UTC)),
        (date(2027, 11, 7), time(1, 30), datetime(2027, 11, 7, 5, 30, tzinfo=UTC)),
    ),
)
def test_dst_schedule_resolution(day: date, local_time: time, expected: datetime) -> None:
    """Spring gaps move to the first valid instant; fall folds choose occurrence one."""
    assert scheduled_instant(day, local_time, "America/New_York") == expected


def test_schedule_rejects_timezone_aware_local_time() -> None:
    """A wall-clock time must not encode a second timezone interpretation."""
    with pytest.raises(ValueError, match="must not include timezone"):
        scheduled_instant(date(2027, 3, 14), time(9, 0, tzinfo=UTC), "America/New_York")
