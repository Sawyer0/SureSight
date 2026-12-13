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

from suresight_core.changes.device_changes import apply_account_holder_camera_preferences
from suresight_core.checkins.consent import virtual_sensor_consent_active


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
           WHERE home_id = %s AND id = %s FOR UPDATE""",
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
