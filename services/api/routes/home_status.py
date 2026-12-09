"""Authenticated summary endpoint for the member's active home."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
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
        "timezone": home[0],
        "checkin": {
            "status": checkin_status,
            "scheduledFor": scheduled_for.isoformat() if scheduled_for else None,
        },
        "emergency": {"active": emergency is not None and emergency[0] is True},
        "ring": {"status": _ring_status(ring)},
    }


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
