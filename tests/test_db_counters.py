"""Concurrent real-Postgres tests for atomic references and usage counters."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from psycopg import connect
from services.mcp.camera_tool_access import consume_camera_check

from database_settings import DatabaseSettings
from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.db.pools import create_runtime_pool
from suresight_core.db.refs import allocate_short_ref
from suresight_core.db.usage_counters import increment_usage_counter
from suresight_core.jobs.ids import new_ulid


@dataclass(frozen=True)
class CounterHome:
    """Database identifiers needed by counter integration tests."""

    home_id: UUID
    member_id: UUID


@pytest.fixture
def counter_home() -> Iterator[CounterHome]:
    """Create an isolated home and accepted holder for counter tests."""
    dsn = DatabaseSettings.load().database_url
    user_id = uuid4()
    home_id = uuid4()
    member_id = uuid4()
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s)",
            (user_id, "Counter test"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Counter test home"),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status
            )
            VALUES (%s, %s, %s, %s, %s, 'holder', 'accepted')
            """,
            (member_id, home_id, user_id, f"m-{uuid4().hex[:8]}", "Counter test"),
        )

    yield CounterHome(home_id=home_id, member_id=member_id)

    with connect(dsn) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def test_parallel_short_reference_allocations_are_sequential(counter_home: CounterHome) -> None:
    """Concurrent allocations for one home produce unique sequential refs."""
    dsn = DatabaseSettings.load().database_url
    allocation_count = 32
    pool = create_runtime_pool(dsn, min_size=8, max_size=8)
    try:

        def allocate_reference(_: int) -> str:
            with pool.connection() as connection:
                return allocate_short_ref(connection, counter_home.home_id, "member")

        with ThreadPoolExecutor(max_workers=8) as executor:
            references = list(executor.map(allocate_reference, range(allocation_count)))
    finally:
        pool.close()

    assert sorted(references, key=lambda reference: int(reference.partition("-")[2])) == [
        f"m-{value}" for value in range(1, allocation_count + 1)
    ]


def test_parallel_usage_increments_are_exact(counter_home: CounterHome) -> None:
    """Concurrent increments return every count once and persist the total."""
    dsn = DatabaseSettings.load().database_url
    increment_count = 64
    window_start = datetime(2026, 12, 8, tzinfo=UTC)
    pool = create_runtime_pool(dsn, min_size=8, max_size=8)
    try:

        def increment(_: int) -> int:
            with pool.connection() as connection:
                return increment_usage_counter(
                    connection,
                    counter_home.home_id,
                    counter_home.member_id,
                    "camera_check",
                    window_start,
                )

        with ThreadPoolExecutor(max_workers=8) as executor:
            counts = list(executor.map(increment, range(increment_count)))
    finally:
        pool.close()

    assert sorted(counts) == list(range(1, increment_count + 1))
    with connect(dsn) as connection:
        row = connection.execute(
            """
            SELECT count FROM app.usage_counters
            WHERE home_id = %s AND member_id = %s AND kind = 'camera_check'
              AND window_start = %s
            """,
            (counter_home.home_id, counter_home.member_id, window_start),
        ).fetchone()
    assert row == (increment_count,)


def test_parallel_camera_checks_never_exceed_three_per_utc_hour(
    counter_home: CounterHome,
) -> None:
    """Concurrent camera checks reserve exactly three member/hour allowances."""
    dsn = DatabaseSettings.load().database_url
    now = datetime(2026, 12, 8, 14, 37, tzinfo=UTC)
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(now.timestamp()),
        exp=int(now.timestamp()) + 60,
        user_id=uuid4(),
        member_id=counter_home.member_id,
        home_id=counter_home.home_id,
        role="holder",
        can_look_in=False,
        is_person_at_home=False,
        channel="app",
        request_id=new_ulid(),
    )
    pool = create_runtime_pool(dsn, min_size=8, max_size=8)
    try:

        def consume(_: int) -> bool:
            with pool.connection() as connection:
                return consume_camera_check(connection, claims, now)

        with ThreadPoolExecutor(max_workers=8) as executor:
            decisions = list(executor.map(consume, range(8)))
    finally:
        pool.close()

    assert sum(decisions) == 3
    with connect(dsn) as connection:
        row = connection.execute(
            """SELECT count FROM app.usage_counters
               WHERE home_id = %s AND member_id = %s AND kind = 'camera_check'
                 AND window_start = %s""",
            (
                counter_home.home_id,
                counter_home.member_id,
                now.replace(minute=0, second=0, microsecond=0),
            ),
        ).fetchone()
    assert row == (3,)
