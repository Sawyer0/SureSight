"""Daily check-in schedule materialization."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg import Connection
from services.worker.schedule_time import scheduled_instant
from services.worker.worker_time import require_utc

from suresight_core.checkins.consent import check_in_consent_active
from suresight_core.db.refs import allocate_short_ref
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def reconcile_daily_check_ins(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Materialize due and next-day rows for consented, opted-in homes."""
    require_utc(now)
    homes = connection.execute(
        """SELECT home.id, home.timezone, home.checkin_days, home.checkin_time_local
           FROM app.homes AS home
           WHERE home.checkins_enabled IS TRUE
             AND EXISTS (
                 SELECT 1 FROM app.home_consents consent
                 JOIN app.members resident ON resident.id = consent.member_id
                 WHERE consent.home_id = home.id AND consent.purpose = 'check_ins'
                   AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
                   AND resident.invite_status = 'accepted'
             )
             AND NOT EXISTS (
                 SELECT 1 FROM app.members owner
                 WHERE owner.home_id = home.id AND owner.is_person_at_home IS TRUE
                   AND owner.invite_status = 'accepted' AND owner.user_id IS NULL
             )"""
    ).fetchall()
    inserted = 0
    for raw_home_id, raw_timezone, raw_days, raw_time in homes:
        if not isinstance(raw_home_id, UUID) or not isinstance(raw_timezone, str):
            raise RuntimeError("Postgres returned an invalid daily check-in home")
        if not isinstance(raw_days, list) or not isinstance(raw_time, time):
            raise RuntimeError("Home check-in schedule is incomplete")
        raw_day_values = cast(list[object], raw_days)
        if not raw_day_values or any(
            not isinstance(day_of_week, int) for day_of_week in raw_day_values
        ):
            raise RuntimeError("Home check-in schedule is incomplete")
        zone = ZoneInfo(raw_timezone)
        local_today = now.astimezone(zone).date()
        scheduled_days = cast(list[int], raw_day_values)
        for offset in (0, 1):
            day = local_today + timedelta(days=offset)
            if day.isoweekday() not in scheduled_days:
                continue
            due_at = scheduled_instant(day, raw_time, raw_timezone)
            with connection.transaction():
                connection.execute(
                    "SELECT id FROM app.homes WHERE id = %s FOR SHARE", (raw_home_id,)
                )
                if not check_in_consent_active(connection, raw_home_id):
                    continue
                check_in_id = uuid4()
                short_ref = allocate_short_ref(connection, raw_home_id, "check_in")
                row = connection.execute(
                    """INSERT INTO app.check_ins
                       (id, home_id, short_ref, kind, scheduled_for, status)
                       VALUES (%s, %s, %s, 'daily', %s, 'scheduled')
                       ON CONFLICT (home_id, kind, scheduled_for) DO NOTHING
                       RETURNING id""",
                    (check_in_id, raw_home_id, short_ref, due_at),
                ).fetchone()
                if row is None:
                    continue
                enqueue_worker_job(
                    connection,
                    kind="check_in_due",
                    home_id=raw_home_id,
                    payload={"check_in_id": str(check_in_id)},
                    run_at=due_at,
                    idempotency_key=f"check-in-prompted:{check_in_id}",
                )
                inserted += 1
    return inserted
