"""Ranked emergency escalation dispatch and exhaustion sweeps."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection
from services.worker.checkin_jobs import job_home_id, text_delivery_enabled
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_records import mark_circle_unreached
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import Channel, Notification, NotificationProvider
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def dispatch_emergency_wave(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    emergency_id: UUID,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    home_id = job_home_id(job)
    emergency = connection.execute(
        """SELECT home_id, status, current_wave FROM app.emergencies
           WHERE id = %s""",
        (emergency_id,),
    ).fetchone()
    if emergency is None or emergency[0] != home_id:
        raise ValueError("Emergency does not exist in the job home")
    if not isinstance(emergency[2], int):
        raise RuntimeError("Postgres returned an invalid emergency wave index")
    if emergency[1] != "open":
        return {"status": str(emergency[1])}
    selected_rank = _rank_at_wave(connection, home_id, emergency[2])
    if selected_rank is None:
        outcome = mark_circle_unreached(connection, emergency_id, now)
        return {"status": outcome}
    cursor = connection.execute(
        """UPDATE app.emergencies SET current_wave = current_wave + 1, updated_at = %s
           WHERE id = %s AND status = 'open' AND current_wave = %s""",
        (now, emergency_id, emergency[2]),
    )
    if cursor.rowcount != 1:
        return {"status": "wave_already_claimed"}
    _send_emergency_rank(
        connection, job, emergency_id, selected_rank, now, settings, providers, metrics
    )
    next_rank_row = connection.execute(
        """SELECT min(escalation_rank) FROM app.members
           WHERE home_id = %s AND invite_status = 'accepted' AND escalation_rank > %s
             AND gets @> ARRAY['emergencies']::text[]""",
        (home_id, selected_rank),
    ).fetchone()
    if next_rank_row is not None and next_rank_row[0] is not None:
        response_window = connection.execute(
            "SELECT checkin_wait_minutes FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone()
        if response_window is None or not isinstance(response_window[0], int):
            raise RuntimeError("Home escalation response window is invalid")
        enqueue_worker_job(
            connection,
            kind="emergency_wave",
            home_id=home_id,
            payload={"emergency_id": str(emergency_id)},
            run_at=now + timedelta(minutes=response_window[0]),
            idempotency_key=f"emergency-wave:{emergency_id}:{emergency[2] + 1}",
        )
    return {"status": "wave_sent", "rank": selected_rank}


def _rank_at_wave(
    connection: Connection[tuple[object, ...]], home_id: UUID, wave_index: int
) -> int | None:
    row = connection.execute(
        """SELECT escalation_rank FROM (
               SELECT DISTINCT escalation_rank FROM app.members
               WHERE home_id = %s AND invite_status = 'accepted'
                 AND escalation_rank IS NOT NULL AND gets @> ARRAY['emergencies']::text[]
               ORDER BY escalation_rank OFFSET %s LIMIT 1
           ) ranked""",
        (home_id, wave_index - 1),
    ).fetchone()
    if row is None:
        return None
    if not isinstance(row[0], int):
        raise RuntimeError("Postgres returned an invalid escalation rank")
    return row[0]


def _send_emergency_rank(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    emergency_id: UUID,
    rank: int,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> None:
    home_id = job_home_id(job)
    recipients = connection.execute(
        """SELECT id FROM app.members
           WHERE home_id = %s AND invite_status = 'accepted' AND escalation_rank = %s
             AND gets @> ARRAY['emergencies']::text[] ORDER BY id""",
        (home_id, rank),
    ).fetchall()
    for (member_id,) in recipients:
        if not isinstance(member_id, UUID):
            raise RuntimeError("Postgres returned an invalid escalation recipient")
        deliver_notification(
            connection,
            Notification(
                home_id=home_id,
                member_id=member_id,
                kind="emergency",
                request_id=job.request_id,
                body="A person in your circle needs attention.",
                emergency_id=emergency_id,
            ),
            providers,
            metrics.delivery,
            now,
            text_enabled=text_delivery_enabled(settings),
            app_env=settings.app_env,
            staging_override=settings.billing_staging_override,
        )


def sweep_exhausted_emergencies(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Close open emergencies after every ranked wave has had its delivery window."""
    rows = connection.execute(
        """SELECT emergency.id FROM app.emergencies AS emergency
           JOIN app.homes AS home ON home.id = emergency.home_id
           WHERE emergency.status = 'open'
             AND emergency.current_wave > (
                 SELECT count(DISTINCT member.escalation_rank)
                 FROM app.members AS member
                 WHERE member.home_id = emergency.home_id
                   AND member.invite_status = 'accepted'
                   AND member.escalation_rank IS NOT NULL
                   AND member.gets @> ARRAY['emergencies']::text[]
             )
             AND emergency.updated_at <= %s - home.checkin_wait_minutes * interval '1 minute'
           ORDER BY emergency.created_at""",
        (now,),
    ).fetchall()
    closed = 0
    for (raw_emergency_id,) in rows:
        if not isinstance(raw_emergency_id, UUID):
            raise RuntimeError("Postgres returned an invalid emergency ID")
        if mark_circle_unreached(connection, raw_emergency_id, now) != "pending":
            closed += 1
    return closed
