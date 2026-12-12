"""OpenSpec household-role-permissions: resident emergency close access."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

from suresight_core.emergencies.actions import apply_emergency_action


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _EmergencyConnection:
    def __init__(self, user_id: UUID, role: str, is_person_at_home: bool = True) -> None:
        self.user_id = user_id
        self.role = role
        self.is_person_at_home = is_person_at_home
        self.statements: list[str] = []

    def execute(self, statement: str, _parameters: object = None) -> _Cursor:
        self.statements.append(statement)
        if "SELECT user_id, role, is_person_at_home FROM app.members" in statement:
            return _Cursor((self.user_id, self.role, self.is_person_at_home))
        if "UPDATE app.emergencies SET status = 'resolved'" in statement or (
            "UPDATE app.emergencies SET status = 'claimed'" in statement
        ):
            return _Cursor((uuid4(),))
        raise AssertionError(f"Unexpected emergency SQL: {statement}")


@pytest.mark.parametrize("role", ["holder", "manager", "circle_member"])
def test_accepted_access_level_can_close_an_open_or_claimed_emergency(role: str) -> None:
    """An accepted member with the resident flag can resolve open and claimed emergencies."""
    home_id, emergency_id, member_id, user_id = (uuid4() for _ in range(4))
    connection = _EmergencyConnection(user_id, role)

    resolved_id = apply_emergency_action(
        cast(Connection[tuple[object, ...]], connection),
        action="close",
        home_id=home_id,
        emergency_id=emergency_id,
        member_id=member_id,
        user_id=user_id,
        member_role=role,
        member_is_person_at_home=True,
        reason=None,
        now=datetime(2026, 12, 11, tzinfo=UTC),
    )

    assert resolved_id == emergency_id
    close_statement = next(
        statement for statement in connection.statements if "status = 'resolved'" in statement
    )
    assert "status IN ('open', 'claimed')" in close_statement
    assert "resolved_by_user_id = %s" in close_statement
    assert "resolved_by_role = %s" in close_statement
    assert "resolved_by_is_person_at_home = %s" in close_statement


@pytest.mark.parametrize("is_person_at_home", [False, True])
def test_resident_flag_does_not_change_circle_member_claim_authority(
    is_person_at_home: bool,
) -> None:
    """The resident flag does not change a circle member's emergency claim authority."""
    home_id, emergency_id, member_id, user_id = (uuid4() for _ in range(4))
    connection = _EmergencyConnection(user_id, "circle_member", is_person_at_home)
    assert (
        apply_emergency_action(
            cast(Connection[tuple[object, ...]], connection),
            action="claim",
            home_id=home_id,
            emergency_id=emergency_id,
            member_id=member_id,
            user_id=user_id,
            member_role="circle_member",
            member_is_person_at_home=is_person_at_home,
            reason=None,
            now=datetime(2026, 12, 11, tzinfo=UTC),
        )
        == emergency_id
    )
