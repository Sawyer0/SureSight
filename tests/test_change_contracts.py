"""V1 change validation remains deterministic and fail-closed before writes."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from suresight_core.changes.contracts import (
    ChangeValidationError,
    allowed_change_types,
    canonical_batch_hash,
    validate_alexa_voice_change,
    validate_change_batch,
)
from suresight_core.changes.device_changes import _camera_virtual_sensor_updates  # pyright: ignore[reportPrivateUsage]

_SAMPLES: dict[str, dict[str, object]] = {
    "invite_person_at_home": {"name": "Alex", "email": "alex@example.com"},
    "invite_member": {"name": "Sam", "phone": "+15555550123"},
    "update_member": {"member_id": "m-2"},
    "remove_member": {"member_id": "m-2"},
    "set_manager": {"member_id": "m-2", "is_manager": True},
    "set_person_at_home": {"member_id": "m-2", "is_person_at_home": True},
    "set_escalation_order": {"member_ids": [str(uuid4())]},
    "set_daily_check_in": {"enabled": True},
    "set_look_in_access": {"member_id": "m-2", "allowed": True},
    "set_look_in_pause": {"paused": True},
    "set_media_sharing": {"photos": True, "clips": False},
    "set_away": {"until": None},
    "set_camera_checks": {"device_id": "cam-1", "enabled": True},
    "set_camera_virtual_sensors": {
        "device_id": "cam-1",
        "package_watch_enabled": True,
        "is_solar": False,
        "package_crop_bbox": [0.05, 0.2, 0.95, 0.8],
    },
    "set_camera_event_checks": {
        "device_id": "cam-1",
        "human_event_check_enabled": True,
        "human_event_check_notify": ["m-2"],
    },
    "set_alert_preferences": {"member_id": "m-2", "channels": ["push"]},
    "undo": {"change_id": "ch-1"},
    "export_data": {},
    "delete_all_data": {"confirm_phrase": "DELETE MY DATA"},
    "set_watch": {
        "device": "cam-1",
        "question": "Is the garage open?",
        "at": ["22:00"],
        "notify": [str(uuid4())],
        "until": "2027-01-01T00:00:00Z",
    },
    "set_nightly_sweep": {"enabled": True, "notify": [str(uuid4())]},
    "set_storm_check": {"enabled": True, "notify": [str(uuid4())]},
}


def test_every_v1_change_type_has_a_strict_validated_contract() -> None:
    """Each allowed access-level type validates against its parameter contract."""
    assert len(allowed_change_types("holder")) == 22
    assert len(allowed_change_types("manager")) == 18
    assert allowed_change_types("circle_member") == ()
    assert set(_SAMPLES) == set(allowed_change_types("holder"))

    for kind, params in _SAMPLES.items():
        result = validate_change_batch("holder", [{"type": kind, "params": params}])
        assert len(result) == 1
        assert result[0].kind == kind


def test_invite_family_home_is_rejected_before_persistence() -> None:
    """The excluded Draft 3.8 multi-home type never enters a batch."""
    for role in ("holder", "manager", "circle_member"):
        with pytest.raises(ChangeValidationError):
            validate_change_batch(
                role,
                [{"type": "invite_family_home", "params": {"name": "Alex"}}],  # type: ignore[arg-type]
            )


def test_alexa_daily_check_in_is_an_explicit_resident_voice_exception() -> None:
    """Alexa voice changes require the resident flag regardless of access level."""
    change = validate_alexa_voice_change(
        "circle_member",
        {"type": "set_daily_check_in", "params": {"enabled": True}},
        is_person_at_home=True,
    )
    assert change.kind == "set_daily_check_in"
    assert change.params["days"] == [1, 2, 3, 4, 5, 6, 7]
    with pytest.raises(ChangeValidationError):
        validate_alexa_voice_change(
            "holder", {"type": "set_daily_check_in", "params": {"enabled": True}}
        )
    with pytest.raises(ChangeValidationError):
        validate_alexa_voice_change(
            "circle_member", {"type": "delete_all_data", "params": {}}, is_person_at_home=True
        )


def test_resident_flag_adds_only_resident_permissions_to_each_access_level() -> None:
    """The flag adds resident changes while preserving the access-level boundary."""
    restricted = {"remove_member", "set_alert_preferences", "export_data"}
    resident_only = {"set_look_in_pause", "set_away", "undo"}

    holder_types = set(allowed_change_types("holder"))
    manager_types = set(allowed_change_types("manager"))
    circle_types = set(allowed_change_types("circle_member"))
    circle_nonresident_types = set(allowed_change_types("circle_member", False))
    circle_resident_types = set(allowed_change_types("circle_member", True))
    manager_resident_types = set(allowed_change_types("manager", True))

    assert manager_types <= holder_types
    assert circle_types <= manager_types
    assert not (restricted & circle_types)
    assert restricted <= circle_resident_types
    assert resident_only <= circle_resident_types
    assert resident_only <= manager_resident_types
    assert "set_camera_virtual_sensors" not in circle_nonresident_types
    assert "set_camera_virtual_sensors" in circle_resident_types
    assert "set_camera_event_checks" not in circle_resident_types
    assert "set_manager" not in manager_resident_types
    assert "delete_all_data" not in manager_resident_types
    assert "set_person_at_home" in manager_resident_types
    assert "set_person_at_home" not in circle_resident_types
    assert allowed_change_types("holder", True) == allowed_change_types("holder")


def test_batch_defaults_hash_and_rejects_ambiguous_or_duplicate_actions() -> None:
    """Default values are normalized before hashing and dangerous batches fail."""
    normalized = validate_change_batch(
        "holder",
        [
            {
                "type": "set_daily_check_in",
                "params": {"enabled": True, "time": "09:00"},
            }
        ],
    )
    assert normalized[0].params["days"] == [1, 2, 3, 4, 5, 6, 7]
    assert normalized[0].params["channel"] == "tap_push"
    assert normalized[0].params["wait_minutes"] == 30
    assert canonical_batch_hash(normalized) == canonical_batch_hash(normalized)

    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [
                {"type": "export_data", "params": {}},
                {"type": "export_data", "params": {}},
            ],
        )
    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [
                {"type": "delete_all_data", "params": {"confirm_phrase": "DELETE MY DATA"}},
                {"type": "export_data", "params": {}},
            ],
        )
    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [{"type": "delete_all_data", "params": {"confirm_phrase": "DELETE"}}],
        )


def test_schedule_and_quiet_hours_inputs_use_confirmed_contract_shapes() -> None:
    """Weekdays are ISO numbers and recurring local schedules are explicit."""
    quiet_hours = {"start": "22:00", "end": "07:30"}
    valid = validate_change_batch(
        "holder",
        [
            {
                "type": "set_alert_preferences",
                "params": {
                    "member_id": "m-1",
                    "channels": ["push", "email"],
                    "quiet_hours": quiet_hours,
                },
            },
            {
                "type": "set_watch",
                "params": {
                    "device": "cam-1",
                    "question": "Is the garage open?",
                    "every_minutes": 30,
                    "notify": [str(uuid4())],
                    "until": "2027-01-01T00:00:00Z",
                },
            },
        ],
    )
    assert valid[0].params["quiet_hours"] == quiet_hours

    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [{"type": "set_daily_check_in", "params": {"enabled": True, "days": [0]}}],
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


def test_singular_refs_require_the_documented_entity_prefix() -> None:
    """Member, camera, and change references reject arbitrary non-empty text."""
    invalid_references = (
        {"type": "update_member", "params": {"member_id": "member-2"}},
        {
            "type": "set_camera_checks",
            "params": {"device_id": "camera-1", "enabled": True},
        },
        {"type": "undo", "params": {"change_id": "change-1"}},
    )
    for change in invalid_references:
        with pytest.raises(ChangeValidationError):
            validate_change_batch("holder", [change])


def test_camera_virtual_sensor_settings_require_one_valid_crop_and_are_singular() -> None:
    """OpenSpec task 4.2 validates normalized crop bounds for camera settings."""
    normalized = validate_change_batch(
        "manager",
        [
            {
                "type": "set_camera_virtual_sensors",
                "params": {
                    "device_id": "cam-1",
                    "package_watch_enabled": True,
                    "package_crop_bbox": [0, 0.1, 0.9, 1],
                },
            }
        ],
    )
    assert normalized[0].params["package_crop_bbox"] == [0.0, 0.1, 0.9, 1.0]
    for invalid_box in (
        [0.2, 0.1, 0.1, 0.9],
        [0.0, 0.0, 1.1, 0.8],
        [0, 0, True, 1],
        [0.0, 0.0, float("inf"), 1.0],
        [0.0, 0.0, 1.0, float("nan")],
    ):
        with pytest.raises(ChangeValidationError):
            validate_change_batch(
                "holder",
                [
                    {
                        "type": "set_camera_virtual_sensors",
                        "params": {"device_id": "cam-1", "package_crop_bbox": invalid_box},
                    }
                ],
            )
    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [
                {
                    "type": "set_camera_virtual_sensors",
                    "params": {"device_id": "cam-1", "is_solar": True},
                },
                {"type": "export_data", "params": {}},
            ],
        )


def test_changing_package_crop_clears_diff_and_hysteresis_state() -> None:
    """OpenSpec task 3.5 restarts classification after a saved crop changes."""
    updates = _camera_virtual_sensor_updates(
        None,  # type: ignore[arg-type]
        uuid4(),
        {
            "package_watch_enabled": False,
            "package_crop_bbox": [0.1, 0.1, 0.9, 0.9],
            "package_last_crop_digest": "old-digest",
            "package_consecutive_clear": 2,
        },
        {"package_crop_bbox": [0.2, 0.2, 0.8, 0.8]},
        datetime.now(UTC),
    )
    assert updates == {
        "package_crop_bbox": [0.2, 0.2, 0.8, 0.8],
        "package_last_crop_digest": None,
        "package_consecutive_clear": 0,
    }


def test_storm_check_location_selection_validates_census_source_and_state() -> None:
    """Owner town fallbacks retain a selected Census source and county row."""
    change = validate_change_batch(
        "holder",
        [
            {
                "type": "set_storm_check",
                "params": {
                    "enabled": True,
                    "notify": [str(uuid4())],
                    "zip": "02139",
                    "town": "Boston",
                    "state": "ma",
                    "location_source": "place",
                    "location_geoid": "2507000",
                    "location_county_geoid": "25025",
                },
            }
        ],
    )[0]
    assert change.params["state"] == "MA"
    assert change.params["location_source"] == "place"
    assert change.params["location_county_geoid"] == "25025"

    with pytest.raises(ChangeValidationError):
        validate_change_batch(
            "holder",
            [
                {
                    "type": "set_storm_check",
                    "params": {
                        "enabled": True,
                        "notify": [str(uuid4())],
                        "zip": "02139",
                        "state": "Massachusetts",
                    },
                }
            ],
        )
