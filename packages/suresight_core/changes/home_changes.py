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
from suresight_core.changes.target_rows import update_target_row
from suresight_core.weather.location import select_location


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


def reschedule_open_package_alerts(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    wait_hours: int,
    now: datetime,
) -> None:
    """Recompute due times for open Package Waiting alerts and queued worker jobs."""
    pending_alerts = connection.execute(
        """UPDATE app.condition_alert_outbox AS outbox
           SET due_at = incident.opened_at + (%s * INTERVAL '1 hour'), updated_at = %s
           FROM app.condition_alert_incidents AS incident
           WHERE outbox.incident_id = incident.id AND incident.home_id = %s
             AND incident.condition = 'package_waiting' AND incident.status = 'open'
             AND outbox.transition = 'opened' AND outbox.status IN ('queued', 'deferred')
           RETURNING outbox.id, outbox.due_at""",
        (wait_hours, now, home_id),
    ).fetchall()
    for outbox_id, due_at in pending_alerts:
        if not isinstance(outbox_id, UUID) or not isinstance(due_at, datetime):
            raise RuntimeError("Postgres returned an invalid package alert schedule")
        connection.execute(
            """UPDATE app.worker_jobs SET run_at = %s, updated_at = %s
               WHERE kind = 'condition_alert_delivery' AND status = 'queued'
                 AND idempotency_key = %s""",
            (due_at, now, f"condition-alert:{outbox_id}"),
        )


def set_package_wait_hours(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    wait_hours: int,
    now: datetime,
) -> list[dict[str, object]]:
    """Apply a confirmed package wait window and reschedule pending open alerts."""
    if wait_hours < 1 or wait_hours > 24:
        raise ChangeApplicationError("VALIDATION", "package_wait_hours must be between 1 and 24")
    targets = update_home(connection, home_id, {"package_wait_hours": wait_hours}, now)
    reschedule_open_package_alerts(connection, home_id, wait_hours, now)
    return targets
