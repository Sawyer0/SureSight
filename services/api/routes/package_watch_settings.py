"""Authenticated camera virtual-sensor settings proposals."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, cast
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, StrictBool
from services.api.authentication import trusted_user_id
from services.api.checkin_access import active_member
from services.api.settings import Settings

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.camera_settings_approvers import (
    active_camera_settings_approver_ids as _distinct_camera_approvers,
)
from suresight_core.changes.confirmations import create_pending_confirmation
from suresight_core.changes.contracts import validate_change_batch
from suresight_core.changes.device_changes import apply_resident_camera_preferences
from suresight_core.checkins.consent import virtual_sensor_consent_active
from suresight_core.jobs.ids import new_ulid


class PackageCameraSettingsInput(BaseModel):
    """Only setting values are accepted; target and approver IDs come from trusted state."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    package_watch_enabled: StrictBool | None = None
    is_solar: StrictBool | None = None
    package_crop_bbox: list[float] | None = None


def register_package_camera_settings_routes(app: FastAPI, settings: Settings) -> None:
    """Register the distinct-approver package and solar settings proposal endpoint."""
    app.add_api_route(
        "/homes/{home_id}/package-watch/cameras/{device_id}/confirmation",
        package_camera_settings_confirmation_endpoint(settings),
        methods=["POST"],
        status_code=202,
    )


def package_camera_settings_confirmation_endpoint(
    settings: Settings,
) -> Callable[[UUID, UUID, PackageCameraSettingsInput, Request], dict[str, str]]:
    def propose_camera_settings(
        home_id: UUID,
        device_id: UUID,
        body: PackageCameraSettingsInput,
        request: Request,
    ) -> dict[str, str]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            try:
                with connection.transaction():
                    member_id, role = active_member(connection, home_id, user_id)
                    if role not in {"holder", "manager", "circle_member"}:
                        raise HTTPException(
                            status_code=403,
                            detail="Only a holder or manager can change camera settings",
                        )
                    short_ref, current_enabled, current_crop = _camera_settings_state(
                        connection, home_id, device_id
                    )
                    params = body.model_dump(exclude_unset=True)
                    _validate_camera_settings(
                        connection,
                        home_id,
                        current_enabled,
                        current_crop,
                        params,
                    )
                    params["device_id"] = short_ref
                    claims = _api_member_claims(
                        connection,
                        user_id=user_id,
                        member_id=member_id,
                        home_id=home_id,
                        role=role,
                        now=now,
                    )
                    validated = validate_change_batch(
                        cast(Literal["holder", "manager", "circle_member"], role),
                        [{"type": "set_camera_virtual_sensors", "params": params}],
                        is_person_at_home=claims.is_person_at_home,
                    )
                    if claims.is_person_at_home:
                        apply_resident_camera_preferences(
                            connection,
                            home_id=home_id,
                            device_id=device_id,
                            actor_member_id=member_id,
                            actor_user_id=user_id,
                            actor_role=role,
                            params=params,
                            now=now,
                        )
                        return {"status": "applied"}
                    approver_ids = _distinct_camera_approvers(connection, home_id, member_id)
                    if not approver_ids:
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                "Another accepted holder or manager must approve camera settings"
                            ),
                        )
                    confirmation, _created = create_pending_confirmation(
                        connection,
                        claims=claims,
                        changes=validated,
                        approval_mode="multi_party",
                        channel="app",
                        required_approver_ids=approver_ids,
                        now=now,
                    )
            except HTTPException:
                raise
        return {"confirmation_id": str(confirmation.id), "status": confirmation.status}

    return propose_camera_settings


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
                status_code=409, detail="Resident virtual-sensor consent is required"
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


def _api_member_claims(
    connection: Connection[tuple[object, ...]],
    *,
    user_id: UUID,
    member_id: UUID,
    home_id: UUID,
    role: str,
    now: datetime,
) -> SessionClaims:
    row = connection.execute(
        """SELECT can_look_in, is_person_at_home FROM app.members
           WHERE id = %s AND home_id = %s AND user_id = %s AND invite_status = 'accepted'
           FOR SHARE""",
        (member_id, home_id, user_id),
    ).fetchone()
    if row is None or type(row[0]) is not bool or type(row[1]) is not bool:
        raise HTTPException(status_code=403, detail="Active home membership is required")
    issued_at = int(now.timestamp())
    return SessionClaims(
        iss="suresight-api",
        aud="suresight-change-confirmation",
        jti=new_ulid(),
        iat=issued_at,
        exp=issued_at + 60,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role=cast(Literal["holder", "manager", "circle_member"], role),
        is_person_at_home=row[1],
        can_look_in=row[0],
        channel="app",
        request_id=new_ulid(),
    )
