"""Shared real-Postgres fixture for worker integration tests."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from types import FunctionType
from typing import Protocol, cast
from uuid import UUID, uuid4

import pytest
from psycopg import connect

from database_settings import DatabaseSettings
from ring_sandbox import RingSandboxState, RingVerificationTag, references_ring_behavior
from support_keys import SureSightTestKeys
from suresight_core.checkins.consent import record_person_at_home_consent

pytest_plugins = ("db_cloning",)


class _RingBehaviorMarker(Protocol):
    kwargs: Mapping[str, object]


class _RingBehaviorTestNode(Protocol):
    path: object
    nodeid: str
    obj: object

    def get_closest_marker(self, name: str) -> _RingBehaviorMarker | None: ...


class _RingBehaviorFixtureRequest(Protocol):
    node: _RingBehaviorTestNode


@pytest.fixture(autouse=True)
def ring_behavior_evidence(
    request: _RingBehaviorFixtureRequest,
) -> Iterator[RingSandboxState | None]:
    """Require tests that reference Ring/WHEP behavior to register evidence."""
    node = request.node
    marker = node.get_closest_marker("ring_behavior")
    uses_ring_behavior = references_ring_behavior(cast(FunctionType, node.obj))
    if marker is None and not uses_ring_behavior:
        yield None
        return

    if marker is None:
        pytest.fail(f"Ring behavior test {node.nodeid} has no evidence tag")
    raw_tag = marker.kwargs.get("tag")
    try:
        tag = RingVerificationTag(raw_tag)
    except (TypeError, ValueError):
        pytest.fail(f"Ring behavior test {node.nodeid} has an invalid evidence tag")
    test_function = node.obj
    description = getattr(test_function, "__doc__", None)
    if not isinstance(description, str) or not description.strip():
        pytest.fail(f"Ring behavior test {node.nodeid} needs a behavior description")

    state = RingSandboxState()
    state.declare_behavior(node.nodeid)
    state.tag_behavior(node.nodeid, tag, description.strip())
    yield state
    state.check()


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
                       role, is_person_at_home, invite_status, escalation_rank)
               VALUES (%s, %s, %s, %s, 'Holder', 'holder', FALSE, 'accepted', 1),
                      (%s, %s, %s, %s, 'Resident', 'circle_member', TRUE, 'accepted', NULL)""",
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
