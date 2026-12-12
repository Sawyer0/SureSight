"""Approval boundaries for camera virtual-sensor configuration."""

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
        raise AssertionError("Unexpected query in camera settings approval test")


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
    )


def test_camera_settings_require_a_distinct_multi_party_approver() -> None:
    """OpenSpec task 4.2 excludes the requester from package/crop/solar approvers."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    home_id = uuid4()
    actor_id = uuid4()
    actor = _claims(actor_id, uuid4(), home_id)
    changes = validate_change_batch(
        "holder",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {"device_id": "cam-1", "is_solar": True},
            }
        ],
    )
    approver_id = uuid4()
    assert validate_creation_request(
        actor, changes, "multi_party", "app", (approver_id,), None, now
    )[-1] == (approver_id,)

    with pytest.raises(ValueError, match="different accepted member"):
        validate_creation_request(actor, changes, "multi_party", "app", (actor_id,), None, now)
    with pytest.raises(ValueError, match="different accepted member"):
        validate_creation_request(actor, changes, "caller_only", "app", (actor_id,), None, now)


def test_event_visual_settings_require_an_independent_approver() -> None:
    """OpenSpec task 3.1 requires another holder or manager to approve event checks."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    home_id = uuid4()
    actor_id = uuid4()
    actor = _claims(actor_id, uuid4(), home_id)
    changes = validate_change_batch(
        "holder",
        [
            {
                "type": "set_camera_event_checks",
                "params": {
                    "device_id": "cam-1",
                    "human_event_check_enabled": True,
                    "human_event_check_notify": ["m-2"],
                },
            }
        ],
    )
    approver_id = uuid4()
    assert validate_creation_request(
        actor, changes, "multi_party", "app", (approver_id,), None, now
    )[-1] == (approver_id,)
    with pytest.raises(ValueError, match="different accepted member"):
        validate_creation_request(actor, changes, "multi_party", "app", (actor_id,), None, now)


def test_resident_can_create_personal_camera_preferences() -> None:
    """OpenSpec task 6.1 lets a flagged resident directly set personal camera preferences."""
    changes = validate_change_batch(
        "circle_member",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {"device_id": "cam-1", "is_solar": True},
            }
        ],
        is_person_at_home=True,
    )
    assert changes[0].kind == "set_camera_virtual_sensors"


def test_camera_settings_approver_must_remain_an_accepted_holder_or_manager() -> None:
    """OpenSpec task 4.2 rechecks distinct approver role at confirmation creation."""
    home_id = uuid4()
    actor_id = uuid4()
    user_id = uuid4()
    approver_id = uuid4()
    claims = _claims(actor_id, user_id, home_id)
    changes = validate_change_batch(
        "holder",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {"device_id": "cam-1", "is_solar": True},
            }
        ],
    )
    connection = _MembershipConnection(
        [
            (actor_id, user_id, "holder", False),
            (approver_id, uuid4(), "circle_member", False),
        ],
        (user_id, "holder", True, False),
    )
    with pytest.raises(ConfirmationError, match="holder or manager"):
        verify_current_members(
            cast(Connection[tuple[object, ...]], connection),
            claims,
            (approver_id,),
            changes,
        )


def test_camera_settings_reject_same_user_approver_across_member_ids() -> None:
    """OpenSpec task 3.4 rejects independent approvals by the requester's user."""
    home_id, actor_id, user_id, approver_id = (uuid4() for _ in range(4))
    claims = _claims(actor_id, user_id, home_id)
    changes = validate_change_batch(
        "holder",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {"device_id": "cam-1", "is_solar": True},
            }
        ],
    )
    connection = _MembershipConnection(
        [
            (actor_id, user_id, "holder", False),
            (approver_id, user_id, "manager", False),
        ],
        (user_id, "holder", True, False),
    )
    with pytest.raises(ConfirmationError, match="different verified user"):
        verify_current_members(
            cast(Connection[tuple[object, ...]], connection),
            claims,
            (approver_id,),
            changes,
        )


def test_person_at_home_assignment_needs_a_different_holder_manager_approval() -> None:
    """OpenSpec requires an independent holder or manager for resident assignment."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    home_id, actor_id, user_id, approver_id = (uuid4() for _ in range(4))
    actor = _claims(actor_id, user_id, home_id).model_copy(
        update={"role": "manager", "is_person_at_home": True}
    )
    changes = validate_change_batch(
        "manager",
        [
            {
                "type": "set_person_at_home",
                "params": {"member_id": "m-2", "is_person_at_home": True},
            }
        ],
    )
    assert validate_creation_request(
        actor, changes, "multi_party", "app", (approver_id,), None, now
    )[-1] == (approver_id,)
    with pytest.raises(ValueError, match="different accepted member"):
        validate_creation_request(actor, changes, "caller_only", "app", (actor_id,), None, now)
