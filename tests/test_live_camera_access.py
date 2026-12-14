"""Holder-only membership and consent checks for live-camera tickets."""

from __future__ import annotations

from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection

from suresight_core.authz.live_camera_access import live_camera_access_error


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


@pytest.mark.parametrize("look_in", [True, False])
def test_live_camera_access_uses_holder_consent_without_presence_state(look_in: bool) -> None:
    connection = _Connection(("holder", "active", True, look_in))
    result = live_camera_access_error(
        cast(Connection[tuple[object, ...]], connection),
        uuid4(),
        uuid4(),
        uuid4(),
        "holder",
        app_env="test",
        staging_override=False,
    )
    assert result == (None if look_in else "CONSENT_REQUIRED")
    assert "is_person_at_home" not in connection.query


@pytest.mark.parametrize("access_role", ["manager", "circle_member"])
def test_live_camera_access_rejects_legacy_roles_before_query(access_role: str) -> None:
    connection = _Connection(("holder", "active", True, True))
    result = live_camera_access_error(
        cast(Connection[tuple[object, ...]], connection),
        uuid4(),
        uuid4(),
        uuid4(),
        access_role,
        app_env="test",
        staging_override=False,
    )
    assert result == "LIVE_VIEW_UNAUTHORIZED"
    assert connection.query == ""
