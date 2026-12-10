"""Pure scheduling checks for home-local recurring camera jobs."""

from datetime import UTC, datetime, time, timedelta

from services.worker.camera_schedules import scheduled_instant, watch_due_time


def test_watch_interval_uses_creation_time_and_skips_missed_slots() -> None:
    created = datetime(2026, 12, 9, 12, tzinfo=UTC)
    now = created + timedelta(minutes=92)

    due = watch_due_time(None, 30, created, None, now, "UTC")
    next_due = watch_due_time(None, 30, created, due, now, "UTC")

    assert due == created + timedelta(minutes=90)
    assert next_due is None


def test_watch_local_time_uses_home_timezone() -> None:
    created = datetime(2026, 12, 9, 12, tzinfo=UTC)
    now = datetime(2026, 12, 9, 18, tzinfo=UTC)

    due = watch_due_time(
        [time(9, 0), time(12, 0)],
        None,
        created,
        None,
        now,
        "America/New_York",
    )

    assert due == datetime(2026, 12, 9, 17, tzinfo=UTC)


def test_nightly_schedule_resolves_local_time_to_utc() -> None:
    assert scheduled_instant(
        datetime(2026, 12, 9).date(), time(22, 0), "America/New_York"
    ) == datetime(2026, 12, 10, 3, tzinfo=UTC)
