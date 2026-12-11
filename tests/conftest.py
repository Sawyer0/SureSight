"""Shared real-Postgres fixture for worker integration tests."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from psycopg import connect

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.checkins.consent import record_person_at_home_consent

pytest_plugins = ("db_cloning",)


@pytest.fixture(scope="session")
def suresight_test_keys() -> SureSightTestKeys:
    """Provide purpose-separated keys derived from a fresh in-memory seed."""
    import secrets

    return SureSightTestKeys(secrets.token_bytes(32))


@pytest.fixture
def camera_consented_home() -> Iterator[tuple[UUID, UUID, UUID]]:
    holder_user, resident_user, home_id, holder_id, resident_id = (uuid4() for _ in range(5))
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id) VALUES (%s), (%s)", (holder_user, resident_user)
        )
        connection.execute(
            """INSERT INTO app.homes (id, holder_user_id, name, timezone, checkin_days,
                       checkin_time_local)
               VALUES (%s, %s, 'Camera worker test', 'UTC',
                       ARRAY[1,2,3,4,5,6,7], TIME '09:00')""",
            (home_id, holder_user),
        )
        connection.execute(
            """INSERT INTO app.members (id, home_id, user_id, short_ref, display_name,
                       role, invite_status, escalation_rank)
               VALUES (%s, %s, %s, %s, 'Holder', 'holder', 'accepted', 1),
                      (%s, %s, %s, %s, 'Resident', 'person_at_home', 'accepted', NULL)""",
            (
                holder_id,
                home_id,
                holder_user,
                f"holder-{holder_id}",
                resident_id,
                home_id,
                resident_user,
                f"resident-{resident_id}",
            ),
        )
        record_person_at_home_consent(
            connection,
            home_id=home_id,
            member_id=resident_id,
            user_id=resident_user,
            purpose="check_ins",
            accepted=True,
            channel="app",
            consent_text_version="check-ins-v1",
            now=now,
        )
    yield home_id, holder_user, resident_user
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute(
            "DELETE FROM app.users WHERE id IN (%s, %s)", (holder_user, resident_user)
        )
