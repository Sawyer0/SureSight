"""Caller-only MCP changes cannot modify another member's alert preferences."""

from __future__ import annotations

from typing import cast
from uuid import uuid4

from psycopg import Connection
from services.mcp.change_tool import (
    _validate_holder_owned_targets,  # pyright: ignore[reportPrivateUsage]  # Focused ownership-boundary test.
)

from suresight_core.changes.contracts import validate_change_batch


class _Result:
    def __init__(self, member_id: object) -> None:
        self.member_id = member_id

    def fetchone(self) -> tuple[object, ...] | None:
        return None if self.member_id is None else (self.member_id,)


class _Connection:
    def __init__(self, member_id: object) -> None:
        self.member_id = member_id
        self.params: object = None

    def execute(self, _query: str, params: object) -> _Result:
        self.params = params
        return _Result(self.member_id)


def test_alert_preference_target_is_bound_to_verified_holder_membership() -> None:
    home_id, member_id = uuid4(), uuid4()
    changes = validate_change_batch(
        "holder",
        [{"type": "set_alert_preferences", "params": {"member_id": "m-1", "channels": ["push"]}}],
    )
    connection = _Connection(member_id)
    assert (
        _validate_holder_owned_targets(
            cast(Connection[tuple[object, ...]], connection), home_id, changes, member_id
        )
        is None
    )
    assert connection.params == (home_id, "m-1")

    other_member = _Connection(uuid4())
    assert (
        _validate_holder_owned_targets(
            cast(Connection[tuple[object, ...]], other_member), home_id, changes, member_id
        )
        == "The account holder can change only their own alert preferences"
    )
