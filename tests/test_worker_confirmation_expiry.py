"""Checks the worker expiry poller's injected clock and shutdown behavior."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import connect
from psycopg.types.json import Jsonb
from services.worker.confirmation_expiry import (
    oldest_expired_pending_age_seconds,
    run_confirmation_expiry_loop,
    sweep_expired_confirmations,
)
from services.worker.settings import Settings

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.jobs.ids import new_ulid


class FixedClock:
    """Return one deterministic instant for an expiry sweep."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


async def test_expiry_loop_passes_injected_clock_to_sweep(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """The first worker sweep uses the injected UTC clock and cleanly stops."""
    instant = datetime(2026, 12, 8, 12, tzinfo=UTC)
    settings = Settings(
        database_url="postgresql://worker@localhost/suresight",
        app_alembic_head="005_confirmation_notice",
        agent_internal_url="http://agent:8080",
        agent_internal_token=suresight_test_keys.secret("confirmation-expiry-agent"),
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
        confirmation_expiry_interval_seconds=60,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    observed: list[tuple[Settings, datetime]] = []

    def sweep(sweep_settings: Settings, now: datetime) -> int:
        observed.append((sweep_settings, now))
        loop.call_soon_threadsafe(stop.set)
        return 0

    await run_confirmation_expiry_loop(
        settings,
        clock=FixedClock(instant),
        sweep=sweep,
        stop=stop,
    )

    assert observed == [(settings, instant)]


def test_postgres_expiry_sweep_uses_injected_instant_and_queues_terminal_jobs(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A real Postgres sweep expires due state and retains its terminal work."""
    database_url = DatabaseSettings.load().database_url
    user_id, home_id, member_id, confirmation_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 8, 12, tzinfo=UTC)
    expiry_time = now - timedelta(seconds=1)
    settings = Settings(
        database_url=database_url,
        app_alembic_head="005_confirmation_notice",
        agent_internal_url="http://agent:8080",
        agent_internal_token=suresight_test_keys.secret("confirmation-expiry-agent"),
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
    )
    with connect(database_url) as connection:
        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (user_id,))
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'Expiry test')",
            (home_id, user_id),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status,
                can_look_in
            ) VALUES (%s, %s, %s, %s, 'Expiry actor', 'holder', 'accepted', FALSE)
            """,
            (member_id, home_id, user_id, f"expiry-{new_ulid()}"),
        )
        connection.execute(
            """
            INSERT INTO app.pending_confirmations (
                id, home_id, actor_member_id, actor_user_id, actor_role,
                actor_can_look_in, actor_is_person_at_home, elicitation_id, approval_mode, channel,
                langgraph_thread_id, required_approver_ids, changes, batch_hash, expires_at
            ) VALUES (
                %s, %s, %s, %s, 'holder', FALSE, FALSE, %s, 'caller_only', 'app', %s,
                %s, %s, %s, %s
            )
            """,
            (
                confirmation_id,
                home_id,
                member_id,
                user_id,
                f"expiry-{new_ulid()}",
                f"thread-{new_ulid()}",
                [member_id],
                Jsonb([]),
                f"expiry-{new_ulid()}",
                expiry_time,
            ),
        )

    resumed: list[UUID] = []
    try:
        expired_count = sweep_expired_confirmations(
            settings,
            FixedClock(now).now(),
            resume=lambda _settings, confirmation: resumed.append(confirmation.id),
        )
        assert expired_count == 1
        assert resumed == [confirmation_id]
        with connect(database_url) as connection:
            assert connection.execute(
                "SELECT status FROM app.pending_confirmations WHERE id = %s",
                (confirmation_id,),
            ).fetchone() == ("expired",)
            remaining_expiry = connection.execute(
                """SELECT min(expires_at)
                   FROM app.pending_confirmations
                   WHERE status = 'pending' AND expires_at <= %s""",
                (now,),
            ).fetchone()
            job_kinds = connection.execute(
                "SELECT kind FROM app.worker_jobs WHERE payload ->> 'confirmation_id' = %s",
                (str(confirmation_id),),
            ).fetchall()
            assert {row[0] for row in job_kinds} == {"confirmation_resume", "change_expired"}
        assert remaining_expiry is not None
        expected_age = (
            None
            if remaining_expiry[0] is None
            else max(0.0, (datetime.now(UTC) - remaining_expiry[0]).total_seconds())
        )
        measured_age = oldest_expired_pending_age_seconds()
        if expected_age is None:
            assert measured_age is None
        else:
            assert measured_age is not None
            assert abs(measured_age - expected_age) < 0.1
    finally:
        with connect(database_url) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))
