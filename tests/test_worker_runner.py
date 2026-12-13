"""Real-Postgres coverage for camera and Ring worker lifecycle jobs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import connect
from services.worker.admin_jobs import register_admin_job_routes
from services.worker.camera_sweep_jobs import dispatch_nightly_sweep, terminal_camera_child
from services.worker.runner import (
    WorkerMetrics,
    process_one_job,
    run_reconciler_loop,
)
from services.worker.settings import Settings as WorkerSettings

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    enqueue_worker_job,
)


def _dsn() -> str:
    return DatabaseSettings.load().database_url


@pytest.fixture
def opted_in_home() -> Iterator[tuple[UUID, UUID, UUID, UUID, UUID]]:
    """Create an enabled home with an accepted resident consent record."""
    holder_user_id, resident_user_id, home_id, holder_id, resident_id = (uuid4() for _ in range(5))
    with connect(_dsn()) as connection:
        connection.execute(
            "INSERT INTO app.users (id) VALUES (%s), (%s)", (holder_user_id, resident_user_id)
        )
        connection.execute(
            """INSERT INTO app.homes (id, holder_user_id, name, timezone, checkin_days,
                       checkin_time_local)
               VALUES (%s, %s, 'Worker schedule', 'America/New_York',
                       ARRAY[1,2,3,4,5,6,7]::smallint[], TIME '09:00')""",
            (home_id, holder_user_id),
        )
        connection.execute(
            """INSERT INTO app.members (id, home_id, user_id, short_ref, display_name,
                       role, is_person_at_home, invite_status, escalation_rank)
               VALUES (%s, %s, %s, %s, 'Holder', 'holder', FALSE, 'accepted', 1),
                      (%s, %s, %s, %s, 'Resident', 'circle_member', TRUE, 'accepted', NULL)""",
            (
                holder_id,
                home_id,
                holder_user_id,
                f"holder-{holder_id}",
                resident_id,
                home_id,
                resident_user_id,
                f"resident-{resident_id}",
            ),
        )
    yield home_id, holder_user_id, resident_user_id, holder_id, resident_id
    with connect(_dsn()) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute(
            "DELETE FROM app.users WHERE id IN (%s, %s)", (holder_user_id, resident_user_id)
        )


def _worker_settings(database_url: str, suresight_test_keys: SureSightTestKeys) -> WorkerSettings:
    return WorkerSettings(
        database_url=database_url,
        app_alembic_head="020_camera_consent_read_access",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
        worker_id=f"worker-{uuid4()}",
        admin_operator_token=suresight_test_keys.secret("worker-runner-admin"),
    )


class FixedClock:
    """Keep operator audit timestamps deterministic in the real-Postgres test."""

    def now(self) -> datetime:
        return datetime(2026, 12, 9, 15, tzinfo=UTC)


@pytest.mark.asyncio
async def test_reconciler_loop_runs_on_startup_and_waits_sixty_seconds(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """OpenSpec: the in-process worker reconciles on startup at a 60-second cadence."""
    import services.worker.runner as runner_module

    settings = _worker_settings(_dsn(), suresight_test_keys)
    stop = asyncio.Event()
    calls: list[tuple[object, ...]] = []
    timeouts: list[float | None] = []
    original_wait_for = asyncio.wait_for

    def record_reconcile(*arguments: object) -> None:
        calls.append(arguments)
        stop.set()

    async def run_in_thread(function: Callable[..., Any], *arguments: Any) -> Any:
        return function(*arguments)

    async def track_wait_timeout(awaitable: Awaitable[Any], timeout: float | None = None) -> Any:
        timeouts.append(timeout)
        return await original_wait_for(awaitable, timeout=timeout)

    monkeypatch.setenv("SURESIGHT_ENVIRONMENT", "development")
    monkeypatch.setattr(runner_module, "run_reconciler_once", record_reconcile)
    monkeypatch.setattr(runner_module.asyncio, "to_thread", run_in_thread)
    monkeypatch.setattr(runner_module.asyncio, "wait_for", track_wait_timeout)

    await run_reconciler_loop(settings, clock=FixedClock(), stop=stop)

    assert len(calls) == 1
    assert calls[0][1] == datetime(2026, 12, 9, 15, tzinfo=UTC)
    assert timeouts == [60.0]


def test_nightly_sweep_fanout_retry_and_terminal_fanin(
    opted_in_home: tuple[UUID, UUID, UUID, UUID, UUID],
) -> None:
    """Parent retries do not reset children; each terminal child decrements once."""
    home_id, *_ = opted_in_home
    device_ids = (uuid4(), uuid4())
    now = datetime(2026, 12, 9, 23, tzinfo=UTC)
    worker_id = f"worker-{uuid4()}"
    sweep_date = now.date().isoformat()
    with connect(_dsn(), autocommit=True, prepare_threshold=None) as connection:
        for index, device_id in enumerate(device_ids):
            connection.execute(
                """INSERT INTO app.devices
                   (id, home_id, ring_device_id, short_ref, name, is_camera)
                   VALUES (%s, %s, %s, %s, %s, TRUE)""",
                (
                    device_id,
                    home_id,
                    f"ring-{device_id}",
                    f"cam-stage3-{index}-{device_id}",
                    "Camera",
                ),
            )
        parent_id = enqueue_worker_job(
            connection,
            kind="nightly_sweep",
            home_id=home_id,
            payload={
                "sweep_date": sweep_date,
                "deadline": (now + timedelta(minutes=20)).isoformat(),
            },
            run_at=now,
            idempotency_key=f"test-sweep:{home_id}:{sweep_date}",
        )
        parent = claim_worker_job(connection, worker_id, now, job_id=parent_id)
        assert parent is not None
        first = dispatch_nightly_sweep(connection, parent, now)
        assert first == {"status": "fanned_out", "children_inserted": 2, "cameras": 2}
        assert complete_worker_job(connection, parent_id, worker_id, first, now)

        retry = dispatch_nightly_sweep(connection, parent, now)
        assert retry["children_inserted"] == 0
        assert connection.execute(
            "SELECT pending_children FROM app.worker_jobs WHERE id = %s", (parent_id,)
        ).fetchone() == (2,)
        child_rows = connection.execute(
            """SELECT id FROM app.worker_jobs WHERE parent_job_id = %s
               AND kind = 'camera_look' ORDER BY id""",
            (parent_id,),
        ).fetchall()
        assert len(child_rows) == 2

        first_child = claim_worker_job(connection, worker_id, now, kind="camera_look")
        assert first_child is not None
        assert terminal_camera_child(
            connection,
            first_child,
            now,
            terminal_status="completed",
            result={"status": "clear"},
            worker_id=worker_id,
        )
        second_child = claim_worker_job(connection, worker_id, now, kind="camera_look")
        assert second_child is not None
        assert terminal_camera_child(
            connection,
            second_child,
            now,
            terminal_status="dead",
            result={"status": "dead"},
            worker_id=worker_id,
        )
        assert connection.execute(
            "SELECT pending_children FROM app.worker_jobs WHERE id = %s", (parent_id,)
        ).fetchone() == (0,)
        assert connection.execute(
            """SELECT count(*) FROM app.worker_jobs
               WHERE idempotency_key = %s""",
            (f"sweep-aggregate:{parent_id}",),
        ).fetchone() == (1,)
        assert connection.execute(
            """SELECT count(*) FROM app.worker_jobs WHERE home_id = %s
               AND kind = 'check_in_due'""",
            (home_id,),
        ).fetchone() == (0,)


def test_quiet_hours_deferred_ring_link_alert_is_rescheduled(
    opted_in_home: tuple[UUID, UUID, UUID, UUID, UUID],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id, _, _, holder_id, _ = opted_in_home
    now = datetime(2026, 12, 9, 4, tzinfo=UTC)
    request_id = new_ulid()
    settings = _worker_settings(_dsn(), suresight_test_keys)
    with connect(_dsn(), autocommit=True) as connection:
        connection.execute(
            """UPDATE app.members SET quiet_hours =
               '{"start":"22:00","end":"07:00"}' WHERE id = %s""",
            (holder_id,),
        )
        enqueue_worker_job(
            connection,
            kind="ring_link_lapsed",
            home_id=home_id,
            payload={},
            request_id=request_id,
            run_at=now,
            idempotency_key=f"deferred-ring-link:{uuid4()}",
        )
        assert process_one_job(settings, now, {}, WorkerMetrics())
        retry = connection.execute(
            """SELECT run_at FROM app.worker_jobs WHERE idempotency_key LIKE %s""",
            (f"ring-link-lapsed-delivery-retry:{request_id}:%",),
        ).fetchone()
        assert retry == (datetime(2026, 12, 9, 12, tzinfo=UTC),)


def test_operator_requeue_requires_dead_status_and_audits(
    opted_in_home: tuple[UUID, UUID, UUID, UUID, UUID],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Only an authenticated operator can replay a dead job, with an audit row."""
    home_id, *_ = opted_in_home
    settings = _worker_settings(_dsn(), suresight_test_keys)
    with connect(_dsn(), autocommit=True) as connection:
        job_id = enqueue_worker_job(
            connection,
            kind="ring_link_lapsed",
            home_id=home_id,
            payload={},
            run_at=datetime(2026, 12, 9, 15, tzinfo=UTC),
            idempotency_key=f"test-requeue:{uuid4()}",
        )
    app = FastAPI()
    app.state.worker_metrics = WorkerMetrics()
    register_admin_job_routes(app, settings, clock=FixedClock())
    client = TestClient(app)
    route = f"/admin/jobs/{job_id}/requeue"
    assert client.post(route).status_code == 401
    auth = {"Authorization": f"Bearer {suresight_test_keys.text('worker-runner-admin')}"}
    assert client.post(route, headers=auth).status_code == 409
    with connect(_dsn(), autocommit=True) as connection:
        assert connection.execute(
            "SELECT status FROM app.worker_jobs WHERE id = %s", (job_id,)
        ).fetchone() == ("queued",)
        connection.execute("UPDATE app.worker_jobs SET status = 'dead' WHERE id = %s", (job_id,))
    response = client.post(route, headers=auth)
    assert response.status_code == 202
    assert response.json() == {"status": "queued"}
    assert client.post(route, headers=auth).status_code == 409
    with connect(_dsn(), autocommit=True) as connection:
        assert connection.execute(
            "SELECT status FROM app.worker_jobs WHERE id = %s", (job_id,)
        ).fetchone() == ("queued",)
        assert connection.execute(
            "SELECT count(*) FROM app.worker_job_requeue_audit WHERE job_id = %s", (job_id,)
        ).fetchone() == (1,)
