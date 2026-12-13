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
    holder_user, home_id, holder_id = (uuid4() for _ in range(3))
    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (holder_user,))
        connection.execute(
            """INSERT INTO app.homes (id, holder_user_id, name, timezone)
               VALUES (%s, %s, 'Camera worker test', 'UTC')""",
            (home_id, holder_user),
        )
        connection.execute(
            """INSERT INTO app.members (id, home_id, user_id, short_ref, display_name,
                       role, is_person_at_home, invite_status)
               VALUES (%s, %s, %s, %s, 'Holder', 'holder', TRUE, 'accepted')""",
            (
                holder_id,
                home_id,
                holder_user,
                f"holder-{holder_id}",
            ),
        )
        record_person_at_home_consent(
            connection,
            home_id=home_id,
            member_id=holder_id,
            user_id=holder_user,
            purpose="look_in",
            accepted=True,
            channel="app",
            consent_text_version="camera-look-in-v1",
            now=now,
        )
    yield home_id, holder_user, holder_user
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (holder_user,))
