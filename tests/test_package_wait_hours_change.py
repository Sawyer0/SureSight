"""PostgreSQL test verifying set_package_wait_hours updates homes and reschedules alerts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from psycopg import connect

from database_settings import DatabaseSettings
from suresight_core.changes.home_changes import set_package_wait_hours
from suresight_core.changes.undo_targets import restore_snapshot


def test_set_package_wait_hours_updates_home_and_reschedules_open_alert() -> None:
    db_url = DatabaseSettings.load().database_url
    now = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
    opened_at = now - timedelta(minutes=30)
    home_id, holder_id, incident_id, outbox_id, job_id = (uuid4() for _ in range(5))
    device_id = uuid4()

    with connect(db_url, autocommit=False) as conn:
        conn.execute(
            """INSERT INTO app.users (id, email, auth_subject)
               VALUES (%s, %s, %s)""",
            (holder_id, f"wait-{holder_id}@test.invalid", f"email:wait-{holder_id}@test.invalid"),
        )
        conn.execute(
            """INSERT INTO app.homes
                   (id, name, holder_user_id, package_wait_hours, created_at, updated_at)
               VALUES (%s, %s, %s, 3, %s, %s)""",
            (home_id, "Wait Test Home", holder_id, now, now),
        )
        conn.execute(
            """INSERT INTO app.devices
                   (id, home_id, short_ref, ring_device_id, name, created_at, updated_at)
               VALUES (%s, %s, 'cam-1', %s, 'Front Door', %s, %s)""",
            (device_id, home_id, f"ring-{device_id}", now, now),
        )
        conn.execute(
            """INSERT INTO app.condition_alert_incidents
                   (id, home_id, device_id, condition, status, opened_at, created_at, updated_at)
               VALUES (%s, %s, %s, 'package_waiting', 'open', %s, %s, %s)""",
            (incident_id, home_id, device_id, opened_at, now, now),
        )
        conn.execute(
            """INSERT INTO app.condition_alert_outbox
                   (id, incident_id, transition, request_id, body, status,
                    due_at, created_at, updated_at)
               VALUES (%s, %s, 'opened', %s, 'A package is waiting.', 'queued', %s, %s, %s)""",
            (
                outbox_id,
                incident_id,
                f"req-{outbox_id}",
                opened_at + timedelta(hours=3),
                now,
                now,
            ),
        )
        job_row_id = conn.execute(
            """INSERT INTO app.worker_jobs
                   (home_id, kind, status, idempotency_key, payload,
                    run_at, created_at, updated_at, request_id)
               VALUES (%s, 'condition_alert_delivery', 'queued',
                       %s, '{}'::jsonb, %s, %s, %s, %s)
               RETURNING id""",
            (
                home_id,
                f"condition-alert:{outbox_id}",
                opened_at + timedelta(hours=3),
                now,
                now,
                f"req-{job_id}",
            ),
        ).fetchone()
        assert job_row_id is not None
        inserted_job_id = job_row_id[0]

        targets = set_package_wait_hours(conn, home_id, 2, now)
        assert len(targets) == 1

        home_row = conn.execute(
            "SELECT package_wait_hours FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone()
        assert home_row == (2,)
        outbox_row = conn.execute(
            "SELECT due_at FROM app.condition_alert_outbox WHERE id = %s", (outbox_id,)
        ).fetchone()
        assert outbox_row == (opened_at + timedelta(hours=2),)
        job_row = conn.execute(
            "SELECT run_at FROM app.worker_jobs WHERE id = %s", (inserted_job_id,)
        ).fetchone()
        assert job_row == (opened_at + timedelta(hours=2),)

        restore_snapshot(conn, home_id, targets[0], now)
        reverted_home = conn.execute(
            "SELECT package_wait_hours FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone()
        assert reverted_home == (3,)
        reverted_outbox = conn.execute(
            "SELECT due_at FROM app.condition_alert_outbox WHERE id = %s", (outbox_id,)
        ).fetchone()
        assert reverted_outbox == (opened_at + timedelta(hours=3),)
        reverted_job = conn.execute(
            "SELECT run_at FROM app.worker_jobs WHERE id = %s", (inserted_job_id,)
        ).fetchone()
        assert reverted_job == (opened_at + timedelta(hours=3),)
        conn.rollback()
