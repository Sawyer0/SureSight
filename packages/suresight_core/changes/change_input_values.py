"""Field-level validators for normalized V1 change input values."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import datetime, time
from typing import cast
from uuid import UUID

from suresight_core.changes.validation_errors import ChangeValidationError

_DELETE_PHRASE = "DELETE MY DATA"

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

_PHONE_PATTERN = re.compile(r"^\+[1-9][0-9]{7,14}$")

_ZIP_PATTERN = re.compile(r"^[0-9]{5}(?:-[0-9]{4})?$")

_REFERENCE_PATTERNS = {
    "member_id": re.compile(r"^m-[1-9][0-9]*$"),
    "device_id": re.compile(r"^cam-[1-9][0-9]*$"),
    "device": re.compile(r"^cam-[1-9][0-9]*$"),
    "change_id": re.compile(r"^ch-[1-9][0-9]*$"),
}


def _non_empty_text(field_name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ChangeValidationError(f"{field_name} must be a non-empty string")
    return value.strip()


def validate_text(field_name: str, value: object) -> str:
    if not isinstance(value, str):
        raise ChangeValidationError(f"{field_name} must be a string")
    return value.strip()


def validate_name(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if len(normalized) > 120:
        raise ChangeValidationError("Names must be at most 120 characters")
    return normalized


def validate_phone(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if not _PHONE_PATTERN.fullmatch(normalized):
        raise ChangeValidationError("Phone numbers must use E.164 format")
    return normalized


def validate_email(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if not _EMAIL_PATTERN.fullmatch(normalized):
        raise ChangeValidationError("Email addresses must be valid")
    return normalized


def validate_reference(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    reference_name = field_name.rsplit(".", maxsplit=1)[-1]
    pattern = _REFERENCE_PATTERNS.get(reference_name)
    if pattern is not None and not pattern.fullmatch(normalized):
        raise ChangeValidationError(f"{field_name} must use a valid SureSight reference")
    return normalized


def validate_question(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if len(normalized) > 200:
        raise ChangeValidationError("Watch questions must be at most 200 characters")
    return normalized


def validate_time(field_name: str, value: object) -> str:
    return _local_time(value, field_name)


def validate_check_in_channel(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if normalized not in {"alexa", "tap_text", "tap_push"}:
        raise ChangeValidationError(f"{field_name} must be alexa, tap_text, or tap_push")
    return normalized


def validate_zip(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if not _ZIP_PATTERN.fullmatch(normalized):
        raise ChangeValidationError("ZIP codes must use 5-digit or ZIP+4 format")
    return normalized


def validate_delete_phrase(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if normalized != _DELETE_PHRASE:
        raise ChangeValidationError("The delete confirmation phrase does not match")
    return normalized


def validate_datetime(field_name: str, value: object) -> str | None:
    if value is None:
        return None
    return _utc_datetime(value, field_name)


def validate_boolean(field_name: str, value: object) -> bool:
    if type(value) is not bool:
        raise ChangeValidationError(f"{field_name} must be a boolean")
    return value


def validate_normalized_box(field_name: str, value: object) -> list[float] | None:
    """Validate an optional normalized crop as left, top, right, bottom."""
    if value is None:
        return None
    if not isinstance(value, list):
        raise ChangeValidationError(f"{field_name} must contain four normalized coordinates")
    raw = cast(list[object], value)
    if len(raw) != 4:
        raise ChangeValidationError(f"{field_name} must contain four normalized coordinates")
    if any(type(item) not in {int, float} for item in raw):
        raise ChangeValidationError(f"{field_name} coordinates must be numbers")
    box = [float(cast(int | float, item)) for item in raw]
    left, top, right, bottom = box
    if (
        any(not math.isfinite(item) or item < 0.0 or item > 1.0 for item in box)
        or left >= right
        or top >= bottom
    ):
        raise ChangeValidationError(f"{field_name} must be a positive normalized rectangle")
    return box


def validate_integer(field_name: str, value: object) -> int:
    field = field_name.rsplit(".", maxsplit=1)[-1]
    minimum, maximum = {
        "escalation_rank": (1, 10000),
        "wait_minutes": (5, 120),
        "every_minutes": (1, 240),
    }[field]
    if type(value) is not int or not minimum <= value <= maximum:
        raise ChangeValidationError(f"{field_name} is outside its allowed integer range")
    return value


def validate_string_list(field_name: str, value: object) -> list[str]:
    if not isinstance(value, list):
        raise ChangeValidationError(f"{field_name} must be an array of non-empty strings")
    raw_items = cast(list[object], value)
    if any(not isinstance(item, str) or not item.strip() for item in raw_items):
        raise ChangeValidationError(f"{field_name} must be an array of non-empty strings")
    items = [item.strip() for item in cast(list[str], raw_items)]
    if len(set(items)) != len(items):
        raise ChangeValidationError(f"{field_name} cannot contain duplicates")
    if field_name.endswith(".channels") and not set(items) <= {"text", "push", "email", "alexa"}:
        raise ChangeValidationError("Alert channels must be text, push, email, or alexa")
    return items


def validate_days(field_name: str, value: object) -> list[int]:
    if not isinstance(value, list):
        raise ChangeValidationError("days must contain ISO weekday numbers from 1 through 7")
    raw_days = cast(list[object], value)
    if any(type(day) is not int or day not in range(1, 8) for day in raw_days):
        raise ChangeValidationError("days must contain ISO weekday numbers from 1 through 7")
    days = cast(list[int], raw_days)
    if len(set(days)) != len(days):
        raise ChangeValidationError(f"{field_name} cannot contain duplicates")
    return list(days)


def validate_member_ids(field_name: str, value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ChangeValidationError(f"{field_name} must be a non-empty member-ID array")
    raw_items = cast(list[object], value)
    if any(not isinstance(item, str) for item in raw_items):
        raise ChangeValidationError(f"{field_name} must contain UUID member IDs")
    try:
        members = [str(UUID(item)) for item in cast(list[str], raw_items)]
    except ValueError as error:
        raise ChangeValidationError(f"{field_name} must contain UUID member IDs") from error
    if len(set(members)) != len(members):
        raise ChangeValidationError(f"{field_name} must contain unique UUID member IDs")
    return members


def validate_optional_member_refs(field_name: str, value: object) -> list[str]:
    """Validate zero or more home-visible member short references."""
    if not isinstance(value, list):
        raise ChangeValidationError(f"{field_name} must be a member-reference array")
    raw_references = cast(list[object], value)
    references = [validate_reference(f"{field_name}.member_id", item) for item in raw_references]
    if len(set(references)) != len(references):
        raise ChangeValidationError(f"{field_name} cannot contain duplicates")
    return references


def validate_times(field_name: str, value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ChangeValidationError(f"{field_name} must contain at least one local time")
    times = [_local_time(item, field_name) for item in cast(list[object], value)]
    if len(set(times)) != len(times):
        raise ChangeValidationError(f"{field_name} cannot contain duplicate times")
    return times


def validate_quiet_hours(field_name: str, value: object) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ChangeValidationError(f"{field_name} must contain exactly start and end local times")
    bounds = cast(Mapping[str, object], value)
    if set(bounds) != {"start", "end"}:
        raise ChangeValidationError(f"{field_name} must contain exactly start and end local times")
    return {
        "start": _local_time(bounds["start"], f"{field_name}.start"),
        "end": _local_time(bounds["end"], f"{field_name}.end"),
    }


def _local_time(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ChangeValidationError(f"{field_name} must be a local HH:MM time")
    try:
        parsed = time.fromisoformat(value)
    except ValueError as error:
        raise ChangeValidationError(f"{field_name} must be a local HH:MM time") from error
    if parsed.tzinfo is not None or parsed.second or parsed.microsecond:
        raise ChangeValidationError(f"{field_name} must be a local HH:MM time")
    return parsed.isoformat(timespec="minutes")


def _utc_datetime(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise ChangeValidationError(f"{field_name} must be an ISO timestamp or null")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ChangeValidationError(f"{field_name} must be an ISO timestamp or null") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ChangeValidationError(f"{field_name} must include a timezone")
    return parsed.isoformat()
