"""Durable schedule reconciliation and check-in/emergency job execution."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Protocol, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg import Connection, connect
from services.worker.schedule_time import scheduled_instant
from services.worker.settings import Settings

from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.delivery_records import (
    mark_circle_unreached,
    recover_stuck_deliveries,
)
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import (
    Channel,
    Notification,
    NotificationProvider,
)
from suresight_core.channels.provider_factory import configured_providers
from suresight_core.channels.provider_settings import DeliveryProviderSettings
from suresight_core.checkins.actions import check_in_consent_active
from suresight_core.db.refs import allocate_short_ref
from suresight_core.emergencies.actions import escalate_missed_check_in
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    enqueue_worker_job,
    fail_worker_job,
    prune_worker_jobs,
)

logger = logging.getLogger(__name__)
_JOB_KINDS = ("check_in_due", "check_in_missed", "emergency_wave", "ring_link_lapsed")


class Clock(Protocol):
    """Provide a testable UTC clock."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        ...


class SystemClock:
    """Read the operating-system UTC clock."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        return datetime.now(UTC)


class WorkerMetrics:
    """Keep bounded worker observations without home or member labels."""

    def __init__(self) -> None:
        self.delivery = DeliveryMetrics()
        self.oldest_queued: dict[str, float] = {}
        self.prompt_latencies: list[float] = []

    def observe_prompt(self, latency_seconds: float) -> None:
        if latency_seconds < 0:
            raise ValueError("Prompt latency cannot be negative")
        self.prompt_latencies.append(latency_seconds)

    def snapshot(self) -> dict[str, object]:
        return {
            "worker_jobs_oldest_queued_seconds": dict(self.oldest_queued),
            "check_in_prompt_latency_seconds": tuple(self.prompt_latencies[-1000:]),
            **self.delivery.snapshot(),
        }


def reconcile_daily_check_ins(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Materialize due and next-day rows for consented, opted-in homes."""
    _require_utc(now)
    homes = connection.execute(
        """SELECT home.id, home.timezone, home.checkin_days, home.checkin_time_local
           FROM app.homes AS home
           WHERE home.checkins_enabled IS TRUE
             AND EXISTS (
                 SELECT 1 FROM app.home_consents consent
                 JOIN app.members resident ON resident.id = consent.member_id
                 WHERE consent.home_id = home.id AND consent.purpose = 'check_ins'
                   AND consent.revoked_at IS NULL AND resident.role = 'person_at_home'
                   AND resident.invite_status = 'accepted'
             )
             AND NOT EXISTS (
                 SELECT 1 FROM app.members owner
                 WHERE owner.home_id = home.id AND owner.role = 'person_at_home'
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


def process_one_job(
    settings: Settings,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> bool:
    """Claim and process at most one supported job with lease fencing."""
    _require_utc(now)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        for kind in _JOB_KINDS:
            job = claim_worker_job(connection, settings.worker_id, now, kind=kind)
            if job is None:
                continue
            try:
                result = _process_job(connection, job, now, settings, providers, metrics)
            except Exception as error:
                status = fail_worker_job(
                    connection, job.id, settings.worker_id, type(error).__name__, now
                )
                if status == "dead" and _critical_job(kind):
                    logger.error(
                        "worker_critical_job_dead",
                        extra={"event": "worker_critical_job_dead", "kind": kind},
                    )
                return True
            if not complete_worker_job(connection, job.id, settings.worker_id, result, now):
                logger.warning(
                    "worker_job_lease_lost",
                    extra={"event": "worker_job_lease_lost", "kind": kind},
                )
            return True
    return False


def _process_job(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
    if job.kind == "check_in_due":
        return _dispatch_check_in_due(connection, job, now, settings, providers, metrics)
    if job.kind == "check_in_missed":
        check_in_id = UUID(str(job.payload["check_in_id"]))
        with connection.transaction():
            emergency_id = escalate_missed_check_in(
                connection,
                home_id=job.home_id,
                check_in_id=check_in_id,
                actor_role="system_agent",
                now=now,
            )
        return {"emergency_id": str(emergency_id)}
    if job.kind == "emergency_wave":
        emergency_id = UUID(str(job.payload["emergency_id"]))
        return _dispatch_emergency_wave(
            connection, job, emergency_id, now, settings, providers, metrics
        )
    if job.kind == "ring_link_lapsed":
        return _dispatch_ring_link_lapsed(connection, job, now, settings, providers, metrics)
    raise ValueError(f"Unsupported worker job kind: {job.kind}")


def _dispatch_check_in_due(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    home_id = _job_home_id(job)
    check_in_id = UUID(str(job.payload.get("check_in_id")))
    if not check_in_consent_active(connection, home_id):
        connection.execute(
            """UPDATE app.check_ins SET status = 'canceled', updated_at = %s
               WHERE id = %s AND home_id = %s AND status = 'scheduled'""",
            (now, check_in_id, home_id),
        )
        return {"status": "skipped_consent_revoked"}
    with connection.transaction():
        row = connection.execute(
            """UPDATE app.check_ins SET status = 'prompted', prompted_at = %s, updated_at = %s
               WHERE id = %s AND home_id = %s AND status = 'scheduled'
               RETURNING scheduled_for""",
            (now, now, check_in_id, home_id),
        ).fetchone()
        if row is None:
            return {"status": "skipped"}
        scheduled_for = row[0]
        if not isinstance(scheduled_for, datetime):
            raise RuntimeError("Postgres returned an invalid scheduled check-in time")
        wait = connection.execute(
            "SELECT checkin_wait_minutes FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone()
        if wait is None or not isinstance(wait[0], int):
            raise RuntimeError("Home check-in wait interval is invalid")
        enqueue_worker_job(
            connection,
            kind="check_in_missed",
            home_id=home_id,
            payload={"check_in_id": str(check_in_id)},
            run_at=scheduled_for + timedelta(minutes=wait[0]),
            idempotency_key=f"check-in-missed:{check_in_id}",
        )
    resident = connection.execute(
        """SELECT id FROM app.members WHERE home_id = %s AND role = 'person_at_home'
           AND invite_status = 'accepted' ORDER BY id LIMIT 1""",
        (home_id,),
    ).fetchone()
    if resident is not None:
        if not isinstance(resident[0], UUID):
            raise RuntimeError("Postgres returned an invalid resident membership")
        deliver_notification(
            connection,
            Notification(
                home_id=home_id,
                member_id=resident[0],
                kind="check_in",
                request_id=job.request_id,
                body="A check-in is ready for your response.",
            ),
            providers,
            metrics.delivery,
            now,
            text_enabled=_text_enabled(settings),
        )
    metrics.observe_prompt(max(0.0, (now - scheduled_for).total_seconds()))
    return {"status": "prompted"}


def _dispatch_ring_link_lapsed(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    home_id = _job_home_id(job)
    holder = connection.execute(
        """SELECT member.id FROM app.homes home JOIN app.members member
           ON member.home_id = home.id AND member.user_id = home.holder_user_id
           WHERE home.id = %s AND member.role = 'holder' AND member.invite_status = 'accepted'
           ORDER BY member.id LIMIT 1""",
        (home_id,),
    ).fetchone()
    if holder is None:
        return {"status": "no_holder_member"}
    if not isinstance(holder[0], UUID):
        raise RuntimeError("Postgres returned an invalid holder membership")
    result = deliver_notification(
        connection,
        Notification(
            home_id=home_id,
            member_id=holder[0],
            kind="ring_link_lapsed",
            request_id=job.request_id,
            body="Your Ring link needs attention.",
        ),
        providers,
        metrics.delivery,
        now,
        text_enabled=_text_enabled(settings),
    )
    return {"delivery_status": result.status}


def _dispatch_emergency_wave(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    emergency_id: UUID,
    now: datetime,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> dict[str, object]:
    home_id = _job_home_id(job)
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
        enqueue_worker_job(
            connection,
            kind="emergency_wave",
            home_id=home_id,
            payload={"emergency_id": str(emergency_id)},
            run_at=now,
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
    home_id = _job_home_id(job)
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
            text_enabled=_text_enabled(settings),
        )


def run_reconciler_once(
    settings: Settings,
    now: datetime,
    providers: Mapping[Channel, NotificationProvider],
    metrics: WorkerMetrics,
) -> tuple[int, int]:
    """Run the 60-second schedule, delivery recovery, and retention sweeps."""
    _require_utc(now)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        schedules = reconcile_daily_check_ins(connection, now)
        recovered = recover_stuck_deliveries(connection, now, providers)
        exhausted = _sweep_exhausted_emergencies(connection, now)
        pruned = prune_worker_jobs(connection, now)
        metrics.oldest_queued = _queued_age_metrics(connection, now)
    if recovered or pruned:
        logger.info(
            "worker_reconciler_sweeps_completed",
            extra={
                "event": "worker_reconciler_sweeps_completed",
                "recovered": recovered,
                "pruned": pruned,
                "exhausted_emergencies": exhausted,
            },
        )
    return schedules, recovered


def _sweep_exhausted_emergencies(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Close open emergencies after every ranked wave has had its delivery window."""
    rows = connection.execute(
        """SELECT emergency.id FROM app.emergencies AS emergency
           WHERE emergency.status = 'open'
             AND emergency.current_wave > (
                 SELECT count(DISTINCT member.escalation_rank)
                 FROM app.members AS member
                 WHERE member.home_id = emergency.home_id
                   AND member.invite_status = 'accepted'
                   AND member.escalation_rank IS NOT NULL
                   AND member.gets @> ARRAY['emergencies']::text[]
             )
           ORDER BY emergency.created_at"""
    ).fetchall()
    closed = 0
    for (raw_emergency_id,) in rows:
        if not isinstance(raw_emergency_id, UUID):
            raise RuntimeError("Postgres returned an invalid emergency ID")
        if mark_circle_unreached(connection, raw_emergency_id, now) != "pending":
            closed += 1
    return closed


def _queued_age_metrics(
    connection: Connection[tuple[object, ...]], now: datetime
) -> dict[str, float]:
    rows = connection.execute(
        """SELECT kind, extract(epoch FROM (%s - min(run_at)))
           FROM app.worker_jobs WHERE status = 'queued' AND run_at <= %s GROUP BY kind""",
        (now, now),
    ).fetchall()
    result: dict[str, float] = {}
    for kind, age in rows:
        if not isinstance(kind, str) or not isinstance(age, (int, float, Decimal)):
            raise RuntimeError("Postgres returned invalid queued-job metrics")
        result[kind] = max(0.0, float(age))
    return result


def _text_enabled(settings: Settings) -> bool:
    return settings.text_enabled


def _job_home_id(job: WorkerJob) -> UUID:
    if job.home_id is None:
        raise ValueError("Home-scoped worker job has no home")
    return job.home_id


def _critical_job(kind: str) -> bool:
    return kind in {"check_in_due", "check_in_missed", "emergency_wave", "ring_link_lapsed"}


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC timestamp")


async def run_job_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    stop: asyncio.Event,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: WorkerMetrics | None = None,
) -> None:
    """Run supported durable jobs until a graceful stop signal arrives."""
    current_clock = clock or SystemClock()
    metric_sink = metrics or WorkerMetrics()
    provider_map = providers or configured_providers(DeliveryProviderSettings.load())
    while not stop.is_set():
        try:
            processed = await asyncio.to_thread(
                process_one_job,
                settings,
                current_clock.now(),
                provider_map,
                metric_sink,
            )
            if not processed:
                await asyncio.wait_for(stop.wait(), timeout=settings.job_poll_interval_seconds)
        except TimeoutError:
            continue
        except Exception:
            logger.exception(
                "worker_job_loop_iteration_failed",
                extra={"event": "worker_job_loop_iteration_failed"},
            )
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.job_poll_interval_seconds)
            except TimeoutError:
                continue


async def run_reconciler_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    stop: asyncio.Event,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: WorkerMetrics | None = None,
) -> None:
    """Reconcile immediately on startup and then at the configured 60-second cadence."""
    current_clock = clock or SystemClock()
    metric_sink = metrics or WorkerMetrics()
    provider_map = providers or configured_providers(DeliveryProviderSettings.load())
    while not stop.is_set():
        try:
            await asyncio.to_thread(
                run_reconciler_once, settings, current_clock.now(), provider_map, metric_sink
            )
        except Exception:
            logger.exception(
                "worker_reconciler_iteration_failed",
                extra={"event": "worker_reconciler_iteration_failed"},
            )
        try:
            await asyncio.wait_for(
                stop.wait(), timeout=settings.schedule_reconcile_interval_seconds
            )
        except TimeoutError:
            continue
