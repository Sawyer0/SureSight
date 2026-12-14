"""Verified account-holder camera preference updates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from suresight_core.domain.errors import SureSightError
from suresight_core.home_consents import virtual_sensor_consent_active


def apply_account_holder_camera_preferences(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    device_id: UUID,
    actor_member_id: UUID,
    actor_user_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> None:
    """Update package-camera settings directly for the verified account holder."""
    actor = connection.execute(
        """SELECT member.user_id, member.role, member.is_person_at_home,
                  home.holder_user_id
           FROM app.members AS member JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.id = %s AND member.home_id = %s
             AND member.invite_status = 'accepted' FOR SHARE OF member, home""",
        (actor_member_id, home_id),
    ).fetchone()
    if (
        actor is None
        or actor[0] != actor_user_id
        or actor[1] != "holder"
        or actor[3] != actor_user_id
    ):
        raise SureSightError("FORBIDDEN_ROLE", "An active account-holder session is required")

    camera = connection.execute(
        """SELECT package_watch_enabled, package_crop_bbox FROM app.devices
           WHERE id = %s AND home_id = %s FOR UPDATE""",
        (device_id, home_id),
    ).fetchone()
    if camera is None or type(camera[0]) is not bool:
        raise SureSightError("NOT_FOUND", "The camera is not in this home")
    updates = _settings_updates(connection, home_id, camera, params, now)
    if not updates:
        raise SureSightError("VALIDATION", "At least one camera setting is required")
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(name)) for name in updates
    )
    values = tuple(
        Jsonb(value) if name == "package_crop_bbox" and value is not None else value
        for name, value in updates.items()
    )
    row = connection.execute(
        sql.SQL(
            "UPDATE app.devices SET {}, updated_at = %s WHERE id = %s AND home_id = %s "
            "RETURNING to_jsonb(devices)"
        ).format(assignments),
        (*values, now, device_id, home_id),
    ).fetchone()
    if row is None:
        raise SureSightError("NOT_FOUND", "The camera is not in this home")
    connection.execute(
        """INSERT INTO app.direct_action_audit (
               home_id, actor_member_id, actor_user_id, actor_role,
               actor_is_person_at_home, action_type, detail
           ) VALUES (%s, %s, %s, 'holder', %s, 'set_camera_virtual_sensors', %s)""",
        (
            home_id,
            actor_member_id,
            actor_user_id,
            actor[2],
            Jsonb({"updated_fields": list(updates)}),
        ),
    )


def _settings_updates(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    camera: tuple[object, ...],
    params: Mapping[str, object],
    now: datetime,
) -> dict[str, object]:
    allowed = {"package_watch_enabled", "is_solar", "package_crop_bbox"}
    if not params or set(params) - allowed:
        raise SureSightError("VALIDATION", "Camera settings contain unsupported fields")
    updates: dict[str, object] = {}
    if "package_watch_enabled" in params:
        updates.update(_package_watch_updates(connection, home_id, camera, params, now))
    if "is_solar" in params:
        value = params["is_solar"]
        if type(value) is not bool:
            raise SureSightError("VALIDATION", "is_solar must be a boolean")
        updates["is_solar"] = value
    if "package_crop_bbox" in params:
        updates.update(_package_crop_updates(camera, params))
    return updates


def _package_watch_updates(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    camera: tuple[object, ...],
    params: Mapping[str, object],
    now: datetime,
) -> dict[str, object]:
    enabled = params["package_watch_enabled"]
    if type(enabled) is not bool:
        raise SureSightError("VALIDATION", "package_watch_enabled must be a boolean")
    if enabled:
        if not virtual_sensor_consent_active(connection, home_id):
            raise SureSightError("CONSENT_REQUIRED", "Account-holder camera consent is required")
        if params.get("package_crop_bbox", camera[1]) is None:
            raise SureSightError("VALIDATION", "A doorstep crop is required")
    updates: dict[str, object] = {"package_watch_enabled": enabled}
    if camera[0] != enabled:
        updates["package_watch_enabled_at"] = now if enabled else None
    return updates


def _package_crop_updates(
    camera: tuple[object, ...], params: Mapping[str, object]
) -> dict[str, object]:
    value = params["package_crop_bbox"]
    if value is not None:
        if not isinstance(value, list):
            raise SureSightError("VALIDATION", "The package crop is invalid")
        points = cast(list[object], value)
        if len(points) != 4 or any(type(item) is not float for item in points):
            raise SureSightError("VALIDATION", "The package crop is invalid")
    if value is None and camera[0] is True and params.get("package_watch_enabled") is not False:
        raise SureSightError("VALIDATION", "Disable package watch before clearing its crop")
    if value is not None:
        left, top, right, bottom = cast(list[float], value)
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise SureSightError("VALIDATION", "The package crop is invalid")
    return {
        "package_crop_bbox": value,
        "package_last_crop_digest": None,
        "package_consecutive_clear": 0,
    }
