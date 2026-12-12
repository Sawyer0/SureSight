"""Change dispatch for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_values import (
    boolean_param,
    string_list_param,
    string_param,
    uuid_from_text,
)
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.device_changes import (
    update_camera_event_checks,
    update_camera_virtual_sensors,
    update_device,
)
from suresight_core.changes.home_changes import set_daily_check_in, set_storm_check, update_home
from suresight_core.changes.home_jobs import create_export, create_watch, queue_ring_unlink
from suresight_core.changes.invitation_changes import create_invitation
from suresight_core.changes.member_changes import (
    remove_member,
    set_escalation_order,
    set_manager,
    set_person_at_home,
    update_member,
    update_member_fields,
)
from suresight_core.changes.target_rows import resolve_device, resolve_member
from suresight_core.ring.crypto import TokenKeyring


def apply_change(
    connection: Connection[tuple[object, ...]],
    *,
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
    invitation_keyring: TokenKeyring | None,
    request_id: str | None = None,
) -> tuple[list[dict[str, object]], bool]:
    member_result = apply_member_change(
        connection, confirmation, kind, params, now, invitation_keyring, request_id
    )
    if member_result is not None:
        return member_result
    home_result = apply_home_change(connection, confirmation.home_id, kind, params, now)
    if home_result is not None:
        return home_result
    device_result = apply_device_change(connection, confirmation, kind, params, now)
    if device_result is not None:
        return device_result
    if kind == "export_data":
        return create_export(connection, confirmation, now, request_id), False
    if kind == "delete_all_data":
        return queue_ring_unlink(connection, confirmation, params, now, request_id), False
    raise ChangeApplicationError("VALIDATION", "The change type has no V1 target handler")


def apply_member_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
    invitation_keyring: TokenKeyring | None,
    request_id: str | None = None,
) -> tuple[list[dict[str, object]], bool] | None:
    if kind == "invite_person_at_home":
        return (
            create_invitation(
                connection,
                confirmation,
                params,
                "circle_member",
                True,
                now,
                invitation_keyring,
                request_id,
            ),
            True,
        )
    if kind == "invite_member":
        return (
            create_invitation(
                connection,
                confirmation,
                params,
                "circle_member",
                False,
                now,
                invitation_keyring,
                request_id,
            ),
            True,
        )
    if kind == "update_member":
        return update_member(connection, confirmation.home_id, params, now), True
    if kind == "remove_member":
        target_id = resolve_action_member(connection, confirmation, params, self_only=False)
        return remove_member(
            connection,
            confirmation.home_id,
            confirmation.actor_member_id,
            confirmation.actor_role,
            confirmation.actor_is_person_at_home,
            target_id,
            now,
        ), True
    if kind in {"set_manager", "set_person_at_home"}:
        return _apply_membership_role_change(connection, confirmation, kind, params, now)
    if kind == "set_escalation_order":
        return set_escalation_order(connection, confirmation.home_id, params, now), True
    if kind == "set_daily_check_in":
        return set_daily_check_in(connection, confirmation.home_id, params, now), True
    if kind == "set_look_in_access":
        return update_member_fields(
            connection,
            confirmation.home_id,
            resolve_member(connection, confirmation.home_id, string_param(params, "member_id")),
            "members",
            {"can_look_in": boolean_param(params, "allowed")},
            excluded_roles={"holder"} if boolean_param(params, "allowed") else set(),
            now=now,
        ), True
    if kind == "set_alert_preferences":
        target_id = resolve_action_member(connection, confirmation, params, self_only=True)
        return update_member_fields(
            connection,
            confirmation.home_id,
            target_id,
            "members",
            {
                "channels": cast(list[str], params["channels"]),
                "quiet_hours": params["quiet_hours"],
            },
            now=now,
        ), True
    return None


def _apply_membership_role_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
) -> tuple[list[dict[str, object]], bool]:
    if kind == "set_manager":
        target_id = resolve_member(
            connection, confirmation.home_id, string_param(params, "member_id")
        )
        return (
            set_manager(
                connection,
                confirmation.home_id,
                target_id,
                boolean_param(params, "is_manager"),
                now,
            ),
            True,
        )
    target_id = resolve_member(connection, confirmation.home_id, string_param(params, "member_id"))
    return (
        set_person_at_home(
            connection,
            confirmation.home_id,
            confirmation.actor_member_id,
            confirmation.actor_role,
            target_id,
            boolean_param(params, "is_person_at_home"),
            now,
        ),
        True,
    )


def resolve_action_member(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    *,
    self_only: bool,
) -> UUID:
    target_id = resolve_member(connection, confirmation.home_id, string_param(params, "member_id"))
    if target_id != confirmation.actor_member_id and (
        self_only or confirmation.actor_role not in {"holder", "manager"}
    ):
        action = "change their own alert preferences" if self_only else "remove themselves"
        raise ChangeApplicationError("FORBIDDEN_ROLE", f"Members can only {action}")
    return target_id


def apply_home_change(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
) -> tuple[list[dict[str, object]], bool] | None:
    if kind == "set_look_in_pause":
        return update_home(
            connection, home_id, {"look_in_paused": boolean_param(params, "paused")}, now
        ), True
    if kind == "set_media_sharing":
        photos = boolean_param(params, "photos")
        clips = boolean_param(params, "clips")
        return update_home(
            connection,
            home_id,
            {
                "media_sharing_enabled": photos or clips,
                "media_photos_enabled": photos,
                "media_clips_enabled": clips,
            },
            now,
        ), True
    if kind == "set_away":
        return update_home(
            connection,
            home_id,
            {"until": params.get("until"), "note": params.get("note")},
            now,
            include={"until", "note"},
            field_names={"until": "away_until", "note": "away_note"},
        ), True
    if kind == "set_nightly_sweep":
        updates: dict[str, object] = {
            "nightly_sweep_enabled": boolean_param(params, "enabled"),
            "nightly_sweep_notify_member_ids": [
                uuid_from_text(item) for item in string_list_param(params, "notify")
            ],
        }
        if "time" in params:
            updates["nightly_sweep_time_local"] = params["time"]
        return update_home(connection, home_id, updates, now), True
    if kind == "set_storm_check":
        return set_storm_check(connection, home_id, params, now), True
    return None


def apply_device_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
) -> tuple[list[dict[str, object]], bool] | None:
    if kind == "set_camera_checks":
        device_id = resolve_device(
            connection, confirmation.home_id, string_param(params, "device_id")
        )
        return update_device(
            connection, confirmation.home_id, device_id, boolean_param(params, "enabled"), now
        ), True
    if kind == "set_camera_virtual_sensors":
        device_id = resolve_device(
            connection, confirmation.home_id, string_param(params, "device_id")
        )
        return (
            update_camera_virtual_sensors(connection, confirmation.home_id, device_id, params, now),
            False,
        )
    if kind == "set_camera_event_checks":
        device_id = resolve_device(
            connection, confirmation.home_id, string_param(params, "device_id")
        )
        return update_camera_event_checks(
            connection, confirmation.home_id, device_id, params, now
        ), True
    if kind == "set_watch":
        return create_watch(connection, confirmation, params, now), True
    if kind == "undo":
        raise ChangeApplicationError("INVALID_FLOW", "Undo must use undo_change with its source ID")
    return None
