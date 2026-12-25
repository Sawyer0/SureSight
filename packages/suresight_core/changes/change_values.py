"""Change values for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from suresight_core.changes.application_errors import ChangeApplicationError


def change_type(change: Mapping[str, object]) -> str:
    value = change.get("type")
    if not isinstance(value, str):
        raise ChangeApplicationError("VALIDATION", "The change type is invalid")
    return value


def change_params(change: Mapping[str, object]) -> Mapping[str, object]:
    value = change.get("params")
    if not isinstance(value, Mapping):
        raise ChangeApplicationError("VALIDATION", "The change parameters are invalid")
    return cast(Mapping[str, object], value)


def uuid_from_text(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise ChangeApplicationError("VALIDATION", "A target identifier is not a UUID") from error


def string_param(params: Mapping[str, object], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str):
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be text")
    return value


def string_list_param(params: Mapping[str, object], key: str) -> list[str]:
    value = params.get(key)
    if not isinstance(value, list) or any(
        not isinstance(item, str) for item in cast(list[object], value)
    ):
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be a text array")
    return cast(list[str], value)


def boolean_param(params: Mapping[str, object], key: str) -> bool:
    value = params.get(key)
    if type(value) is not bool:
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be boolean")
    return value


def integer_param(params: Mapping[str, object], key: str) -> int:
    value = params.get(key)
    if type(value) is not int:
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be an integer")
    return value


def datetime_param(value: object) -> datetime:
    if not isinstance(value, str):
        raise ChangeApplicationError("VALIDATION", "The timestamp parameter is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ChangeApplicationError("VALIDATION", "The timestamp parameter is invalid") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ChangeApplicationError(
            "VALIDATION", "The timestamp parameter must include a timezone"
        )
    return parsed.astimezone(UTC)


def mapping_value(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeError("Postgres did not return a JSON object")
    return dict(cast(Mapping[str, object], value))


def uuid_value(value: object) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError as error:
            raise RuntimeError("Postgres returned a malformed UUID") from error
    raise RuntimeError("Postgres did not return a UUID")


def string_value(value: object) -> str:
    if not isinstance(value, str):
        raise RuntimeError("Postgres did not return text")
    return value


def require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise ValueError("now must be a timezone-aware UTC timestamp")
