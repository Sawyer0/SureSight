"""Device changes for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_values import uuid_from_text
from suresight_core.changes.target_rows import resolve_member, select_target_row, update_target_row
from suresight_core.checkins.consent import (
    look_in_consent_active,
    virtual_sensor_consent_active,
)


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


def update_camera_event_checks(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    """Apply independently approved, consent-gated event visual-check rules."""
    before = select_target_row(connection, "devices", home_id, device_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The camera is not in this home")
    updates: dict[str, object] = {}
    feature_settings = (
        (
            "human_event_check",
            "human_event_check_enabled",
            "human_event_check_notify",
            "human_event_check_notify_member_ids",
        ),
        (
            "vehicle_event_check",
            "vehicle_event_check_enabled",
            "vehicle_event_check_notify",
            "vehicle_event_check_notify_member_ids",
        ),
    )
    for setting_name, enabled_field, input_recipient_field, recipient_field in feature_settings:
        enabled = _event_check_boolean(params, before, enabled_field)
        recipients = _event_check_recipients(
            connection,
            home_id,
            params,
            before,
            input_recipient_field,
            recipient_field,
        )
        if enabled:
            if not look_in_consent_active(connection, home_id):
                raise ChangeApplicationError(
                    "CONSENT_REQUIRED", "An active, unpaused look-in consent is required"
                )
            if not recipients:
                raise ChangeApplicationError(
                    "VALIDATION", f"{setting_name} requires at least one notification recipient"
                )
            _validate_event_check_recipients(connection, home_id, recipients)
        if enabled_field in params:
            updates[enabled_field] = enabled
        if input_recipient_field in params:
            updates[recipient_field] = recipients
    return update_target_row(
        connection,
        "devices",
        home_id,
        device_id,
        updates,
        now=now,
        before=before,
    )


def _event_check_boolean(
    params: Mapping[str, object], before: Mapping[str, object], field: str
) -> bool:
    value = params.get(field, before.get(field))
    if type(value) is not bool:
        raise ChangeApplicationError("CONFLICT", f"The stored {field} setting is invalid")
    return value


def _event_check_recipients(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    before: Mapping[str, object],
    input_field: str,
    stored_field: str,
) -> list[UUID]:
    if input_field in params:
        value = params[input_field]
        if not isinstance(value, list):
            raise ChangeApplicationError("VALIDATION", f"{input_field} is invalid")
        references = cast(list[object], value)
        return [
            resolve_member(connection, home_id, item)
            if isinstance(item, str)
            else _invalid_event_recipient(input_field)
            for item in references
        ]
    value = before.get(stored_field)
    if not isinstance(value, list):
        raise ChangeApplicationError("CONFLICT", f"The stored {stored_field} setting is invalid")
    recipients: list[UUID] = []
    for item in cast(list[object], value):
        if isinstance(item, UUID):
            recipients.append(item)
        elif isinstance(item, str):
            recipients.append(uuid_from_text(item))
        else:
            raise ChangeApplicationError(
                "CONFLICT", f"The stored {stored_field} setting is invalid"
            )
    return recipients


def _invalid_event_recipient(field: str) -> UUID:
    raise ChangeApplicationError("VALIDATION", f"{field} contains an invalid member reference")


def _validate_event_check_recipients(
    connection: Connection[tuple[object, ...]], home_id: UUID, recipients: list[UUID]
) -> None:
    rows = connection.execute(
        """SELECT id, role, can_look_in FROM app.members
           WHERE home_id = %s AND id = ANY(%s) AND invite_status = 'accepted'
           FOR SHARE""",
        (home_id, recipients),
    ).fetchall()
    if {row[0] for row in rows} != set(recipients) or any(
        row[1] != "holder" and row[2] is not True for row in rows
    ):
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "Event-check recipients require an accepted look-in grant"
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
    """Apply account-holder camera preferences and audit verified session identity."""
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
        or type(actor[2]) is not bool
    ):
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "An active account-holder session is required"
        )
    snapshots = update_camera_virtual_sensors(connection, home_id, device_id, params, now)
    connection.execute(
        """INSERT INTO app.direct_action_audit (
               home_id, actor_member_id, actor_user_id, actor_role,
               actor_is_person_at_home, action_type, detail
           ) VALUES (%s, %s, %s, 'holder', %s, 'set_camera_virtual_sensors', %s)""",
        (home_id, actor_member_id, actor_user_id, actor[2], Jsonb({"targets": snapshots})),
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
