"""Dispatch field validation to type-specific change input rules."""

from __future__ import annotations

from collections.abc import Callable

from suresight_core.changes.change_input_values import (
    validate_boolean,
    validate_check_in_channel,
    validate_datetime,
    validate_days,
    validate_delete_phrase,
    validate_email,
    validate_integer,
    validate_member_ids,
    validate_name,
    validate_normalized_box,
    validate_optional_member_refs,
    validate_phone,
    validate_question,
    validate_quiet_hours,
    validate_reference,
    validate_string_list,
    validate_text,
    validate_time,
    validate_times,
    validate_zip,
)
from suresight_core.changes.validation_errors import ChangeValidationError

_VALUE_VALIDATORS: dict[str, Callable[[str, object], object]] = {
    "name": validate_name,
    "phone": validate_phone,
    "email": validate_email,
    "member_id": validate_reference,
    "device_id": validate_reference,
    "package_crop_bbox": validate_normalized_box,
    "device": validate_reference,
    "change_id": validate_reference,
    "question": validate_question,
    "note": validate_text,
    "time": validate_time,
    "channel": validate_check_in_channel,
    "zip": validate_zip,
    "town": validate_name,
    "state": validate_name,
    "location_source": validate_name,
    "location_geoid": validate_reference,
    "location_county_geoid": validate_reference,
    "confirm_phrase": validate_delete_phrase,
    "until": validate_datetime,
    "enabled": validate_boolean,
    "package_watch_enabled": validate_boolean,
    "is_solar": validate_boolean,
    "human_event_check_enabled": validate_boolean,
    "vehicle_event_check_enabled": validate_boolean,
    "allowed": validate_boolean,
    "paused": validate_boolean,
    "is_manager": validate_boolean,
    "is_person_at_home": validate_boolean,
    "photos": validate_boolean,
    "clips": validate_boolean,
    "can_look_in": validate_boolean,
    "wait_minutes": validate_integer,
    "escalation_rank": validate_integer,
    "every_minutes": validate_integer,
    "gets": validate_string_list,
    "channels": validate_string_list,
    "days": validate_days,
    "member_ids": validate_member_ids,
    "notify": validate_member_ids,
    "human_event_check_notify": validate_optional_member_refs,
    "vehicle_event_check_notify": validate_optional_member_refs,
    "at": validate_times,
    "quiet_hours": validate_quiet_hours,
}


def validate_input_value(kind: str, name: str, value: object) -> object:
    """Validate one field value using the shared V1 type rule."""
    validator = _VALUE_VALIDATORS.get(name)
    if validator is None:
        raise ChangeValidationError(f"{kind}.{name} is not supported")
    field_name = f"{kind}.{name}"
    if name == "location_source":
        normalized = validate_name(field_name, value)
        if normalized not in {"zcta", "place", "cousub"}:
            raise ChangeValidationError(f"{field_name} must identify a Census location source")
        return normalized
    if name == "state":
        normalized = validate_name(field_name, value).upper()
        if len(normalized) != 2 or not normalized.isalpha():
            raise ChangeValidationError(f"{field_name} must be a two-letter state abbreviation")
        return normalized
    return validator(field_name, value)
