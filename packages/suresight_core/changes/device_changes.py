"""Device changes for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.target_rows import select_target_row, update_target_row
from suresight_core.checkins.consent import virtual_sensor_consent_active


def update_device(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    enabled: bool,
    now: datetime,
) -> list[dict[str, object]]:
    return update_target_row(
        connection, "devices", home_id, device_id, {"checks_enabled": enabled}, now=now
    )


def update_camera_virtual_sensors(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    """Apply approved camera sensor settings and retain an auditable before image."""
    before = select_target_row(connection, "devices", home_id, device_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The camera is not in this home")
    updates = _camera_virtual_sensor_updates(connection, home_id, before, params, now)

    return update_target_row(
        connection,
        "devices",
        home_id,
        device_id,
        updates,
        now=now,
        before=before,
    )


def apply_resident_camera_preferences(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    device_id: UUID,
    actor_member_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    params: Mapping[str, object],
    now: datetime,
) -> None:
    """Apply resident-owned camera preferences and record the verified actor context."""
    actor = connection.execute(
        """SELECT user_id, role, is_person_at_home FROM app.members
           WHERE id = %s AND home_id = %s AND invite_status = 'accepted' FOR SHARE""",
        (actor_member_id, home_id),
    ).fetchone()
    if actor != (actor_user_id, actor_role, True):
        raise ChangeApplicationError("FORBIDDEN_ROLE", "An active resident membership is required")
    snapshots = update_camera_virtual_sensors(connection, home_id, device_id, params, now)
    connection.execute(
        """INSERT INTO app.direct_action_audit (
               home_id, actor_member_id, actor_user_id, actor_role,
               actor_is_person_at_home, action_type, detail
           ) VALUES (%s, %s, %s, %s, TRUE, 'set_camera_virtual_sensors', %s)""",
        (home_id, actor_member_id, actor_user_id, actor_role, Jsonb({"targets": snapshots})),
    )


def _camera_virtual_sensor_updates(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    before: dict[str, object],
    params: Mapping[str, object],
    now: datetime,
) -> dict[str, object]:
    updates: dict[str, object] = {}
    if "package_watch_enabled" in params:
        enabled = _boolean_setting(params, "package_watch_enabled")
        current_enabled = before.get("package_watch_enabled")
        if type(current_enabled) is not bool:
            raise ChangeApplicationError("CONFLICT", "The camera package setting is invalid")
        _validate_package_activation(connection, home_id, before, params, enabled)
        if enabled != current_enabled:
            updates["package_watch_enabled_at"] = now if enabled else None
        updates["package_watch_enabled"] = enabled
    if "is_solar" in params:
        updates["is_solar"] = _boolean_setting(params, "is_solar")
    if "package_crop_bbox" in params:
        crop_bbox = _package_crop_value(params["package_crop_bbox"])
        if before.get("package_watch_enabled") is True and crop_bbox is None:
            raise ChangeApplicationError(
                "VALIDATION", "Disable package watch before removing its crop"
            )
        updates["package_crop_bbox"] = crop_bbox
        if crop_bbox != before.get("package_crop_bbox"):
            updates["package_last_crop_digest"] = None
            updates["package_consecutive_clear"] = 0
    return updates


def _validate_package_activation(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    before: dict[str, object],
    params: Mapping[str, object],
    enabled: bool,
) -> None:
    if not enabled:
        return
    if not virtual_sensor_consent_active(connection, home_id):
        raise ChangeApplicationError(
            "CONSENT_PENDING", "Resident virtual-sensor consent is required"
        )
    crop = params.get("package_crop_bbox", before.get("package_crop_bbox"))
    if crop is None:
        raise ChangeApplicationError(
            "VALIDATION", "A package crop must be saved before package watch is enabled"
        )


def _boolean_setting(params: Mapping[str, object], name: str) -> bool:
    value = params[name]
    if type(value) is not bool:
        raise ChangeApplicationError("VALIDATION", f"{name} must be a boolean")
    return value


def _package_crop_value(value: object) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise ChangeApplicationError("VALIDATION", "The package crop is invalid")
    values = cast(list[object], value)
    if len(values) != 4 or any(type(item) is not float for item in values):
        raise ChangeApplicationError("VALIDATION", "The package crop is invalid")
    return cast(list[float], values)
