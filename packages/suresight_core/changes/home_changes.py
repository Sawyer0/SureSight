"""Home changes for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_values import (
    boolean_param,
    string_list_param,
    string_param,
    uuid_from_text,
)
from suresight_core.changes.target_rows import select_target_row, update_target_row
from suresight_core.weather.location import select_location


def set_daily_check_in(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    enabled = boolean_param(params, "enabled")
    current = select_target_row(connection, "homes", home_id, home_id)
    if current is None:
        raise ChangeApplicationError("NOT_FOUND", "The home does not exist")
    updates: dict[str, object] = {"checkins_enabled": enabled}
    if "days" in params:
        updates["checkin_days"] = params["days"]
    if "time" in params:
        updates["checkin_time_local"] = params["time"]
    if "channel" in params:
        channel = string_param(params, "channel")
        updates["checkin_channel"] = {"tap_text": "text", "tap_push": "push"}.get(channel, channel)
    if "wait_minutes" in params:
        updates["checkin_wait_minutes"] = params["wait_minutes"]
    return update_target_row(
        connection, "homes", home_id, home_id, updates, before=current, now=now
    )


def update_home(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    updates: Mapping[str, object],
    now: datetime,
    *,
    include: set[str] | None = None,
    field_names: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    if include is not None:
        updates = {
            field_names[name] if field_names is not None else name: value
            for name, value in updates.items()
            if name in include
        }
    return update_target_row(connection, "homes", home_id, home_id, updates, now=now)


def set_storm_check(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    """Apply a confirmed storm-check setting and verified Census selection."""
    updates: dict[str, object] = {
        "storm_check_enabled": boolean_param(params, "enabled"),
        "storm_check_notify_member_ids": [
            uuid_from_text(item) for item in string_list_param(params, "notify")
        ],
    }
    if "zip" not in params:
        return update_home(connection, home_id, updates, now)
    zip_code = string_param(params, "zip")
    source = string_param(params, "location_source")
    geoid = string_param(params, "location_geoid")
    county_value = params.get("location_county_geoid")
    if county_value is not None and not isinstance(county_value, str):
        raise ChangeApplicationError("VALIDATION", "The Census county selection is invalid")
    selected = select_location(connection, source, geoid, county_value)
    if selected is None:
        raise ChangeApplicationError(
            "VALIDATION", "The selected Census location is no longer available"
        )
    if source == "zcta" and geoid != zip_code.split("-", maxsplit=1)[0]:
        raise ChangeApplicationError(
            "VALIDATION", "The selected ZCTA does not match the entered ZIP"
        )
    updates.update(
        {
            "zip_code": zip_code,
            "weather_latitude": selected.latitude,
            "weather_longitude": selected.longitude,
            "weather_location_source": selected.source,
            "weather_location_geoid": selected.geoid,
            "weather_location_county_geoid": selected.county_geoid,
        }
    )
    return update_home(connection, home_id, updates, now)
