"""Daily SLI evaluation for scheduled check-ins and emergency first contact."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from psycopg.types.json import Jsonb
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.job_records import WorkerJob


def reconcile_slo_evaluations(connection: Connection[tuple[object, ...]], now: datetime) -> int:
    """Queue yesterday's local-day SLI evaluation for each home after local midnight."""
    if now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("SLO schedule reconciliation requires a UTC instant")
    homes = connection.execute("SELECT id, timezone FROM app.homes ORDER BY id").fetchall()
    inserted = 0
    for home_id, timezone_name in homes:
        if not isinstance(home_id, UUID) or not isinstance(timezone_name, str):
            raise RuntimeError("Postgres returned an invalid SLO evaluation home")
        local_now = now.astimezone(ZoneInfo(timezone_name))
        local_midnight = datetime.combine(local_now.date(), time.min, tzinfo=local_now.tzinfo)
        if local_now < local_midnight + timedelta(seconds=300):
            continue
        evaluation_date = local_now.date() - timedelta(days=1)
        with connection.transaction():
            connection.execute("SELECT id FROM app.homes WHERE id = %s FOR SHARE", (home_id,))
            row = connection.execute(
                """INSERT INTO app.worker_jobs
                       (kind, home_id, payload, run_at, idempotency_key, request_id)
                   VALUES ('slo_evaluation', %s, %s, %s, %s, %s)
                   ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
                (
                    home_id,
                    Jsonb({"evaluation_date": evaluation_date.isoformat()}),
                    now,
                    f"slo-evaluation:{home_id}:{evaluation_date.isoformat()}",
                    new_ulid(),
                ),
            ).fetchone()
            if row is not None:
                inserted += 1
    return inserted


def dispatch_slo_evaluation(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    metrics: WorkerMetrics,
) -> dict[str, object]:
    """Persist EOD outcomes and emit low-cardinality SLI observations once."""
    if job.home_id is None:
        raise ValueError("SLO evaluation job has no home")
    raw_date = job.payload.get("evaluation_date")
    if not isinstance(raw_date, str):
        raise ValueError("SLO evaluation job has no evaluation_date")
    try:
        evaluation_date = date.fromisoformat(raw_date)
    except ValueError as error:
        raise ValueError("SLO evaluation job has an invalid evaluation_date") from error
    timezone_row = connection.execute(
        "SELECT timezone FROM app.homes WHERE id = %s", (job.home_id,)
    ).fetchone()
    if timezone_row is None or not isinstance(timezone_row[0], str):
        raise RuntimeError("SLO evaluation home or timezone is missing")
    window_start, window_end = local_day_window(evaluation_date, timezone_row[0])
    with connection.transaction():
        new_check_ins = _evaluate_check_in_prompts(
            connection, job.home_id, evaluation_date, window_start, window_end, now
        )
        new_emergencies = _evaluate_emergency_contacts(
            connection, job.home_id, evaluation_date, window_start, window_end, now
        )

    for outcome, latency_seconds in new_check_ins:
        metrics.observe_slo_outcome("check_in_prompt", outcome, latency_seconds)
    for outcome, latency_seconds in new_emergencies:
        metrics.observe_slo_outcome("emergency_first_contact", outcome, latency_seconds)
    return {
        "status": "evaluated",
        "window_date": evaluation_date.isoformat(),
        "check_in_prompts": len(new_check_ins),
        "emergency_first_contacts": len(new_emergencies),
        "missing": sum(outcome == "missing" for outcome, _ in new_check_ins + new_emergencies),
    }


def _evaluate_check_in_prompts(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    evaluation_date: date,
    window_start: datetime,
    window_end: datetime,
    now: datetime,
) -> list[tuple[str, float | None]]:
    """Persist delivered-prompt latency or missing outcomes for expected check-ins."""
    check_ins = connection.execute(
        """SELECT check_in.id, check_in.scheduled_for, first_prompt.sent_at
           FROM app.check_ins AS check_in
           JOIN app.homes AS home ON home.id = check_in.home_id
           LEFT JOIN LATERAL (
               SELECT min(delivery.sent_at) AS sent_at
               FROM app.worker_jobs AS prompt_job
               JOIN app.deliveries AS delivery
                 ON delivery.home_id = prompt_job.home_id
                AND delivery.request_id = prompt_job.request_id
               WHERE prompt_job.home_id = check_in.home_id
                 AND prompt_job.kind = 'check_in_due'
                 AND prompt_job.payload ->> 'check_in_id' = check_in.id::text
                 AND delivery.kind = 'check_in' AND delivery.status = 'sent'
                 AND delivery.sent_at IS NOT NULL
                 AND delivery.sent_at >= check_in.scheduled_for AND delivery.sent_at <= %s
           ) AS first_prompt ON TRUE
           WHERE check_in.home_id = %s AND home.checkins_enabled = TRUE
             AND check_in.kind = 'daily'
             AND check_in.status <> 'canceled'
             AND (check_in.status <> 'away' OR check_in.prompted_at IS NOT NULL)
             AND check_in.scheduled_for >= %s AND check_in.scheduled_for < %s
           ORDER BY check_in.id""",
        (now, home_id, window_start, window_end),
    ).fetchall()
    outcomes: list[tuple[str, float | None]] = []
    for check_in_id, scheduled_for, prompted_at in check_ins:
        if (
            not isinstance(check_in_id, UUID)
            or not isinstance(scheduled_for, datetime)
            or (prompted_at is not None and not isinstance(prompted_at, datetime))
        ):
            raise RuntimeError("Postgres returned an invalid check-in SLI row")
        latency_seconds = (
            (prompted_at - scheduled_for).total_seconds()
            if isinstance(prompted_at, datetime)
            else None
        )
        if latency_seconds is not None and latency_seconds < 0:
            raise RuntimeError("Check-in prompt predates its scheduled timestamp")
        outcome = "good" if latency_seconds is not None and latency_seconds <= 300 else "missing"
        recorded = connection.execute(
            """INSERT INTO app.slo_evaluations
                   (home_id, sli_name, window_date, subject_id, outcome,
                    latency_seconds, evaluated_at)
               VALUES (%s, 'check_in_prompt', %s, %s, %s, %s, %s)
               ON CONFLICT (home_id, sli_name, window_date, subject_id) DO NOTHING
               RETURNING outcome, latency_seconds""",
            (home_id, evaluation_date, check_in_id, outcome, latency_seconds, now),
        ).fetchone()
        if recorded is not None:
            outcomes.append((outcome, latency_seconds))
    return outcomes


def _evaluate_emergency_contacts(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    evaluation_date: date,
    window_start: datetime,
    window_end: datetime,
    now: datetime,
) -> list[tuple[str, float | None]]:
    """Persist earliest delivery latency or a missing-contact outcome per emergency."""
    emergencies = connection.execute(
        """SELECT emergency.id, emergency.created_at, first_contact.sent_at
           FROM app.emergencies AS emergency
           LEFT JOIN LATERAL (
               SELECT min(delivery.sent_at) AS sent_at
               FROM app.deliveries AS delivery
               WHERE delivery.kind = 'emergency' AND delivery.ref_id = emergency.id
                 AND delivery.status = 'sent' AND delivery.sent_at IS NOT NULL
                 AND delivery.sent_at >= emergency.created_at
                 AND delivery.sent_at <= %s
           ) AS first_contact ON TRUE
           WHERE emergency.home_id = %s
             AND emergency.created_at >= %s AND emergency.created_at < %s
           ORDER BY emergency.id""",
        (now, home_id, window_start, window_end),
    ).fetchall()
    outcomes: list[tuple[str, float | None]] = []
    for emergency_id, opened_at, first_contact_at in emergencies:
        if (
            not isinstance(emergency_id, UUID)
            or not isinstance(opened_at, datetime)
            or (first_contact_at is not None and not isinstance(first_contact_at, datetime))
        ):
            raise RuntimeError("Postgres returned an invalid emergency SLI row")
        latency_seconds = (
            (first_contact_at - opened_at).total_seconds()
            if isinstance(first_contact_at, datetime)
            else None
        )
        if latency_seconds is not None and latency_seconds < 0:
            raise RuntimeError("Emergency delivery predates its opening timestamp")
        outcome = "good" if latency_seconds is not None and latency_seconds <= 60 else "missing"
        recorded = connection.execute(
            """INSERT INTO app.slo_evaluations
                   (home_id, sli_name, window_date, subject_id, outcome,
                    latency_seconds, evaluated_at)
               VALUES (%s, 'emergency_first_contact', %s, %s, %s, %s, %s)
               ON CONFLICT (home_id, sli_name, window_date, subject_id) DO NOTHING
               RETURNING outcome, latency_seconds""",
            (home_id, evaluation_date, emergency_id, outcome, latency_seconds, now),
        ).fetchone()
        if recorded is not None:
            outcomes.append((outcome, latency_seconds))
    return outcomes


def local_day_window(evaluation_date: date, timezone_name: str) -> tuple[datetime, datetime]:
    """Convert a home-local calendar day to a half-open UTC range, including DST days."""
    timezone = ZoneInfo(timezone_name)
    start = datetime.combine(evaluation_date, time.min, tzinfo=timezone)
    end = datetime.combine(evaluation_date + timedelta(days=1), time.min, tzinfo=timezone)
    return start.astimezone(UTC), end.astimezone(UTC)
