"""OpenSpec household-role-permissions: resident emergency close access."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

from suresight_core.emergencies.actions import apply_emergency_action
from suresight_core.emergencies.errors import EmergencyError


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _EmergencyConnection:
    def __init__(self, user_id: UUID, role: str) -> None:
        self.user_id = user_id
        self.role = role
        self.statements: list[str] = []

    def execute(self, statement: str, _parameters: object = None) -> _Cursor:
        self.statements.append(statement)
        if "SELECT user_id, role, is_person_at_home FROM app.members" in statement:
            return _Cursor((self.user_id, self.role, True))
        if "UPDATE app.emergencies SET status = 'resolved'" in statement:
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


def test_person_at_home_is_not_an_access_level_that_grants_emergency_claim() -> None:
    """The resident flag does not replace the access-level claim authorization."""
    home_id, emergency_id, member_id, user_id = (uuid4() for _ in range(4))
    connection = _EmergencyConnection(user_id, "person_at_home")

    with pytest.raises(EmergencyError, match="Only a circle member"):
        apply_emergency_action(
            cast(Connection[tuple[object, ...]], connection),
            action="claim",
            home_id=home_id,
            emergency_id=emergency_id,
            member_id=member_id,
            user_id=user_id,
            member_role="person_at_home",
            member_is_person_at_home=True,
            reason=None,
            now=datetime(2026, 12, 11, tzinfo=UTC),
        )

    assert connection.statements == []
