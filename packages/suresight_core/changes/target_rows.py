"""Target rows for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_audit import (
    redact_invitation_envelope,
    row_to_mapping,
    snapshot_row,
)


def update_target_row(
    connection: Connection[tuple[object, ...]],
    table: str,
    home_id: UUID,
    row_id: UUID,
    updates: Mapping[str, object],
    *,
    now: datetime,
    before: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    if not updates:
        raise ChangeApplicationError("VALIDATION", "The change contains no target fields")
    if table not in {"homes", "members", "devices"}:
        raise RuntimeError("The target table is not in the update allowlist")
    if before is None:
        before = select_target_row(connection, table, home_id, row_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The change target does not exist in this home")
    allowed = {
        "homes": {
            "checkin_days",
            "checkins_enabled",
            "checkin_time_local",
            "checkin_channel",
            "checkin_wait_minutes",
            "media_sharing_enabled",
            "media_photos_enabled",
            "media_clips_enabled",
            "away_until",
            "away_note",
            "look_in_paused",
            "nightly_sweep_enabled",
            "nightly_sweep_time_local",
            "nightly_sweep_notify_member_ids",
            "storm_check_enabled",
            "storm_check_notify_member_ids",
            "zip_code",
            "weather_latitude",
            "weather_longitude",
            "weather_location_source",
            "weather_location_geoid",
            "weather_location_county_geoid",
        },
        "members": {
            "gets",
            "escalation_rank",
            "role",
            "is_person_at_home",
            "invite_status",
            "can_look_in",
            "channels",
            "quiet_hours",
        },
        "devices": {
            "checks_enabled",
            "package_watch_enabled",
            "package_watch_enabled_at",
            "package_crop_bbox",
            "package_last_crop_digest",
            "package_consecutive_clear",
            "is_solar",
            "human_event_check_enabled",
            "human_event_check_notify_member_ids",
            "vehicle_event_check_enabled",
            "vehicle_event_check_notify_member_ids",
        },
    }[table]
    if not set(updates) <= allowed:
        raise RuntimeError("A target update includes a non-allowlisted column")
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(column)) for column in updates
    )
    scope, scope_params = target_scope(table, home_id, row_id)
    query = sql.SQL("UPDATE {} SET {}, updated_at = %s {} RETURNING to_jsonb({})").format(
        sql.Identifier("app", table), assignments, scope, sql.Identifier(table)
    )
    update_values = tuple(
        Jsonb(value)
        if column in {"quiet_hours", "package_crop_bbox"} and value is not None
        else value
        for column, value in updates.items()
    )
    row = connection.execute(query, (*update_values, now, *scope_params)).fetchone()
    if row is None:
        raise ChangeApplicationError("NOT_FOUND", "The change target does not exist in this home")
    after = row_to_mapping(row[0])
    return [snapshot_row(table, row_id, before, after)]


def select_target_row(
    connection: Connection[tuple[object, ...]], table: str, home_id: UUID, row_id: UUID
) -> dict[str, object] | None:
    if table not in {
        "homes",
        "members",
        "devices",
        "watches",
        "member_invitations",
        "data_exports",
    }:
        raise RuntimeError("The target table is not in the select allowlist")
    scope, scope_params = target_scope(table, home_id, row_id)
    query = sql.SQL("SELECT to_jsonb(target) FROM {} AS target {} FOR UPDATE").format(
        sql.Identifier("app", table), scope
    )
    row = connection.execute(query, scope_params).fetchone()
    if row is None:
        return None
    selected = row_to_mapping(row[0])
    if table == "member_invitations":
        return redact_invitation_envelope(selected)
    return selected


def resolve_device(
    connection: Connection[tuple[object, ...]], home_id: UUID, reference: str
) -> UUID:
    try:
        candidate = UUID(reference)
    except ValueError:
        candidate = None
    row = connection.execute(
        """
        SELECT id FROM app.devices
        WHERE home_id = %s AND is_camera IS TRUE
          AND (short_ref = %s OR id = %s)
        FOR UPDATE
        """,
        (home_id, reference, candidate),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise ChangeApplicationError("NOT_FOUND", "The camera is not in this home")
    return row[0]


def resolve_member(
    connection: Connection[tuple[object, ...]], home_id: UUID, reference: str
) -> UUID:
    row = connection.execute(
        """
        SELECT id FROM app.members
        WHERE home_id = %s AND short_ref = %s
        FOR UPDATE
        """,
        (home_id, reference),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise ChangeApplicationError("NOT_FOUND", "The member reference is not in this home")
    return row[0]


def target_scope(table: str, home_id: UUID, row_id: UUID) -> tuple[sql.SQL, tuple[object, ...]]:
    if table == "homes":
        return sql.SQL("WHERE id = %s"), (row_id,)
    return sql.SQL("WHERE home_id = %s AND id = %s"), (home_id, row_id)
