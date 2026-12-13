"""Read-view integration coverage against the production PostgreSQL schema."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent
from psycopg import Connection, connect
from psycopg.conninfo import make_conninfo
from psycopg_pool import ConnectionPool
from services.mcp.home_read_tool import read_home
from services.mcp.home_read_views import render_view
from services.mcp.tool_schema import home_views_for_role, input_schema_for

from database_settings import DatabaseSettings
from suresight_core.authz.session_tokens import SessionClaims, SessionRole
from suresight_core.db.pools import create_read_pool
from suresight_core.jobs.ids import new_ulid


@dataclass(frozen=True)
class HomeReadFixture:
    """Identifiers and read-only pool for one isolated persisted home."""

    pool: ConnectionPool[Connection[dict[str, object]]]
    claims: SessionClaims
    home_id: UUID
    camera_ref: str


@pytest.fixture
def home_read_fixture() -> Iterator[HomeReadFixture]:
    """Create disposable rows and read them using the `suresight_ro` role."""
    dsn = DatabaseSettings.load().database_url
    holder_user_id, user_id, home_id, holder_member_id, member_id, device_id = (
        uuid4() for _ in range(6)
    )
    camera_ref = f"cam-{uuid4().hex[:8]}"
    member_ref = f"m-{uuid4().hex[:8]}"
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s), (%s, %s)",
            (holder_user_id, "Home owner", user_id, "Home read test"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, holder_user_id, "Home read fixture"),
        )
        connection.execute(
            "INSERT INTO app.members (id, home_id, user_id, short_ref, display_name, role, "
            "invite_status) VALUES (%s, %s, %s, %s, 'Home owner', 'holder', 'accepted'), "
            "(%s, %s, %s, %s, %s, 'manager', 'accepted')",
            (
                holder_member_id,
                home_id,
                holder_user_id,
                f"holder-{uuid4().hex[:8]}",
                member_id,
                home_id,
                user_id,
                member_ref,
                "Home read member",
            ),
        )
        connection.execute(
            "INSERT INTO app.devices (id, home_id, ring_device_id, short_ref, name) "
            "VALUES (%s, %s, %s, %s, %s)",
            (device_id, home_id, f"ring-{device_id}", camera_ref, "Front door"),
        )
        connection.execute(
            "INSERT INTO app.check_ins (id, home_id, short_ref, kind, scheduled_for, status) "
            "VALUES (%s, %s, %s, 'daily', %s, 'confirmed')",
            (uuid4(), home_id, f"ci-{uuid4().hex[:8]}", datetime.now(UTC)),
        )
        connection.execute(
            "INSERT INTO app.emergencies (id, home_id, short_ref, reason, status) "
            "VALUES (%s, %s, %s, 'check_in_help', 'resolved')",
            (uuid4(), home_id, f"em-{uuid4().hex[:8]}"),
        )
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(datetime.now(UTC).timestamp()),
        exp=int(datetime.now(UTC).timestamp()) + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="manager",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
    )
    read_pool = create_read_pool(make_conninfo(dsn, user="suresight_ro"), min_size=1, max_size=1)
    typed_pool = cast(ConnectionPool[Connection[dict[str, object]]], read_pool)
    yield HomeReadFixture(typed_pool, claims, home_id, camera_ref)
    read_pool.close()
    with connect(dsn, autocommit=True) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id IN (%s, %s)", (holder_user_id, user_id))


@pytest.mark.parametrize(
    ("view", "detail", "expected"),
    [
        ("overview", "brief", "Front door"),
        ("settings", "brief", "away until"),
        ("setup", "brief", "ring_link: needs setup"),
        ("changes", "brief", "no changes entries found"),
        ("events", "brief", "no events entries found"),
    ],
)
def test_home_read_views_query_migrated_columns(
    home_read_fixture: HomeReadFixture,
    view: str,
    detail: str,
    expected: str,
) -> None:
    """V1 home views run against current migrations and omit cut workflows."""
    result = read_home(
        home_read_fixture.pool,
        home_read_fixture.claims,
        home_read_fixture.home_id,
        view,
        None,
        10,
        None,
        detail,
    )
    assert not result.is_error
    assert expected in _result_text(result)
    if view == "events":
        assert "check_in_help" not in _result_text(result)
        assert "emergency" not in _result_text(result)


def test_home_read_full_detail_includes_camera_fields(home_read_fixture: HomeReadFixture) -> None:
    """The full overview returns migrated power and encryption metadata."""
    result = read_home(
        home_read_fixture.pool,
        home_read_fixture.claims,
        home_read_fixture.home_id,
        "overview",
        None,
        10,
        None,
        "full",
    )
    assert "Power: battery; encryption: none" in _result_text(result)


def test_home_read_events_includes_sensor_transitions_without_provider_identifiers(
    home_read_fixture: HomeReadFixture,
) -> None:
    """OpenSpec: home-activity-timeline / Read bounded activity across cameras and sensors."""
    sensor_id = uuid4()
    transition_id = uuid4()
    occurred_at = datetime.now(UTC) + timedelta(days=2)
    earlier_transition_id = uuid4()
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "INSERT INTO app.alexa_virtual_sensors (id, home_id, device_id, sensor_kind, "
            "endpoint_id, friendly_name, current_state, last_changed_at) "
            "VALUES (%s, %s, (SELECT id FROM app.devices WHERE home_id = %s LIMIT 1), "
            "'camera_watching', %s, 'Front door watching', 'NOT_DETECTED', %s)",
            (
                sensor_id,
                home_read_fixture.home_id,
                home_read_fixture.home_id,
                f"suresight-{sensor_id}",
                occurred_at,
            ),
        )
        connection.execute(
            "INSERT INTO app.alexa_virtual_sensor_transitions "
            "(id, home_id, sensor_id, from_state, to_state, occurred_at) "
            "VALUES (%s, %s, %s, 'DETECTED', 'NOT_DETECTED', %s)",
            (transition_id, home_read_fixture.home_id, sensor_id, occurred_at),
        )
        connection.execute(
            "INSERT INTO app.alexa_virtual_sensor_transitions "
            "(id, home_id, sensor_id, from_state, to_state, occurred_at) "
            "VALUES (%s, %s, %s, 'NOT_DETECTED', 'DETECTED', %s)",
            (
                earlier_transition_id,
                home_read_fixture.home_id,
                sensor_id,
                occurred_at - timedelta(days=1),
            ),
        )

    result = read_home(
        home_read_fixture.pool,
        home_read_fixture.claims,
        home_read_fixture.home_id,
        "events",
        None,
        1,
        None,
        "brief",
    )
    rendered = _result_text(result)
    assert not result.is_error
    assert f"Sensor {home_read_fixture.camera_ref} (camera_watching)" in rendered
    assert "DETECTED -> NOT_DETECTED" in rendered
    assert str(transition_id) not in rendered
    assert "suresight-" not in rendered
    cursor_line = next(line for line in rendered.splitlines() if line.startswith("next_cursor: "))
    next_page = read_home(
        home_read_fixture.pool,
        home_read_fixture.claims,
        home_read_fixture.home_id,
        "events",
        None,
        1,
        cursor_line.removeprefix("next_cursor: "),
        "brief",
    )
    assert "NOT_DETECTED -> DETECTED" in _result_text(next_page)


def test_home_read_renders_camera_jobs_without_claiming_visual_findings() -> None:
    """OpenSpec: home-activity-timeline / Keep visual inspection separate from timeline facts."""
    at = datetime(2026, 12, 12, tzinfo=UTC)
    rendered = render_view(
        "Home",
        "events",
        {},
        [
            {
                "event_ref": "cam-front",
                "event_type": "motion",
                "event_subtype": "human",
                "source_type": "ring_event",
                "status": "reported",
                "occurred_at": at,
                "page_id": "ring:one",
            },
            {
                "event_ref": "cam-front",
                "event_type": "camera_watching",
                "event_subtype": None,
                "source_type": "sensor_transition",
                "status": "DETECTED -> NOT_DETECTED",
                "occurred_at": at,
                "page_id": "sensor:one",
            },
            {
                "event_ref": "job-one",
                "event_type": "camera_look",
                "event_subtype": None,
                "source_type": "camera_job",
                "status": "completed",
                "occurred_at": at,
                "page_id": "job:one",
            },
        ],
        "brief",
        None,
    )

    assert "Ring reported motion subtype human" in rendered
    assert "Sensor cam-front (camera_watching) changed DETECTED -> NOT_DETECTED" in rendered
    assert "Camera job camera_look (completed) recorded" in rendered
    assert "Visual check camera_look" not in rendered


@pytest.mark.parametrize(
    ("role", "is_person_at_home", "expected_views"),
    [
        ("holder", False, ["changes", "events", "overview", "settings", "setup"]),
        ("manager", False, ["changes", "events", "overview", "settings", "setup"]),
        ("holder", True, ["changes", "events", "overview", "settings", "setup"]),
        ("manager", True, ["changes", "events", "overview", "settings", "setup"]),
        ("circle_member", False, ["events", "overview"]),
        ("circle_member", True, ["events", "overview", "setup"]),
        ("system_agent", False, ["changes", "events", "overview", "settings", "setup"]),
    ],
)
def test_home_read_acl_matches_published_tool_schema(
    role: SessionRole, is_person_at_home: bool, expected_views: list[str]
) -> None:
    """Runtime authorization uses the same view set the MCP schema advertises."""
    assert list(home_views_for_role(role, is_person_at_home)) == expected_views
    schema = input_schema_for("home_read", role, is_person_at_home)
    properties = cast(dict[str, object], schema["properties"])
    view_schema = cast(dict[str, object], properties["view"])
    assert isinstance(view_schema, dict)
    assert view_schema["enum"] == expected_views


def _result_text(result: ToolResult) -> str:
    """Extract plain text from FastMCP's normalized tool result content."""
    content = result.content
    if isinstance(content, str):
        return content
    return "\n".join(block.text for block in content if isinstance(block, TextContent))
