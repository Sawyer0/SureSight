"""Authenticated summary endpoint for the member's active home."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from services.api.authentication import trusted_user_id
from services.api.settings import Settings


def register_home_status_route(app: FastAPI, settings: Settings) -> None:
    """Register the compact home summary consumed by the companion UI."""
    app.add_api_route("/home/status", _home_status_endpoint(settings), methods=["GET"])


def _home_status_endpoint(settings: Settings) -> Callable[[Request], dict[str, object]]:
    def get_home_status(request: Request) -> dict[str, object]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            home_id = _active_home_id(conn, user_id)
            return _home_status_payload(conn, home_id, now)

    return get_home_status


def _active_home_id(conn: Connection[tuple[object, ...]], user_id: UUID) -> UUID:
    row = conn.execute(
        """
        SELECT home.id
        FROM app.members AS member
        JOIN app.homes AS home ON home.id = member.home_id
        WHERE member.user_id = %s AND member.invite_status = 'accepted'
        ORDER BY CASE member.role
            WHEN 'person_at_home' THEN 0
            WHEN 'holder' THEN 1
            WHEN 'manager' THEN 2
            ELSE 3
        END, home.created_at, home.id
        LIMIT 1
        """,
        (user_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="No active home was found")
    if not isinstance(row[0], UUID):
        raise RuntimeError("Postgres returned an invalid home ID")
    return row[0]


def _home_status_payload(
    conn: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> dict[str, object]:
    home = conn.execute("SELECT timezone FROM app.homes WHERE id = %s", (home_id,)).fetchone()
    if home is None or not isinstance(home[0], str):
        raise HTTPException(status_code=404, detail="Home was not found")
    check_in = conn.execute(
        """SELECT status, scheduled_for FROM app.check_ins
           WHERE home_id = %s AND kind = 'daily'
           ORDER BY scheduled_for DESC LIMIT 1""",
        (home_id,),
    ).fetchone()
    emergency = conn.execute(
        """SELECT EXISTS (
               SELECT 1 FROM app.emergencies
               WHERE home_id = %s AND status IN ('open', 'claimed')
           )""",
        (home_id,),
    ).fetchone()
    ring = conn.execute(
        "SELECT status FROM app.ring_links WHERE home_id = %s", (home_id,)
    ).fetchone()
    checkin_status, scheduled_for = _checkin_summary(check_in, now)
    return {
        "homeId": str(home_id),
        "timezone": home[0],
        "checkin": {
            "status": checkin_status,
            "scheduledFor": scheduled_for.isoformat() if scheduled_for else None,
        },
        "emergency": {"active": emergency is not None and emergency[0] is True},
        "ring": {"status": _ring_status(ring)},
        "packageWaiting": package_waiting_summary(conn, home_id, now),
    }


def package_waiting_summary(
    conn: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> dict[str, object]:
    consent_row = conn.execute(
        """SELECT EXISTS (
               SELECT 1 FROM app.home_consents
               WHERE home_id = %s AND purpose = 'virtual_sensors' AND revoked_at IS NULL
           )""",
        (home_id,),
    ).fetchone()
    if consent_row is None or type(consent_row[0]) is not bool:
        raise RuntimeError("Postgres returned invalid virtual-sensor consent status")
    rows = conn.execute(
        """SELECT package_crop_bbox IS NOT NULL, package_last_confirmed_at,
                  package_watch_enabled_at, package_last_look_outcome
           FROM app.devices WHERE home_id = %s AND package_watch_enabled IS TRUE
           ORDER BY id""",
        (home_id,),
    ).fetchall()
    if not rows:
        return {"enabled": False, "status": "disabled"}
    if not consent_row[0]:
        return {"enabled": True, "status": "consent_required"}
    status = _configured_package_status(rows, now)
    if status != "ready":
        return {"enabled": True, "status": status}
    sensor_row = conn.execute(
        """SELECT current_state FROM app.alexa_virtual_sensors
           WHERE home_id = %s AND device_id IS NULL AND sensor_kind = 'package_waiting'""",
        (home_id,),
    ).fetchone()
    if sensor_row is None:
        return {"enabled": True, "status": "checking"}
    if sensor_row[0] == "NOT_DETECTED":
        return {"enabled": True, "status": "waiting"}
    if sensor_row[0] == "DETECTED":
        return {"enabled": True, "status": "clear"}
    raise RuntimeError("Postgres returned an invalid Package Waiting sensor state")


def _configured_package_status(rows: Sequence[tuple[object, ...]], now: datetime) -> str:
    stale = False
    for has_crop, last_confirmed, enabled_at, last_outcome in rows:
        if type(has_crop) is not bool:
            raise RuntimeError("Postgres returned invalid package crop configuration")
        if not has_crop:
            return "setup_required"
        if last_confirmed is not None and not isinstance(last_confirmed, datetime):
            raise RuntimeError("Postgres returned an invalid package confirmation timestamp")
        if enabled_at is not None and not isinstance(enabled_at, datetime):
            raise RuntimeError("Postgres returned an invalid package enablement timestamp")
        if last_outcome is not None and not isinstance(last_outcome, str):
            raise RuntimeError("Postgres returned an invalid package look outcome")
        anchor = last_confirmed or enabled_at
        if anchor is None:
            raise RuntimeError("Enabled package watch has no confirmation time anchor")
        stale = stale or last_outcome == "CANT_CONFIRM" or now >= anchor + timedelta(hours=24)
    return "cant_confirm" if stale else "ready"


def _checkin_summary(row: tuple[object, ...] | None, now: datetime) -> tuple[str, datetime | None]:
    if row is None:
        return "none", None
    status, raw_scheduled_for = row
    scheduled_for = raw_scheduled_for if isinstance(raw_scheduled_for, datetime) else None
    if status == "confirmed":
        return "okay", scheduled_for
    if status == "missed":
        return "missed", scheduled_for
    if status in {"scheduled", "prompted"} and (scheduled_for is None or scheduled_for <= now):
        return "due", scheduled_for
    return "none", scheduled_for


def _ring_status(row: tuple[object, ...] | None) -> str:
    if row is None:
        return "unlinked"
    if row[0] not in {"active", "broken", "unlinked"}:
        raise RuntimeError("Postgres returned an invalid Ring link status")
    return str(row[0])
