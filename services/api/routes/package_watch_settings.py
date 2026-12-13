"""Account-holder camera virtual-sensor settings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, StrictBool
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.settings import Settings

from suresight_core.alexa.smart_home_store import update_virtual_sensor
from suresight_core.changes.device_changes import apply_account_holder_camera_preferences
from suresight_core.channels.condition_alerts import resolve_condition_alert
from suresight_core.checkins.consent import virtual_sensor_consent_active
from suresight_core.jobs.ids import new_ulid


class PackageCameraSettingsInput(BaseModel):
    """Only setting values are accepted; target identity comes from the route and session."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    package_watch_enabled: StrictBool | None = None
    is_solar: StrictBool | None = None
    package_crop_bbox: list[float] | None = None


def register_package_camera_settings_routes(app: FastAPI, settings: Settings) -> None:
    """Register direct, verified account-holder camera settings."""
    app.add_api_route(
        "/homes/{home_id}/package-watch/cameras/{device_id}",
        package_camera_settings_endpoint(settings),
        methods=["PATCH"],
    )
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


def package_camera_settings_endpoint(
    settings: Settings,
) -> Callable[[UUID, UUID, PackageCameraSettingsInput, Request], dict[str, str]]:
    def update_camera_settings(
        home_id: UUID,
        device_id: UUID,
        body: PackageCameraSettingsInput,
        request: Request,
    ) -> dict[str, str]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        params = body.model_dump(exclude_unset=True)
        if not params:
            raise HTTPException(status_code=422, detail="At least one camera setting is required")
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            member_id = account_holder_member_id(connection, home_id, user_id)
            short_ref, current_enabled, current_crop = _camera_settings_state(
                connection, home_id, device_id
            )
            _validate_camera_settings(
                connection,
                home_id,
                current_enabled,
                current_crop,
                params,
            )
            params["device_id"] = short_ref
            apply_account_holder_camera_preferences(
                connection,
                home_id=home_id,
                device_id=device_id,
                actor_member_id=member_id,
                actor_user_id=user_id,
                params=params,
                now=now,
            )
        return {"status": "applied"}

    return update_camera_settings


def _camera_settings_state(
    connection: Connection[tuple[object, ...]], home_id: UUID, device_id: UUID
) -> tuple[str, bool, object]:
    row = connection.execute(
        """SELECT short_ref, package_watch_enabled, package_crop_bbox FROM app.devices
           WHERE home_id = %s AND id = %s AND is_camera IS TRUE FOR UPDATE""",
        (home_id, device_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Camera was not found in this home")
    if not isinstance(row[0], str) or type(row[1]) is not bool:
        raise RuntimeError("Postgres returned invalid camera settings")
    return row[0], row[1], row[2]


def _validate_camera_settings(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    current_enabled: bool,
    current_crop: object,
    params: dict[str, object],
) -> None:
    enabled = params.get("package_watch_enabled", current_enabled)
    if enabled is True:
        if not virtual_sensor_consent_active(connection, home_id):
            raise HTTPException(
                status_code=409, detail="Account-holder Alexa sensor consent is required"
            )
        crop = params.get("package_crop_bbox", current_crop)
        if crop is None:
            raise HTTPException(
                status_code=409, detail="A package crop must be saved before enabling package watch"
            )
    if (
        "package_crop_bbox" in params
        and params["package_crop_bbox"] is None
        and current_enabled
        and params.get("package_watch_enabled") is not False
    ):
        raise HTTPException(
            status_code=409, detail="Disable package watch before clearing its crop"
        )
