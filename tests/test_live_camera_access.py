"""Holder-only membership and consent checks for live-camera tickets."""

from __future__ import annotations

from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection

from suresight_core.authz.live_camera_access import live_camera_access_error
from suresight_core.authz.session_tokens import MemberAccessRole


class _Result:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row

    def fetchone(self) -> tuple[object, ...]:
        return self.row


class _Connection:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row
        self.query = ""

    def execute(self, query: str, _params: tuple[object, ...]) -> _Result:
        self.query = query
        return _Result(self.row)


@pytest.mark.parametrize(
    ("access_role", "ticket_resident", "look_in", "database_resident", "expected"),
    [
        ("holder", False, False, False, None),
        ("holder", True, False, True, None),
        ("holder", False, True, True, "LIVE_VIEW_UNAUTHORIZED"),
    ],
)
def test_live_camera_access_combines_access_level_and_resident_flag(
    access_role: MemberAccessRole,
    ticket_resident: bool,
    look_in: bool,
    database_resident: bool,
    expected: str | None,
) -> None:
    """OpenSpec household-role-permissions: a stale flag fails closed at live-view use."""
    connection = _Connection((access_role, look_in, database_resident, "active", True, True))
    result = live_camera_access_error(
        cast(Connection[tuple[object, ...]], connection),
        uuid4(),
        uuid4(),
        uuid4(),
        access_role,
        ticket_resident,
        app_env="test",
        staging_override=False,
    )
    assert result == expected
    if access_role == "holder":
        assert "resident.is_person_at_home IS TRUE" in connection.query
    else:
        assert connection.query == ""


@pytest.mark.parametrize("access_role", ["manager", "circle_member"])
def test_live_camera_access_rejects_legacy_roles_before_query(access_role: str) -> None:
    connection = _Connection(("holder", True, True, "active", True, True))
    result = live_camera_access_error(
        cast(Connection[tuple[object, ...]], connection),
        uuid4(),
        uuid4(),
        uuid4(),
        access_role,
        True,
        app_env="test",
        staging_override=False,
    )
    assert result == "LIVE_VIEW_UNAUTHORIZED"
    assert connection.query == ""
