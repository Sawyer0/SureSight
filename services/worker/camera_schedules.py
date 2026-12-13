"""Durable worker camera domain behavior."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from services.worker.battery_solar_jobs import reconcile_battery_solar_jobs
from services.worker.camera_job_queue import enqueue_once, require_utc

WATCH_MAX_AGE = timedelta(days=7)

STORM_COOLDOWN = timedelta(hours=6)


def reconcile_camera_schedules(
    connection: Connection[tuple[object, ...]],
    now: datetime,
    *,
    battery_health_sampling_enabled: bool = False,
) -> int:
    """Materialize due nightly sweeps and watch jobs once using durable keys."""
    require_utc(now)
    with connection.transaction():
        return (
            _reconcile_nightly_sweeps(connection, now)
            + _reconcile_storm_checks(connection, now)
            + _reconcile_watches(connection, now)
            + reconcile_battery_solar_jobs(
                connection, now, enabled=battery_health_sampling_enabled
            )
        )


def _reconcile_nightly_sweeps(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    homes = connection.execute(
        """SELECT id, timezone, nightly_sweep_time_local
           FROM app.homes WHERE nightly_sweep_enabled IS TRUE"""
    ).fetchall()
    inserted = 0
    for home_id, timezone_name, local_time in homes:
        if not isinstance(home_id, UUID) or not isinstance(timezone_name, str):
            raise RuntimeError("Postgres returned an invalid nightly-sweep home")
        if not isinstance(local_time, time):
            raise RuntimeError("Postgres returned an invalid nightly-sweep time")
        home_day = now.astimezone(ZoneInfo(timezone_name)).date()
        if scheduled_instant(home_day, local_time, timezone_name) > now:
            continue
        sweep_date = home_day.isoformat()
        inserted += enqueue_once(
            connection,
            kind="nightly_sweep",
            home_id=home_id,
            payload={
                "sweep_date": sweep_date,
                "deadline": (now + timedelta(minutes=20)).isoformat(),
            },
            run_at=now,
            idempotency_key=f"sweep:{home_id}:{sweep_date}",
        )
    return inserted


def _reconcile_storm_checks(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    homes = connection.execute(
        """SELECT id, last_storm_check_at FROM app.homes
           WHERE storm_check_enabled IS TRUE"""
    ).fetchall()
    bucket = int(now.timestamp()) // int(STORM_COOLDOWN.total_seconds())
    inserted = 0
    for home_id, last_checked in homes:
        if not isinstance(home_id, UUID):
            raise RuntimeError("Postgres returned an invalid storm-check home")
        if isinstance(last_checked, datetime) and last_checked > now - STORM_COOLDOWN:
            continue
        inserted += enqueue_once(
            connection,
            kind="storm_check",
            home_id=home_id,
            payload={"cooldown_bucket": bucket},
            run_at=now,
            idempotency_key=f"storm:{home_id}:{bucket}",
        )
    return inserted


def _reconcile_watches(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    rows = connection.execute(
        """SELECT watch.id, watch.home_id, watch.at_times, watch.every_minutes,
                  watch.created_at, watch.expires_at, watch.last_checked_at,
                  watch.status, home.timezone
           FROM app.watches AS watch JOIN app.homes AS home ON home.id = watch.home_id
           WHERE watch.status IN ('active', 'paused')"""
    ).fetchall()
    inserted = 0
    for row in rows:
        watch = _watch_schedule(row)
        effective_expiry = min(watch.expires_at, watch.created_at + WATCH_MAX_AGE)
        if watch.expires_at > effective_expiry:
            connection.execute(
                """UPDATE app.watches SET expires_at = %s, updated_at = %s
                   WHERE id = %s AND status IN ('active', 'paused')""",
                (effective_expiry, now, watch.id),
            )
        if effective_expiry <= now:
            connection.execute(
                """UPDATE app.watches SET status = 'expired', updated_at = %s
                   WHERE id = %s AND status IN ('active', 'paused')""",
                (now, watch.id),
            )
            continue
        if watch.status != "active":
            continue
        due = watch_due_time(
            watch.at_times,
            watch.every_minutes,
            watch.created_at,
            watch.last_checked_at,
            now,
            watch.timezone,
        )
        if due is None:
            continue
        inserted += enqueue_once(
            connection,
            kind="watch",
            home_id=watch.home_id,
            payload={"watch_id": str(watch.id), "scheduled_for": due.isoformat()},
            run_at=due,
            idempotency_key=f"watch:{watch.id}:{due.isoformat()}",
        )
    return inserted


@dataclass(frozen=True, slots=True)
class WatchSchedule:
    """Validated persisted fields needed to materialize one watch job."""

    id: UUID
    home_id: UUID
    at_times: object
    every_minutes: object
    created_at: datetime
    expires_at: datetime
    last_checked_at: object
    status: str
    timezone: str


def _watch_schedule(row: tuple[object, ...]) -> WatchSchedule:
    (
        watch_id,
        home_id,
        at_times,
        every_minutes,
        created,
        expires,
        last_checked,
        status,
        timezone_name,
    ) = row
    if not isinstance(watch_id, UUID) or not isinstance(home_id, UUID):
        raise RuntimeError("Postgres returned an invalid watch identity")
    if not isinstance(created, datetime) or not isinstance(expires, datetime):
        raise RuntimeError("Postgres returned an invalid watch schedule")
    if not isinstance(status, str) or not isinstance(timezone_name, str):
        raise RuntimeError("Postgres returned an invalid watch state or timezone")
    return WatchSchedule(
        watch_id,
        home_id,
        at_times,
        every_minutes,
        created,
        expires,
        last_checked,
        status,
        timezone_name,
    )


def watch_due_time(
    raw_times: object,
    every_minutes: object,
    created_at: datetime,
    last_checked: object,
    now: datetime,
    timezone_name: str,
) -> datetime | None:
    if not isinstance(last_checked, datetime) and last_checked is not None:
        raise RuntimeError("Postgres returned an invalid watch last_checked_at")
    if isinstance(every_minutes, int):
        cadence = timedelta(minutes=every_minutes)
        elapsed = max(timedelta(0), now - created_at)
        steps = elapsed // cadence
        due = created_at + steps * cadence
        if isinstance(last_checked, datetime) and due <= last_checked:
            missed_steps = (last_checked - due) // cadence + 1
            due += missed_steps * cadence
        return due if due <= now else None
    if isinstance(raw_times, list):
        times = cast(list[object], raw_times)
        if not all(isinstance(item, time) for item in times):
            raise RuntimeError("Postgres returned an invalid watch at_times schedule")
        zone = ZoneInfo(timezone_name)
        local_now = now.astimezone(zone)
        candidates = [
            datetime.combine(local_now.date(), item, tzinfo=zone).astimezone(UTC)
            for item in cast(list[time], times)
        ]
        due_times = [
            candidate
            for candidate in candidates
            if candidate <= now and (last_checked is None or candidate > last_checked)
        ]
        return max(due_times) if due_times else None
    return None


def scheduled_instant(day: date, local_time: time, timezone_name: str) -> datetime:
    if local_time.tzinfo is not None:
        raise ValueError("Home schedule time must not include a timezone")
    local = datetime.combine(day, local_time).replace(tzinfo=ZoneInfo(timezone_name))
    return local.astimezone(UTC)
