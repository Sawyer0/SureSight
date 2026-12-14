"""Account-holder Package Waiting controls."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, Request
from psycopg import connect
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings

from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.channels.condition_alerts import resolve_condition_alert
from suresight_core.jobs.ids import new_ulid


def register_package_waiting_clear_route(app: FastAPI, settings: Settings) -> None:
    """Register the account-holder action for clearing active Package Waiting state."""
    app.add_api_route(
        "/homes/{home_id}/package-watch/clear",
        clear_package_waiting_endpoint(settings),
        methods=["POST"],
    )


def clear_package_waiting_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, object]]:
    """Let only the verified account holder clear active Package Waiting state."""

    def clear_package_waiting(home_id: UUID, request: Request) -> dict[str, object]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            account_holder_member_id(connection, home_id, user_id)
            rows = connection.execute(
                """UPDATE app.devices
                   SET package_present = FALSE, package_consecutive_clear = 0,
                       package_last_confirmed_at = %s, package_present_signature = NULL,
                       package_incident_id = NULL, package_followup_pair_count = 0,
                       updated_at = %s
                   WHERE home_id = %s AND package_watch_enabled IS TRUE
                     AND is_camera IS TRUE
                     AND package_present IS TRUE
                   RETURNING id""",
                (now, now, home_id),
            ).fetchall()
            if not rows:
                return {"status": "unchanged", "cameras_cleared": 0}
            if any(not isinstance(row[0], UUID) for row in rows):
                raise RuntimeError("Postgres returned an invalid cleared package camera ID")
            for (device_id,) in rows:
                if not isinstance(device_id, UUID):
                    raise RuntimeError("Postgres returned an invalid cleared package camera ID")
                resolve_condition_alert(
                    connection,
                    home_id=home_id,
                    device_id=device_id,
                    condition="package_waiting",
                    body="Package Waiting was cleared in SureSight.",
                    due_at=now,
                    now=now,
                )
            active = connection.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM app.devices WHERE home_id = %s AND is_camera IS TRUE
                         AND package_watch_enabled IS TRUE AND package_present IS TRUE
                   )""",
                (home_id,),
            ).fetchone()
            if active is None or type(active[0]) is not bool:
                raise RuntimeError("Postgres returned an invalid Package Waiting roll-up state")
            update_virtual_sensor(
                connection,
                home_id=home_id,
                sensor_kind="package_waiting",
                state="NOT_DETECTED" if active[0] else "DETECTED",
                now=now,
                request_id=new_ulid(),
            )
        return {"status": "cleared", "cameras_cleared": len(rows)}

    return clear_package_waiting
