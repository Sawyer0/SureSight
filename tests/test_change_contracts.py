"""V1 holder-owned change requests are validated before confirmation is created."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes import device_changes
from suresight_core.changes.confirmation_policy import validate_creation_request
from suresight_core.changes.contracts import (
    ChangeValidationError,
    allowed_change_types,
    canonical_batch_hash,
    validate_alexa_voice_change,
    validate_change_batch,
)
from suresight_core.jobs.ids import new_ulid

_ALLOWED = (
    "set_look_in_pause",
    "set_away",
    "set_camera_checks",
    "set_camera_virtual_sensors",
    "set_alert_preferences",
    "set_package_wait_hours",
    "set_watch",
    "set_nightly_sweep",
    "set_storm_check",
)


def test_set_package_wait_hours_validates_range_and_type() -> None:
    valid = validate_change_batch(
        "holder",
        [{"type": "set_package_wait_hours", "params": {"package_wait_hours": 2}}],
    )
    assert valid[0].kind == "set_package_wait_hours"
    assert valid[0].params == {"package_wait_hours": 2}
    for bad_value in (0, 25, -1, True, "2", 2.5):
        with pytest.raises(ChangeValidationError):
            validate_change_batch(
                "holder",
                [{"type": "set_package_wait_hours", "params": {"package_wait_hours": bad_value}}],
            )


def test_only_holder_owned_settings_are_available_for_change_requests() -> None:
    """Access grants, sharing, membership, deletion, and undo stay out of V1 change."""
    assert allowed_change_types("holder") == _ALLOWED
    assert allowed_change_types("system_agent") == ()
    for kind in (
        "invite_member",
        "remove_member",
        "set_manager",
        "set_person_at_home",
        "set_look_in_access",
        "set_media_sharing",
        "set_camera_event_checks",
        "delete_all_data",
        "undo",
    ):
        with pytest.raises(ChangeValidationError):
            validate_change_batch("holder", [{"type": kind, "params": {}}])


def test_holder_changes_are_caller_only_and_require_a_verified_app_thread() -> None:
    """A holder's explicit approval is the only mode supported by the one-role flow."""
    now = datetime(2026, 1, 1, tzinfo=UTC)
    member_id, user_id, home_id = uuid4(), uuid4(), uuid4()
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
    changes = validate_change_batch("holder", [{"type": "set_away", "params": {"until": None}}])
    assert validate_creation_request(
        claims, changes, "caller_only", "app", (member_id,), "verified-thread", now
    ) == (home_id, member_id, user_id, (member_id,))
    assert canonical_batch_hash(changes) == canonical_batch_hash(changes)

    with pytest.raises(ValueError, match="verified caller as approver"):
        validate_creation_request(
            claims, changes, "multi_party", "app", (uuid4(),), "verified-thread", now
        )
    with pytest.raises(ValueError, match="LangGraph thread"):
        validate_creation_request(claims, changes, "caller_only", "app", (member_id,), None, now)


def test_camera_settings_and_watch_schedules_keep_strict_shapes() -> None:
    """Caller-owned camera settings and schedules retain their parameter validation."""
    camera_settings = validate_change_batch(
        "holder",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {
                    "device_id": "cam-1",
                    "package_watch_enabled": True,
                },
            }
        ],
    )
    assert camera_settings[0].params["package_watch_enabled"] is True
    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [
                {
                    "type": "set_camera_virtual_sensors",
                    "params": {"device_id": "cam-1", "package_crop_bbox": [0, 0, 1, 1]},
                }
            ],
        )
    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [
                {
                    "type": "set_watch",
                    "params": {
                        "device": "cam-1",
                        "question": "Is the garage open?",
                        "at": ["22:00"],
                        "every_minutes": 30,
                        "notify": [str(uuid4())],
                        "until": "2027-01-01T00:00:00Z",
                    },
                }
            ],
        )


def test_package_watch_activation_uses_camera_consent_without_a_crop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Package Watch does not require Alexa sensor consent or a user-selected crop."""
    home_id = uuid4()

    def camera_consent(_connection: Connection[tuple[object, ...]], _home: UUID) -> bool:
        return True

    def alexa_consent(_connection: Connection[tuple[object, ...]], _home: UUID) -> bool:
        return False

    monkeypatch.setattr(device_changes, "look_in_consent_active", camera_consent)
    monkeypatch.setattr(
        device_changes,
        "virtual_sensor_consent_active",
        alexa_consent,
        raising=False,
    )

    updates = device_changes._camera_virtual_sensor_updates(  # pyright: ignore[reportPrivateUsage]  # Exercise Package Watch activation without a database.
        cast(Connection[tuple[object, ...]], object()),
        home_id,
        {"package_watch_enabled": False},
        {"package_watch_enabled": True},
        datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert updates["package_watch_enabled"] is True


def test_alexa_voice_change_allowlist_remains_separate_and_narrow() -> None:
    """Alexa voice controls stay limited to the brief's low-risk pause and away actions."""
    result = validate_alexa_voice_change("holder", {"type": "set_away", "params": {"until": None}})
    assert result.kind == "set_away"
    with pytest.raises(ChangeValidationError):
        validate_alexa_voice_change("holder", {"type": "delete_all_data", "params": {}})
