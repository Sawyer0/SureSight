"""Real-Postgres coverage for Stage 4 daily SLO evaluation outcomes."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from psycopg import connect
from services.worker.slo_budget import evaluate_error_budget
from services.worker.slo_budget import main as slo_budget_main
from services.worker.slo_evaluation_jobs import dispatch_slo_evaluation, local_day_window
from services.worker.worker_metrics import WorkerMetrics

from database_settings import DatabaseSettings
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def test_local_day_window_accounts_for_dst_transitions() -> None:
    """OpenSpec Stage 4 task 2.2: SLO windows follow each home's local calendar day."""
    spring_start, spring_end = local_day_window(date(2026, 3, 8), "America/New_York")
    fall_start, fall_end = local_day_window(date(2026, 11, 1), "America/New_York")

    assert spring_end - spring_start == timedelta(hours=23)
    assert fall_end - fall_start == timedelta(hours=25)


def test_eod_evaluations_record_missing_and_delivered_outcomes(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec Stage 4 task 2.2: EOD SLI rows include missing prompts and first contacts."""
    home_id, holder_user_id, _ = camera_consented_home
    dsn = DatabaseSettings.load().database_url
    evaluation_date = date(2026, 12, 8)
    start = datetime(2026, 12, 8, tzinfo=UTC)
    first_prompt_id, missing_prompt_id, late_prompt_id, away_check_in_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    confirmed_check_in_id, later_used_check_in_id = uuid4(), uuid4()
    first_emergency_id, missing_emergency_id = uuid4(), uuid4()
    now = datetime(2026, 12, 9, 0, 5, tzinfo=UTC)

    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        connection.execute("UPDATE app.homes SET timezone = 'UTC' WHERE id = %s", (home_id,))
        connection.execute(
            """INSERT INTO app.check_ins
                   (id, home_id, short_ref, kind, scheduled_for, status, prompted_at)
               VALUES (%s, %s, %s, 'daily', %s, 'prompted', %s),
                      (%s, %s, %s, 'daily', %s, 'prompted', %s),
                      (%s, %s, %s, 'daily', %s, 'prompted', %s),
                      (%s, %s, %s, 'daily', %s, 'away', NULL),
                      (%s, %s, %s, 'daily', %s, 'confirmed', %s),
                      (%s, %s, %s, 'daily', %s, 'later_used', %s)""",
            (
                first_prompt_id,
                home_id,
                f"prompt-{first_prompt_id}",
                start + timedelta(hours=9),
                start + timedelta(hours=9, seconds=300),
                missing_prompt_id,
                home_id,
                f"prompt-{missing_prompt_id}",
                start + timedelta(hours=10),
                start + timedelta(hours=10),
                late_prompt_id,
                home_id,
                f"prompt-{late_prompt_id}",
                start + timedelta(hours=10, minutes=1),
                start + timedelta(hours=10, minutes=1, seconds=301),
                away_check_in_id,
                home_id,
                f"prompt-{away_check_in_id}",
                start + timedelta(hours=10, minutes=2),
                confirmed_check_in_id,
                home_id,
                f"prompt-{confirmed_check_in_id}",
                start + timedelta(hours=10, minutes=3),
                start + timedelta(hours=10, minutes=3, seconds=30),
                later_used_check_in_id,
                home_id,
                f"prompt-{later_used_check_in_id}",
                start + timedelta(hours=10, minutes=4),
                start + timedelta(hours=10, minutes=4, seconds=45),
            ),
        )
        member_row = connection.execute(
            "SELECT id FROM app.members WHERE home_id = %s AND user_id = %s",
            (home_id, holder_user_id),
        ).fetchone()
        assert member_row is not None and isinstance(member_row[0], UUID)
        holder_member_id = member_row[0]

        def record_check_in_delivery(check_in_id: UUID, delivered_at: datetime) -> None:
            job_id = enqueue_worker_job(
                connection,
                kind="check_in_due",
                home_id=home_id,
                payload={"check_in_id": str(check_in_id)},
                run_at=delivered_at,
                idempotency_key=f"slo-check-in-job:{check_in_id}",
            )
            request_row = connection.execute(
                "SELECT request_id FROM app.worker_jobs WHERE id = %s", (job_id,)
            ).fetchone()
            if request_row is None or not isinstance(request_row[0], str):
                raise RuntimeError("The check-in prompt job request ID was not persisted")
            connection.execute(
                """INSERT INTO app.deliveries
                       (id, home_id, member_id, kind, request_id, dedupe_key, channel,
                        status, sent_at)
                   VALUES (%s, %s, %s, 'check_in', %s, %s, 'push', 'sent', %s)""",
                (
                    uuid4(),
                    home_id,
                    holder_member_id,
                    request_row[0],
                    f"slo-check-in-delivery:{check_in_id}",
                    delivered_at,
                ),
            )

        record_check_in_delivery(first_prompt_id, start + timedelta(hours=9, seconds=300))
        record_check_in_delivery(
            late_prompt_id, start + timedelta(hours=10, minutes=1, seconds=301)
        )
        record_check_in_delivery(
            confirmed_check_in_id, start + timedelta(hours=10, minutes=3, seconds=30)
        )
        record_check_in_delivery(
            later_used_check_in_id, start + timedelta(hours=10, minutes=4, seconds=45)
        )
        connection.execute(
            """INSERT INTO app.emergencies
                   (id, home_id, short_ref, reason, created_at)
               VALUES (%s, %s, %s, 'check_in_missed', %s),
                      (%s, %s, %s, 'check_in_help', %s)""",
            (
                first_emergency_id,
                home_id,
                f"emergency-{first_emergency_id}",
                start + timedelta(hours=11),
                missing_emergency_id,
                home_id,
                f"emergency-{missing_emergency_id}",
                start + timedelta(hours=12),
            ),
        )
        connection.execute(
            """INSERT INTO app.deliveries
                   (id, home_id, member_id, kind, ref_id, request_id, dedupe_key,
                    channel, status, sent_at)
               VALUES (%s, %s, %s, 'emergency', %s, %s, %s, 'push', 'sent', %s)""",
            (
                uuid4(),
                home_id,
                holder_member_id,
                first_emergency_id,
                new_ulid(),
                f"slo-test-{uuid4()}",
                start + timedelta(hours=11, seconds=30),
            ),
        )
        job = WorkerJob(
            id=1,
            home_id=home_id,
            kind="slo_evaluation",
            payload={"evaluation_date": evaluation_date.isoformat()},
            attempts=1,
            max_attempts=3,
            request_id=new_ulid(),
            parent_job_id=None,
            pending_children=0,
        )
        metrics = WorkerMetrics()

        result = dispatch_slo_evaluation(connection, job, now, metrics)
        retry_result = dispatch_slo_evaluation(connection, job, now, metrics)
        rows = connection.execute(
            """SELECT subject_id, sli_name, outcome, latency_seconds
               FROM app.slo_evaluations
               WHERE home_id = %s AND window_date = %s
               ORDER BY sli_name, outcome""",
            (home_id, evaluation_date),
        ).fetchall()

    assert result == {
        "status": "evaluated",
        "window_date": evaluation_date.isoformat(),
        "check_in_prompts": 5,
        "emergency_first_contacts": 2,
        "missing": 3,
    }
    assert retry_result["check_in_prompts"] == 0
    assert retry_result["emergency_first_contacts"] == 0
    assert {row[0]: (row[1], row[2], row[3]) for row in rows if row[1] == "check_in_prompt"} == {
        first_prompt_id: ("check_in_prompt", "good", 300.0),
        missing_prompt_id: ("check_in_prompt", "missing", None),
        late_prompt_id: ("check_in_prompt", "missing", 301.0),
        confirmed_check_in_id: ("check_in_prompt", "good", 30.0),
        later_used_check_in_id: ("check_in_prompt", "good", 45.0),
    }
    assert away_check_in_id not in {row[0] for row in rows}
    assert sorted(
        (row[1], row[2], row[3]) for row in rows if row[1] == "emergency_first_contact"
    ) == [
        ("emergency_first_contact", "good", 30.0),
        ("emergency_first_contact", "missing", None),
    ]


def test_eod_evaluation_ignores_check_ins_when_consent_is_disabled(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    """Stage 4 task 2.2: disabled check-ins do not enter the prompt SLI denominator."""
    home_id, _, _ = camera_consented_home
    dsn = DatabaseSettings.load().database_url
    evaluation_date = date(2026, 12, 8)
    start = datetime(2026, 12, 8, tzinfo=UTC)
    check_in_id = uuid4()
    now = datetime(2026, 12, 9, 0, 5, tzinfo=UTC)

    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        connection.execute(
            "UPDATE app.homes SET timezone = 'UTC', checkins_enabled = FALSE WHERE id = %s",
            (home_id,),
        )
        connection.execute(
            """INSERT INTO app.check_ins
                   (id, home_id, short_ref, kind, scheduled_for, status, prompted_at)
               VALUES (%s, %s, %s, 'daily', %s, 'prompted', %s)""",
            (
                check_in_id,
                home_id,
                f"prompt-{check_in_id}",
                start + timedelta(hours=9),
                start + timedelta(hours=9),
            ),
        )
        job = WorkerJob(
            id=1,
            home_id=home_id,
            kind="slo_evaluation",
            payload={"evaluation_date": evaluation_date.isoformat()},
            attempts=1,
            max_attempts=3,
            request_id=new_ulid(),
            parent_job_id=None,
            pending_children=0,
        )
        result = dispatch_slo_evaluation(connection, job, now, WorkerMetrics())
        recorded = connection.execute(
            """SELECT count(*) FROM app.slo_evaluations
               WHERE home_id = %s AND sli_name = 'check_in_prompt' AND subject_id = %s""",
            (home_id, check_in_id),
        ).fetchone()

    assert result["check_in_prompts"] == 0
    assert recorded == (0,)


def test_error_budget_gate_enforces_rolling_window_and_latency_cutoffs(
    camera_consented_home: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """OpenSpec Stage 4 task 2.2: Error-budget exhaustion freezes deployments unless overridden."""
    home_id, _, _ = camera_consented_home
    dsn = DatabaseSettings.load().database_url
    as_of = date(2026, 6, 30)
    stale_date = as_of - timedelta(days=30)
    evaluated_at = datetime(2026, 7, 1, 0, 5, tzinfo=UTC)

    check_in_rows: list[tuple[object, ...]] = [
        (home_id, "check_in_prompt", stale_date, uuid4(), "missing", None, evaluated_at)
        for _ in range(5)
    ]
    check_in_rows.extend(
        (
            home_id,
            "check_in_prompt",
            as_of - timedelta(days=offset % 29),
            uuid4(),
            "good",
            300.0,
            evaluated_at,
        )
        for offset in range(198)
    )
    check_in_rows.append((home_id, "check_in_prompt", as_of, uuid4(), "good", 300.1, evaluated_at))
    check_in_rows.append(
        (home_id, "check_in_prompt", as_of, uuid4(), "missing", None, evaluated_at)
    )

    emergency_rows: list[tuple[object, ...]] = [
        (home_id, "emergency_first_contact", stale_date, uuid4(), "missing", None, evaluated_at),
        *[
            (
                home_id,
                "emergency_first_contact",
                as_of - timedelta(days=offset),
                uuid4(),
                "good",
                60.0,
                evaluated_at,
            )
            for offset in range(8)
        ],
        (home_id, "emergency_first_contact", as_of, uuid4(), "good", 60.1, evaluated_at),
        (home_id, "emergency_first_contact", as_of, uuid4(), "missing", None, evaluated_at),
    ]

    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO app.slo_evaluations
                       (home_id, sli_name, window_date, subject_id, outcome,
                        latency_seconds, evaluated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                check_in_rows + emergency_rows,
            )
        connection.execute("SET ROLE suresight_ro")
        report = evaluate_error_budget(connection, as_of)

    assert report.window_start == date(2026, 6, 1)
    assert report.window_end == as_of
    assert report.frozen is True
    assert report.warning is True
    by_name = {item.sli_name: item for item in report.slis}
    assert by_name["check_in_prompt"].total_count == 200
    assert by_name["check_in_prompt"].good_count == 198
    assert by_name["check_in_prompt"].bad_count == 2
    assert by_name["check_in_prompt"].frozen is True
    assert by_name["emergency_first_contact"].total_count == 10
    assert by_name["emergency_first_contact"].good_count == 8
    assert by_name["emergency_first_contact"].bad_count == 2
    assert by_name["emergency_first_contact"].frozen is True

    monkeypatch.setenv("SURESIGHT_SLO_DATABASE_URL", dsn)
    assert slo_budget_main(["--as-of", as_of.isoformat()]) == 1
    cli_output = capsys.readouterr()
    assert json.loads(cli_output.out)["frozen"] is True
    assert "Deployment frozen" in cli_output.err
