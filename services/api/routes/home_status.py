"""Authenticated summary endpoint for the member's active home."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings

from suresight_core.home_consents import look_in_consent_active


class HomeNameUpdate(BaseModel):
    """Holder-selected display name for the active home."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: StrictStr = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if not name or len(name) > 80:
            raise ValueError("Home name must contain between 1 and 80 characters")
        return name


def register_home_status_route(app: FastAPI, settings: Settings) -> None:
    """Register the compact home summary consumed by the companion UI."""
    app.add_api_route("/home/status", _home_status_endpoint(settings), methods=["GET"])
    app.add_api_route(
        "/homes/{home_id}/name", _update_home_name_endpoint(settings), methods=["PUT"]
    )


def _home_status_endpoint(settings: Settings) -> Callable[[Request], dict[str, object]]:
    def get_home_status(request: Request) -> dict[str, object]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            home_id = _active_home_id(conn, user_id)
            return _home_status_payload(conn, home_id, now)

    return get_home_status


def _update_home_name_endpoint(
    settings: Settings,
) -> Callable[[UUID, HomeNameUpdate, Request], dict[str, str]]:
    def update_home_name(home_id: UUID, body: HomeNameUpdate, request: Request) -> dict[str, str]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            account_holder_member_id(connection, home_id, user_id)
            connection.execute(
                "UPDATE app.homes SET name = %s, updated_at = %s WHERE id = %s",
                (body.name, datetime.now(UTC), home_id),
            )
        return {"name": body.name}

    return update_home_name


def _active_home_id(conn: Connection[tuple[object, ...]], user_id: UUID) -> UUID:
    row = conn.execute(
        """
        SELECT home.id
        FROM app.members AS member
        JOIN app.homes AS home ON home.id = member.home_id
        WHERE member.user_id = %s AND member.role = 'holder'
          AND home.holder_user_id = member.user_id AND member.invite_status = 'accepted'
        ORDER BY home.created_at, home.id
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
    home = conn.execute("SELECT name, timezone FROM app.homes WHERE id = %s", (home_id,)).fetchone()
    if home is None or not isinstance(home[0], str) or not isinstance(home[1], str):
        raise HTTPException(status_code=404, detail="Home was not found")
    ring = conn.execute(
        "SELECT status FROM app.ring_links WHERE home_id = %s", (home_id,)
    ).fetchone()
    return {
        "homeId": str(home_id),
        "name": home[0],
        "timezone": home[1],
        "ring": {"status": _ring_status(ring)},
        "packageWaiting": package_waiting_summary(conn, home_id, now),
    }


def package_waiting_summary(
    conn: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> dict[str, object]:
    camera_consent = look_in_consent_active(conn, home_id)
    rows = conn.execute(
        """SELECT package_last_confirmed_at, package_watch_enabled_at,
                  package_last_look_outcome, package_present
           FROM app.devices WHERE home_id = %s AND is_camera IS TRUE
             AND package_watch_enabled IS TRUE
           ORDER BY id""",
        (home_id,),
    ).fetchall()
    if not rows:
        return {"enabled": False, "status": "disabled"}
    if not camera_consent:
        return {"enabled": True, "status": "consent_required"}
    status = _configured_package_status(rows, now)
    if status != "ready":
        return {"enabled": True, "status": status}
    package_states = [row[3] for row in rows]
    if any(type(present) is not bool for present in package_states):
        raise RuntimeError("Postgres returned an invalid Package Waiting camera state")
    if any(package_states):
        return {"enabled": True, "status": "waiting"}
    if not all(row[0] is not None or row[2] in {"PACKAGE_PRESENT", "NO_PACKAGE"} for row in rows):
        return {"enabled": True, "status": "checking"}
    return {"enabled": True, "status": "clear"}


def _configured_package_status(rows: Sequence[tuple[object, ...]], now: datetime) -> str:
    stale = False
    for row in rows:
        last_confirmed, enabled_at, last_outcome = row[:3]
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


def _ring_status(row: tuple[object, ...] | None) -> str:
    if row is None:
        return "unlinked"
    if row[0] not in {"active", "broken", "unlinked"}:
        raise RuntimeError("Postgres returned an invalid Ring link status")
    return str(row[0])
