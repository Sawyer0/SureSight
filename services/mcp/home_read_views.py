"""Fixed SQL views and bounded text rendering for home_read."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from services.mcp.home_read_pagination import decode_cursor, decode_time_cursor

from suresight_core.authz.session_tokens import SessionClaims


def view_rows(
    cursor: Cursor[dict[str, object]],
    home_id: UUID,
    view: str,
    since: datetime | None,
    limit: int,
    page_cursor: str | None,
) -> list[dict[str, object]]:
    """Run only fixed, role-filtered SQL statements for supported views."""
    decoded_cursor = decode_cursor(page_cursor, view)
    if view == "overview":
        cursor.execute(
            "SELECT short_ref, name, is_online, battery_pct, lens_strikes, last_seen_at, "
            "power_source, encryption_mode FROM app.devices WHERE home_id = %s "
            "AND (%s::text IS NULL OR short_ref > %s) ORDER BY short_ref LIMIT %s",
            (home_id, decoded_cursor, decoded_cursor, limit + 1),
        )
    elif view == "circle":
        cursor.execute(
            "SELECT short_ref, display_name, role, invite_status, gets, channels "
            "FROM app.members WHERE home_id = %s "
            "AND (%s::text IS NULL OR short_ref > %s) ORDER BY short_ref LIMIT %s",
            (home_id, decoded_cursor, decoded_cursor, limit + 1),
        )
    elif view == "changes":
        decoded_since, change_id = decode_time_cursor(decoded_cursor)
        cursor.execute(
            "SELECT change.id::text AS page_id, change.short_ref, change.change_type, "
            "change.detail, change.created_at, "
            "change.reversed_by_id IS NOT NULL AS undone, member.display_name "
            "FROM app.change_log AS change JOIN app.members AS member "
            "ON member.id = change.actor_member_id WHERE change.home_id = %s "
            "AND (%s::timestamptz IS NULL OR change.created_at >= %s) "
            "AND (%s::timestamptz IS NULL OR (change.created_at, change.id) < (%s, %s::uuid)) "
            "ORDER BY change.created_at DESC, change.id DESC LIMIT %s",
            (home_id, since, since, decoded_since, decoded_since, change_id, limit + 1),
        )
    elif view == "events":
        decoded_since, event_id = decode_time_cursor(decoded_cursor)
        cursor.execute(
            "WITH events AS ("
            "SELECT short_ref AS event_ref, kind AS event_type, status, "
            "scheduled_for AS occurred_at, 'check_in:' || id::text AS page_id, "
            "'check_in'::text AS source_type, NULL::text AS event_subtype "
            "FROM app.check_ins WHERE home_id = %s "
            "UNION ALL SELECT short_ref, reason, status, created_at, 'emergency:' || id::text, "
            "'emergency'::text, NULL::text FROM app.emergencies WHERE home_id = %s "
            "UNION ALL SELECT 'job-' || id::text, kind, status, created_at, 'job:' || id::text, "
            "CASE WHEN kind IN ('camera_look', 'nightly_sweep') THEN 'camera_job' "
            "ELSE 'worker_job' END::text, NULL::text "
            "FROM app.worker_jobs WHERE home_id = %s AND kind IN "
            "('camera_look', 'nightly_sweep', 'storm_check') "
            "UNION ALL SELECT COALESCE(device.short_ref, 'ring-event'), activity.event_type, "
            "'reported'::text, activity.occurred_at, 'ring:' || activity.id::text, "
            "activity.source_type, activity.event_subtype "
            "FROM app.home_activity_events AS activity LEFT JOIN app.devices AS device "
            "ON device.id = activity.device_id AND device.home_id = activity.home_id "
            "WHERE activity.home_id = %s "
            "UNION ALL SELECT COALESCE(device.short_ref, sensor.sensor_kind), "
            "sensor.sensor_kind, transition.from_state || ' -> ' || transition.to_state, "
            "transition.occurred_at, 'sensor:' || transition.id::text, "
            "'sensor_transition'::text, NULL::text "
            "FROM app.alexa_virtual_sensor_transitions AS transition "
            "JOIN app.alexa_virtual_sensors AS sensor ON sensor.id = transition.sensor_id "
            "LEFT JOIN app.devices AS device ON device.id = sensor.device_id "
            "AND device.home_id = sensor.home_id WHERE transition.home_id = %s) "
            "SELECT event_ref, event_type, status, occurred_at, page_id, source_type, "
            "event_subtype FROM events "
            "WHERE (%s::timestamptz IS NULL OR occurred_at >= %s) "
            "AND (%s::timestamptz IS NULL OR (occurred_at, page_id) < (%s, %s)) "
            "ORDER BY occurred_at DESC, page_id DESC LIMIT %s",
            (
                home_id,
                home_id,
                home_id,
                home_id,
                home_id,
                since,
                since,
                decoded_since,
                decoded_since,
                event_id,
                limit + 1,
            ),
        )
    elif view == "setup":
        cursor.execute(
            "SELECT setup.item, setup.complete FROM (VALUES "
            "('ring_link', EXISTS (SELECT 1 FROM app.ring_links "
            "WHERE home_id = %s AND status = 'active')), "
            "('camera', EXISTS (SELECT 1 FROM app.devices WHERE home_id = %s)), "
            "('person_at_home', EXISTS (SELECT 1 FROM app.members WHERE home_id = %s "
            "AND is_person_at_home IS TRUE AND invite_status = 'accepted')), "
            "('check_ins', (SELECT checkins_enabled FROM app.homes WHERE id = %s)), "
            "('weather_location', EXISTS (SELECT 1 FROM app.homes WHERE id = %s "
            "AND weather_location_source IS NOT NULL AND weather_location_geoid IS NOT NULL))"
            ") AS setup(item, complete)",
            (home_id, home_id, home_id, home_id, home_id),
        )
    elif view == "settings":
        return []
    else:
        raise ValueError(f"Unsupported home view: {view}")
    return [dict(row) for row in cursor.fetchall()]


def render_view(
    name: str,
    view: str,
    home: dict[str, object],
    rows: list[dict[str, object]],
    detail: str,
    next_cursor: str | None,
) -> str:
    """Render bounded Markdown with short references and no secrets."""
    if view == "settings":
        return (
            f"{name}: check-in {home['checkin_time_local']} "
            f"({home['checkin_wait_minutes']} min wait); "
            f"away until {home['away_until'] or 'not away'}; "
            f"media photos {home['media_photos_enabled']}; "
            f"clips {home['media_clips_enabled']}; "
            f"look-in {'paused' if home['look_in_paused'] else 'available'}."
        )
    if view == "overview":
        lines = [
            f"{row['name']} ({row['short_ref']}): "
            f"{'online' if row['is_online'] else 'offline'}, lens strikes {row['lens_strikes']}, "
            f"battery {row['battery_pct'] if row['battery_pct'] is not None else 'unknown'}"
            for row in rows
        ]
        if detail == "full":
            lines.extend(
                f"  Power: {row['power_source']}; encryption: {row['encryption_mode']}; "
                f"last seen: {row['last_seen_at'] or 'unknown'}"
                for row in rows
            )
    elif view == "circle":
        lines = [
            f"{row['display_name']} ({row['short_ref']}): {row['role']}, {row['invite_status']}"
            for row in rows
        ]
        if detail == "full":
            lines.extend(
                f"  Gets: {', '.join(_string_list(row['gets']))}; "
                f"channels: {', '.join(_string_list(row['channels']))}"
                for row in rows
            )
    elif view == "setup":
        lines = [
            f"{row['item']}: {'complete' if row['complete'] else 'needs setup'}" for row in rows
        ]
    elif view == "changes":
        lines = [
            f"{row['short_ref']}: {row['change_type']} by {row['display_name']} "
            f"({'undone' if row['undone'] else 'active'}) at {row['created_at']}"
            for row in rows
        ]
    else:
        lines = [_render_activity_row(row) for row in rows]
    if not lines:
        return f"{name}: no {view} entries found."
    if detail == "full" and view != "events":
        return "\n".join(lines)
    rendered = "\n".join(lines)
    return f"{rendered}\nnext_cursor: {next_cursor}" if next_cursor else rendered


def _render_activity_row(row: dict[str, object]) -> str:
    """Keep provider reports, sensor changes, and camera jobs distinct."""
    source_type = row.get("source_type")
    event_ref = row["event_ref"]
    occurred_at = row["occurred_at"]
    event_type = row["event_type"]
    if source_type == "ring_event":
        subtype = row.get("event_subtype")
        subtype_text = (
            f" subtype {subtype}" if isinstance(subtype, str) else " (subtype unavailable)"
        )
        return f"Ring reported {event_type}{subtype_text} at {occurred_at} [{event_ref}]."
    if source_type == "sensor_transition":
        return f"Sensor {event_ref} ({event_type}) changed {row['status']} at {occurred_at}."
    if source_type == "camera_job":
        return f"Camera job {event_type} ({row['status']}) recorded at {occurred_at} [{event_ref}]."
    return f"{event_type} ({row['status']}) at {occurred_at} [{event_ref}]"


def available_home_names(
    pool: ConnectionPool[Connection[dict[str, object]]], claims: SessionClaims
) -> list[str]:
    """List only homes the verified user belongs to when home selection is invalid."""
    if claims.user_id is None:
        if claims.home_id is None:
            return []
        with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT name FROM app.homes WHERE id = %s", (claims.home_id,))
            row = cursor.fetchone()
        return [str(row["name"])] if row is not None else []
    with pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            "SELECT home.name FROM app.homes AS home JOIN app.members AS member "
            "ON member.home_id = home.id WHERE member.user_id = %s "
            "AND member.invite_status = 'accepted' ORDER BY home.name",
            (claims.user_id,),
        )
        rows = cursor.fetchall()
    return [str(row["name"]) for row in rows]


def _string_list(value: object) -> list[str]:
    """Validate database string arrays before rendering them."""
    if not isinstance(value, list):
        raise RuntimeError("Postgres returned an invalid string array")
    items = cast(list[object], value)
    if any(not isinstance(item, str) for item in items):
        raise RuntimeError("Postgres returned an invalid string array")
    return [item for item in items if isinstance(item, str)]
