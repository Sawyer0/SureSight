"""Real-Postgres ownership and collision checks for checkpoint threads."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from psycopg import connect

from database_settings import DatabaseSettings
from suresight_core.authz.session_tokens import SessionClaims, SessionIdentityError
from suresight_core.authz.thread_registry import register_verified_session_thread
from suresight_core.jobs.ids import new_ulid


class RegistryHome:
    """Identifiers for an accepted test holder and home."""

    def __init__(self, user_id: UUID, home_id: UUID, member_id: UUID) -> None:
        self.user_id = user_id
        self.home_id = home_id
        self.member_id = member_id


@pytest.fixture
def registry_home() -> Iterator[RegistryHome]:
    dsn = DatabaseSettings.load().database_url
    user_id, home_id, member_id = uuid4(), uuid4(), uuid4()
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, email) VALUES (%s, %s)",
            (user_id, f"{user_id}@thread-registry.test.invalid"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Thread registry test"),
        )
        connection.execute(
            """INSERT INTO app.members
               (id, home_id, user_id, short_ref, display_name, role, invite_status)
               VALUES (%s, %s, %s, %s, 'Registry Holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id, f"m-{uuid4().hex[:8]}"),
        )
    yield RegistryHome(user_id, home_id, member_id)
    with connect(dsn) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _claims(home: RegistryHome, thread_id: str, *, member_id: UUID | None = None) -> SessionClaims:
    return SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(datetime.now(UTC).timestamp()),
        exp=int(datetime.now(UTC).timestamp()) + 120,
        user_id=home.user_id,
        member_id=home.member_id if member_id is None else member_id,
        home_id=home.home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
        thread_id=thread_id,
    )


def test_registry_is_idempotent_for_the_verified_home_member(
    registry_home: RegistryHome,
) -> None:
    dsn, thread_id = DatabaseSettings.load().database_url, f"thread-{uuid4()}"
    claims = _claims(registry_home, thread_id)
    now = datetime.now(UTC)
    with connect(dsn) as connection, connection.transaction():
        register_verified_session_thread(connection, claims, now)
        register_verified_session_thread(connection, claims, now)
    with connect(dsn) as connection:
        row = connection.execute(
            """SELECT home_id, member_id, created_at, last_seen_at
               FROM app.agent_threads WHERE thread_id = %s""",
            (thread_id,),
        ).fetchone()
    assert row == (registry_home.home_id, registry_home.member_id, now, now)


def test_registry_rejects_thread_id_claimed_by_another_home(
    registry_home: RegistryHome,
) -> None:
    dsn, thread_id = DatabaseSettings.load().database_url, f"collision-{uuid4()}"
    second = RegistryHome(uuid4(), uuid4(), uuid4())
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, email) VALUES (%s, %s)",
            (second.user_id, f"{second.user_id}@thread-registry.test.invalid"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (second.home_id, second.user_id, "Second registry test"),
        )
        connection.execute(
            """INSERT INTO app.members
               (id, home_id, user_id, short_ref, display_name, role, invite_status)
               VALUES (%s, %s, %s, %s, 'Registry Holder', 'holder', 'accepted')""",
            (second.member_id, second.home_id, second.user_id, f"m-{uuid4().hex[:8]}"),
        )
    try:
        with connect(dsn) as connection, connection.transaction():
            register_verified_session_thread(connection, _claims(registry_home, thread_id))
        with (
            connect(dsn) as connection,
            connection.transaction(),
            pytest.raises(SessionIdentityError, match="another home or member"),
        ):
            register_verified_session_thread(connection, _claims(second, thread_id))
        with connect(dsn) as connection:
            row = connection.execute(
                "SELECT home_id FROM app.agent_threads WHERE thread_id = %s",
                (thread_id,),
            ).fetchone()
        assert row == (registry_home.home_id,)
    finally:
        with connect(dsn) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (second.home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (second.user_id,))
