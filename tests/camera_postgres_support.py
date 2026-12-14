"""Helpers for real-Postgres camera worker acceptance tests."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import Connection
from services.worker.camera_sweep_jobs import dispatch_nightly_sweep, terminal_camera_child
from services.worker.settings import Settings as WorkerSettings

from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    enqueue_worker_job,
)


def camera_worker_settings(database_url: str, *, cache_minutes: int = 720) -> WorkerSettings:
    return WorkerSettings(
        database_url=database_url,
        app_alembic_head="020_camera_consent_read_access",
        weather_user_agent="SureSight integration test/0.1 (test@example.invalid)",
        weather_grid_cache_ttl_minutes=cache_minutes,
        worker_id=f"camera-test-{uuid4()}",
    )


def add_camera(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    *,
    take: bool = False,
    online: bool = True,
) -> UUID:
    device_id = uuid4()
    connection.execute(
        """INSERT INTO app.devices
           (id, home_id, ring_device_id, short_ref, name, encryption_mode, is_online, is_camera)
           VALUES (%s, %s, %s, %s, 'Test camera', %s, %s, TRUE)""",
        (
            device_id,
            home_id,
            f"ring-{device_id}",
            f"cam-{device_id}",
            "take" if take else "none",
            online,
        ),
    )
    coverage_time = datetime(2026, 12, 9, 12, tzinfo=UTC)
    connection.execute(
        """INSERT INTO app.ring_device_coverage
           (device_id, home_id, ring_device_id, ring_location_id, coverage_status,
            source_updated_at, refreshed_at)
           VALUES (%s, %s, %s, %s, 'active', %s, %s)""",
        (
            device_id,
            home_id,
            f"ring-{device_id}",
            f"test-location-{home_id}",
            coverage_time,
            coverage_time,
        ),
    )
    return device_id


def add_watch(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    created_at: datetime,
    *,
    status: str = "active",
    expires_at: datetime | None = None,
    one_time: bool = False,
    question: str = "Is the door closed?",
) -> UUID:
    row = connection.execute(
        "SELECT id, role, is_person_at_home FROM app.members "
        "WHERE home_id = %s AND role = 'holder' LIMIT 1",
        (home_id,),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise RuntimeError("Camera watch fixture requires a holder membership")
    watch_id = uuid4()
    connection.execute(
        """INSERT INTO app.watches
           (id, home_id, device_id, created_by_member_id, created_by_role,
            created_by_is_person_at_home, question, one_time, status, expires_at,
            created_at, updated_at, every_minutes, notify_member_ids)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 30, ARRAY[]::uuid[])""",
        (
            watch_id,
            home_id,
            device_id,
            row[0],
            row[1],
            row[2],
            question,
            one_time,
            status,
            expires_at or created_at + timedelta(days=1),
            created_at,
            created_at,
        ),
    )
    return watch_id


def finish_sweep_child(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    now: datetime,
    result: Mapping[str, object],
    worker_id: str,
    terminal_status: str = "completed",
) -> None:
    """Fan out one selected device and durably finish its child job."""
    sweep_date = now.date().isoformat()
    connection.execute(
        "UPDATE app.devices SET checks_enabled = (id = %s) WHERE home_id = %s",
        (device_id, home_id),
    )
    parent_id = enqueue_worker_job(
        connection,
        kind="nightly_sweep",
        home_id=home_id,
        payload={"sweep_date": sweep_date, "deadline": (now + timedelta(minutes=20)).isoformat()},
        run_at=now,
        idempotency_key=f"camera-acceptance-sweep:{home_id}:{sweep_date}",
    )
    parent = claim_worker_job(connection, worker_id, now, job_id=parent_id)
    assert parent is not None
    assert dispatch_nightly_sweep(connection, parent, now)["children_inserted"] == 1
    assert complete_worker_job(connection, parent_id, worker_id, {"status": "fanned_out"}, now)
    child_id_row = connection.execute(
        "SELECT id FROM app.worker_jobs WHERE parent_job_id = %s AND kind = 'camera_look'",
        (parent_id,),
    ).fetchone()
    assert child_id_row is not None and isinstance(child_id_row[0], int)
    child = claim_worker_job(connection, worker_id, now, job_id=child_id_row[0])
    assert child is not None and child.payload["device_id"] == str(device_id)
    assert terminal_camera_child(
        connection,
        child,
        now,
        terminal_status=terminal_status,
        result=result,
        worker_id=worker_id,
    )
    connection.execute(
        "UPDATE app.devices SET checks_enabled = TRUE WHERE home_id = %s", (home_id,)
    )
