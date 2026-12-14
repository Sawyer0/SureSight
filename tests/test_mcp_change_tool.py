"""Caller-only MCP changes cannot modify another member's alert preferences."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp import change_tool
from services.mcp.change_tool import (
    _change_review_required,  # pyright: ignore[reportPrivateUsage]  # Test the verified preference read.
    _persist_change,  # pyright: ignore[reportPrivateUsage]  # Verify routing with review disabled.
    _validate_holder_owned_targets,  # pyright: ignore[reportPrivateUsage]  # Focused ownership-boundary test.
)

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.contracts import canonical_batch_hash, validate_change_batch
from suresight_core.jobs.ids import new_ulid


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

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()


class _Pool:
    def __init__(self, connection: _Connection) -> None:
        self._connection = connection

    def connection(self) -> _Connection:
        return self._connection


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


def test_change_tool_reads_review_setting_for_verified_user() -> None:
    user_id = uuid4()
    claims = SessionClaims(
        iss="test",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=1,
        exp=120,
        user_id=user_id,
        member_id=uuid4(),
        home_id=uuid4(),
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
        thread_id="verified-thread",
    )
    connection = _Connection(False)

    assert (
        _change_review_required(cast(Connection[tuple[object, ...]], connection), claims) is False
    )
    assert connection.params == (user_id,)


def test_change_tool_applies_allowlisted_camera_settings_without_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, member_id, home_id = uuid4(), uuid4(), uuid4()
    claims = SessionClaims(
        iss="test",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=1,
        exp=120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=True,
        channel="app",
        thread_id="verified-thread",
    )
    raw_changes: list[dict[str, object]] = [
        {
            "type": "set_camera_virtual_sensors",
            "params": {"device_id": "cam-1", "package_watch_enabled": True},
        }
    ]
    validated = validate_change_batch("holder", raw_changes)
    connection = _Connection(False)
    captured: dict[str, object] = {}

    def find_pending(*_args: object) -> None:
        return None

    def apply_inline(*args: object) -> dict[str, str]:
        captured["args"] = args
        return {"status": "APPLIED"}

    monkeypatch.setattr(change_tool, "find_pending_confirmation", find_pending)
    monkeypatch.setattr(change_tool, "_create_and_apply", apply_inline)

    result = _persist_change(  # pyright: ignore[reportPrivateUsage]  # Exercise the routing boundary.
        cast(ConnectionPool[Connection[tuple[object, ...]]], _Pool(connection)),
        claims,
        member_id,
        raw_changes,
        validated,
        canonical_batch_hash(validated),
        datetime(2026, 12, 1, tzinfo=UTC),
        "https://suresight.example",
        "production",
        False,
    )

    assert result == {"status": "APPLIED"}
    assert "args" in captured
