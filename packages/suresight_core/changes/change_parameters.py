"""Shape, default, and cross-field validation for V1 change parameters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from suresight_core.changes.change_input_validators import validate_input_value
from suresight_core.changes.validation_errors import ChangeValidationError

CHANGE_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "invite_person_at_home": (frozenset({"name", "email"}), frozenset()),
    "invite_member": (
        frozenset({"name", "email"}),
        frozenset({"can_look_in"}),
    ),
    "remove_member": (frozenset({"member_id"}), frozenset()),
    "set_manager": (frozenset({"member_id", "is_manager"}), frozenset()),
    "set_person_at_home": (frozenset({"member_id", "is_person_at_home"}), frozenset()),
    "set_look_in_access": (frozenset({"member_id", "allowed"}), frozenset()),
    "set_look_in_pause": (frozenset({"paused"}), frozenset()),
    "set_media_sharing": (frozenset({"photos", "clips"}), frozenset()),
    "set_away": (frozenset({"until"}), frozenset({"note"})),
    "set_camera_checks": (frozenset({"device_id", "enabled"}), frozenset()),
    "set_camera_virtual_sensors": (
        frozenset({"device_id"}),
        frozenset({"package_watch_enabled", "is_solar"}),
    ),
    "set_camera_event_checks": (
        frozenset({"device_id"}),
        frozenset(
            {
                "human_event_check_enabled",
                "human_event_check_notify",
                "vehicle_event_check_enabled",
                "vehicle_event_check_notify",
            }
        ),
    ),
    "set_alert_preferences": (frozenset({"member_id", "channels"}), frozenset({"quiet_hours"})),
    "set_package_wait_hours": (frozenset({"package_wait_hours"}), frozenset()),
    "undo": (frozenset({"change_id"}), frozenset()),
    "export_data": (frozenset(), frozenset()),
    "delete_all_data": (frozenset({"confirm_phrase"}), frozenset()),
    "set_watch": (
        frozenset({"device", "question", "notify", "until"}),
        frozenset({"at", "every_minutes"}),
    ),
    "set_nightly_sweep": (frozenset({"enabled", "notify"}), frozenset({"time"})),
    "set_storm_check": (
        frozenset({"enabled", "notify"}),
        frozenset(
            {
                "zip",
                "town",
                "state",
                "location_source",
                "location_geoid",
                "location_county_geoid",
            }
        ),
    ),
}


def validate_change_parameters(kind: str, params: Mapping[str, object]) -> dict[str, object]:
    required, optional = CHANGE_FIELDS[kind]
    keys = set(params)
    if missing := required - keys:
        raise ChangeValidationError(
            f"{kind} is missing required parameters: {', '.join(sorted(missing))}"
        )
    if extra := keys - required - optional:
        raise ChangeValidationError(
            f"{kind} has unsupported parameters: {', '.join(sorted(extra))}"
        )
    values = dict(params)
    for name in required | optional:
        if name in values:
            values[name] = validate_input_value(kind, name, values[name])
    _apply_defaults(kind, values)
    _validate_cross_fields(kind, values)
    return values


def _apply_defaults(kind: str, values: dict[str, object]) -> None:
    defaults: dict[str, dict[str, object]] = {
        "invite_member": {"can_look_in": False},
        "set_alert_preferences": {"quiet_hours": None},
        "set_nightly_sweep": {"time": "22:00"},
    }
    for name, value in defaults.get(kind, {}).items():
        values.setdefault(name, value)


def _validate_cross_fields(kind: str, values: Mapping[str, object]) -> None:
    if kind == "set_alert_preferences":
        channels = values.get("channels")
        if not isinstance(channels, list) or not set(cast(list[str], channels)) <= {
            "push",
            "email",
        }:
            raise ChangeValidationError("Alert channels must be push or email")
    if kind == "set_package_wait_hours":
        wait_hours = values.get("package_wait_hours")
        if type(wait_hours) is not int or wait_hours < 1 or wait_hours > 24:
            raise ChangeValidationError(
                "set_package_wait_hours.package_wait_hours must be between 1 and 24"
            )
    if kind == "set_watch" and (values.get("at") is None) == (values.get("every_minutes") is None):
        raise ChangeValidationError("set_watch requires either at times or every_minutes")
    if kind == "set_camera_virtual_sensors":
        settings = {"package_watch_enabled", "is_solar"}
        if not settings.intersection(values):
            raise ChangeValidationError("A camera virtual-sensor setting is required")
    if kind == "set_camera_event_checks":
        settings = {
            "human_event_check_enabled",
            "human_event_check_notify_member_ids",
            "vehicle_event_check_enabled",
            "vehicle_event_check_notify_member_ids",
        }
        if not settings.intersection(values):
            raise ChangeValidationError("A camera event-check setting is required")
