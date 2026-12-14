"""Caller-only approval policy for account-holder camera settings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmation_policy import (
    validate_creation_request,
    verify_current_members,
)
from suresight_core.changes.confirmation_types import ConfirmationError
from suresight_core.changes.contracts import validate_change_batch
from suresight_core.jobs.ids import new_ulid


class _QueryResult:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _MembershipConnection:
    def __init__(self, rows: list[tuple[object, ...]], actor: tuple[object, ...]) -> None:
        self.rows = rows
        self.actor = actor

    def execute(self, query: str, params: object) -> _QueryResult:
        if "SELECT id, user_id, role, is_person_at_home FROM app.members" in query:
            return _QueryResult(self.rows)
        if "SELECT user_id, role, can_look_in, is_person_at_home FROM app.members" in query:
            return _QueryResult([self.actor])
        raise AssertionError("Unexpected query in holder confirmation test")


def _claims(member_id: UUID, user_id: UUID, home_id: UUID) -> SessionClaims:
    return SessionClaims(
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


def test_holder_approves_their_own_camera_setting_after_review() -> None:
    """Only the verified account holder is recorded as the required approver."""
    home_id, member_id, user_id = uuid4(), uuid4(), uuid4()
    claims = _claims(member_id, user_id, home_id)
    changes = validate_change_batch(
        "holder",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {"device_id": "cam-1", "is_solar": True},
            }
        ],
    )
    result = validate_creation_request(
        claims,
        changes,
        "caller_only",
        "app",
        (member_id,),
        "verified-thread",
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert result == (home_id, member_id, user_id, (member_id,))


def test_camera_settings_reject_multi_party_and_other_member_approvers() -> None:
    """The one-role workflow cannot substitute an unavailable second approver."""
    home_id, member_id, user_id = uuid4(), uuid4(), uuid4()
    claims = _claims(member_id, user_id, home_id)
    changes = validate_change_batch(
        "holder",
        [{"type": "set_camera_checks", "params": {"device_id": "cam-1", "enabled": True}}],
    )
    with pytest.raises(ValueError, match="verified caller as approver"):
        validate_creation_request(
            claims,
            changes,
            "multi_party",
            "app",
            (uuid4(),),
            "verified-thread",
            datetime(2026, 1, 1, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="only the verified caller"):
        validate_creation_request(
            claims,
            changes,
            "caller_only",
            "app",
            (uuid4(),),
            "verified-thread",
            datetime(2026, 1, 1, tzinfo=UTC),
        )


def test_confirmation_creation_rechecks_the_holder_membership() -> None:
    """Creation locks and rechecks the accepted holder matching the signed session."""
    home_id, member_id, user_id = uuid4(), uuid4(), uuid4()
    claims = _claims(member_id, user_id, home_id)
    changes = validate_change_batch(
        "holder",
        [{"type": "set_camera_checks", "params": {"device_id": "cam-1", "enabled": True}}],
    )
    connection = _MembershipConnection(
        [(member_id, user_id, "holder", False)],
        (user_id, "holder", True, False),
    )
    verify_current_members(
        cast(Connection[tuple[object, ...]], connection),
        claims,
        (member_id,),
        changes,
    )

    changed_actor = _MembershipConnection(
        [(member_id, user_id, "holder", False)],
        (user_id, "holder", False, False),
    )
    with pytest.raises(ConfirmationError, match="verified caller role has changed"):
        verify_current_members(
            cast(Connection[tuple[object, ...]], changed_actor), claims, (member_id,), changes
        )
