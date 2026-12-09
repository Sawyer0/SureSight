"""Strict V1 change allowlists, parameter validation, and canonical hashing."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import cast
from uuid import UUID

from suresight_core.authz.session_tokens import SessionRole
from suresight_core.domain.errors import SureSightError

_ALL_CHANGE_TYPES: tuple[str, ...] = (
    "invite_person_at_home",
    "invite_member",
    "update_member",
    "remove_member",
    "set_manager",
    "set_escalation_order",
    "set_daily_check_in",
    "set_look_in_access",
    "set_look_in_pause",
    "set_media_sharing",
    "set_away",
    "set_camera_checks",
    "set_alert_preferences",
    "undo",
    "export_data",
    "delete_all_data",
    "set_watch",
    "set_nightly_sweep",
    "set_storm_check",
)

CHANGE_TYPES_BY_ROLE: dict[SessionRole, tuple[str, ...]] = {
    "holder": _ALL_CHANGE_TYPES,
    "manager": tuple(
        kind
        for kind in _ALL_CHANGE_TYPES
        if kind not in {"set_manager", "set_look_in_access", "set_look_in_pause", "delete_all_data"}
    ),
    "person_at_home": (
        "remove_member",
        "set_look_in_pause",
        "set_away",
        "set_alert_preferences",
        "undo",
        "export_data",
    ),
    "circle_member": ("remove_member", "set_alert_preferences", "export_data"),
    "system_agent": (),
}

_CHANGE_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "invite_person_at_home": (frozenset({"name"}), frozenset({"phone", "email"})),
    "invite_member": (
        frozenset({"name"}),
        frozenset({"phone", "email", "gets", "escalation_rank", "can_look_in"}),
    ),
    "update_member": (frozenset({"member_id"}), frozenset({"gets", "escalation_rank"})),
    "remove_member": (frozenset({"member_id"}), frozenset()),
    "set_manager": (frozenset({"member_id", "is_manager"}), frozenset()),
    "set_escalation_order": (frozenset({"member_ids"}), frozenset()),
    "set_daily_check_in": (
        frozenset({"enabled"}),
        frozenset({"time", "days", "channel", "wait_minutes"}),
    ),
    "set_look_in_access": (frozenset({"member_id", "allowed"}), frozenset()),
    "set_look_in_pause": (frozenset({"paused"}), frozenset()),
    "set_media_sharing": (frozenset({"photos", "clips"}), frozenset()),
    "set_away": (frozenset({"until"}), frozenset({"note"})),
    "set_camera_checks": (frozenset({"device_id", "enabled"}), frozenset()),
    "set_alert_preferences": (frozenset({"member_id", "channels"}), frozenset({"quiet_hours"})),
    "undo": (frozenset({"change_id"}), frozenset()),
    "export_data": (frozenset(), frozenset()),
    "delete_all_data": (frozenset({"confirm_phrase"}), frozenset()),
    "set_watch": (
        frozenset({"device", "question", "notify", "until"}),
        frozenset({"at", "every_minutes"}),
    ),
    "set_nightly_sweep": (frozenset({"enabled", "notify"}), frozenset({"time"})),
    "set_storm_check": (frozenset({"enabled", "notify"}), frozenset({"zip"})),
}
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


class ChangeValidationError(SureSightError):
    """A V1 change is not in the caller's allowlist or has invalid parameters."""

    def __init__(self, message: str) -> None:
        """Create a stable validation error without echoing sensitive values."""
        super().__init__("VALIDATION", message)


@dataclass(frozen=True, slots=True)
class ValidatedChange:
    """One normalized change entry safe to hash and store as JSONB."""

    kind: str
    params: dict[str, object]

    def as_json(self) -> dict[str, object]:
        """Return the canonical JSON-compatible representation."""
        return {"type": self.kind, "params": dict(self.params)}


def allowed_change_types(role: SessionRole) -> tuple[str, ...]:
    """Return the stable V1 change types for one verified role."""
    return CHANGE_TYPES_BY_ROLE[role]


def validate_change_batch(
    role: SessionRole,
    changes: Sequence[Mapping[str, object]],
) -> tuple[ValidatedChange, ...]:
    """Validate and normalize one batch without touching persistence."""
    if not changes or len(changes) > 5:
        raise ChangeValidationError("A change batch must contain between one and five items")
    allowed = set(allowed_change_types(role))
    normalized: list[ValidatedChange] = []
    seen: set[str] = set()
    for entry in changes:
        if set(entry) != {"type", "params"}:
            raise ChangeValidationError("Each change must contain only type and params")
        kind = entry.get("type")
        params = entry.get("params")
        if not isinstance(kind, str) or kind not in _CHANGE_FIELDS or kind not in allowed:
            raise ChangeValidationError("The requested change type is not allowed for this role")
        if kind in seen:
            raise ChangeValidationError("A batch cannot repeat a change type")
        if not isinstance(params, Mapping):
            raise ChangeValidationError("Each change must include a parameter object")
        normalized.append(
            ValidatedChange(kind, _validate_params(kind, cast(Mapping[str, object], params)))
        )
        seen.add(kind)
    if "delete_all_data" in seen and len(seen) != 1:
        raise ChangeValidationError("delete_all_data must be the only change in its batch")
    return tuple(normalized)


def canonical_batch_hash(changes: Sequence[ValidatedChange]) -> str:
    """Hash a normalized batch with stable object-key ordering."""
    encoded = json.dumps(
        [change.as_json() for change in changes],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_params(kind: str, params: Mapping[str, object]) -> dict[str, object]:
    required, optional = _CHANGE_FIELDS[kind]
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
            values[name] = _validate_value(kind, name, values[name])
    _apply_defaults(kind, values)
    _validate_cross_fields(kind, values)
    return values


def _apply_defaults(kind: str, values: dict[str, object]) -> None:
    defaults: dict[str, dict[str, object]] = {
        "invite_member": {"gets": ["emergencies"], "can_look_in": False},
        "set_daily_check_in": {
            "days": [1, 2, 3, 4, 5, 6, 7],
            "channel": "tap_push",
            "wait_minutes": 30,
        },
        "set_alert_preferences": {"quiet_hours": None},
        "set_nightly_sweep": {"time": "22:00"},
    }
    for name, value in defaults.get(kind, {}).items():
        values.setdefault(name, value)


def _validate_cross_fields(kind: str, values: Mapping[str, object]) -> None:
    if kind in {"invite_person_at_home", "invite_member"} and not (
        values.get("phone") or values.get("email")
    ):
        raise ChangeValidationError(f"{kind} requires a phone or email address")
    if kind == "set_daily_check_in" and values.get("enabled") and not values["days"]:
        raise ChangeValidationError("An enabled daily check-in requires at least one day")
    if kind == "set_watch" and (values.get("at") is None) == (values.get("every_minutes") is None):
        raise ChangeValidationError("set_watch requires either at times or every_minutes")


def _validate_value(kind: str, name: str, value: object) -> object:
    validator = _VALUE_VALIDATORS.get(name)
    if validator is None:
        raise ChangeValidationError(f"{kind}.{name} is not supported")
    return validator(f"{kind}.{name}", value)


def _non_empty_text(field_name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ChangeValidationError(f"{field_name} must be a non-empty string")
    return value.strip()


def _validate_text(field_name: str, value: object) -> str:
    if not isinstance(value, str):
        raise ChangeValidationError(f"{field_name} must be a string")
    return value.strip()


def _validate_name(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if len(normalized) > 120:
        raise ChangeValidationError("Names must be at most 120 characters")
    return normalized


def _validate_phone(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if not _PHONE_PATTERN.fullmatch(normalized):
        raise ChangeValidationError("Phone numbers must use E.164 format")
    return normalized


def _validate_email(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if not _EMAIL_PATTERN.fullmatch(normalized):
        raise ChangeValidationError("Email addresses must be valid")
    return normalized


def _validate_reference(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    reference_name = field_name.rsplit(".", maxsplit=1)[-1]
    pattern = _REFERENCE_PATTERNS.get(reference_name)
    if pattern is not None and not pattern.fullmatch(normalized):
        raise ChangeValidationError(f"{field_name} must use a valid SureSight reference")
    return normalized


def _validate_question(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if len(normalized) > 200:
        raise ChangeValidationError("Watch questions must be at most 200 characters")
    return normalized


def _validate_time(field_name: str, value: object) -> str:
    return _local_time(value, field_name)


def _validate_check_in_channel(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if normalized not in {"alexa", "tap_text", "tap_push"}:
        raise ChangeValidationError(f"{field_name} must be alexa, tap_text, or tap_push")
    return normalized


def _validate_zip(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if not _ZIP_PATTERN.fullmatch(normalized):
        raise ChangeValidationError("ZIP codes must use 5-digit or ZIP+4 format")
    return normalized


def _validate_delete_phrase(field_name: str, value: object) -> str:
    normalized = _non_empty_text(field_name, value)
    if normalized != _DELETE_PHRASE:
        raise ChangeValidationError("The delete confirmation phrase does not match")
    return normalized


def _validate_datetime(field_name: str, value: object) -> str | None:
    if value is None:
        return None
    return _utc_datetime(value, field_name)


def _validate_boolean(field_name: str, value: object) -> bool:
    if type(value) is not bool:
        raise ChangeValidationError(f"{field_name} must be a boolean")
    return value


def _validate_integer(field_name: str, value: object) -> int:
    field = field_name.rsplit(".", maxsplit=1)[-1]
    minimum, maximum = {
        "escalation_rank": (1, 10000),
        "wait_minutes": (5, 120),
        "every_minutes": (1, 240),
    }[field]
    if type(value) is not int or not minimum <= value <= maximum:
        raise ChangeValidationError(f"{field_name} is outside its allowed integer range")
    return value


def _validate_string_list(field_name: str, value: object) -> list[str]:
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


def _validate_days(field_name: str, value: object) -> list[int]:
    if not isinstance(value, list):
        raise ChangeValidationError("days must contain ISO weekday numbers from 1 through 7")
    raw_days = cast(list[object], value)
    if any(type(day) is not int or day not in range(1, 8) for day in raw_days):
        raise ChangeValidationError("days must contain ISO weekday numbers from 1 through 7")
    days = cast(list[int], raw_days)
    if len(set(days)) != len(days):
        raise ChangeValidationError(f"{field_name} cannot contain duplicates")
    return list(days)


def _validate_member_ids(field_name: str, value: object) -> list[str]:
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


def _validate_times(field_name: str, value: object) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ChangeValidationError(f"{field_name} must contain at least one local time")
    times = [_local_time(item, field_name) for item in cast(list[object], value)]
    if len(set(times)) != len(times):
        raise ChangeValidationError(f"{field_name} cannot contain duplicate times")
    return times


def _validate_quiet_hours(field_name: str, value: object) -> dict[str, str] | None:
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


_VALUE_VALIDATORS: dict[str, Callable[[str, object], object]] = {
    "name": _validate_name,
    "phone": _validate_phone,
    "email": _validate_email,
    "member_id": _validate_reference,
    "device_id": _validate_reference,
    "device": _validate_reference,
    "change_id": _validate_reference,
    "question": _validate_question,
    "note": _validate_text,
    "time": _validate_time,
    "channel": _validate_check_in_channel,
    "zip": _validate_zip,
    "confirm_phrase": _validate_delete_phrase,
    "until": _validate_datetime,
    "enabled": _validate_boolean,
    "allowed": _validate_boolean,
    "paused": _validate_boolean,
    "is_manager": _validate_boolean,
    "photos": _validate_boolean,
    "clips": _validate_boolean,
    "can_look_in": _validate_boolean,
    "wait_minutes": _validate_integer,
    "escalation_rank": _validate_integer,
    "every_minutes": _validate_integer,
    "gets": _validate_string_list,
    "channels": _validate_string_list,
    "days": _validate_days,
    "member_ids": _validate_member_ids,
    "notify": _validate_member_ids,
    "at": _validate_times,
    "quiet_hours": _validate_quiet_hours,
}
