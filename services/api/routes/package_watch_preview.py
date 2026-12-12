"""Create authenticated, single-use camera previews for package crop setup."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import cast
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from services.api.authentication import trusted_user_id
from services.api.checkin_access import active_member
from services.api.settings import Settings

from suresight_core.authz.live_camera_access import live_camera_access_error
from suresight_core.authz.live_view_tokens import LiveViewRole, mint_live_view_ticket
from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import Channel, Notification, NotificationProvider
from suresight_core.checkins.consent import virtual_sensor_consent_active
from suresight_core.jobs.ids import new_ulid


def register_package_watch_preview_route(
    app: FastAPI,
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: DeliveryMetrics | None = None,
) -> None:
    """Register the consented, role-checked package setup preview ticket endpoint."""
    app.add_api_route(
        "/homes/{home_id}/package-watch/cameras",
        package_camera_list_endpoint(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/homes/{home_id}/package-watch/cameras/{device_id}/preview",
        package_watch_preview_endpoint(settings, providers, metrics),
        methods=["POST"],
    )


def package_camera_list_endpoint(
    settings: Settings,
) -> Callable[[UUID, Request], dict[str, list[dict[str, object]]]]:
    def list_package_cameras(home_id: UUID, request: Request) -> dict[str, list[dict[str, object]]]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            _authorized_settings_member(connection, home_id, user_id)
            if not virtual_sensor_consent_active(connection, home_id):
                raise HTTPException(
                    status_code=409, detail="Virtual sensor consent is required for setup"
                )
            rows = connection.execute(
                """SELECT device.id, device.name, device.is_online, device.power_source,
                          device.is_solar, device.package_watch_enabled, device.package_crop_bbox
                   FROM app.devices AS device
                   WHERE device.home_id = %s ORDER BY device.name, device.id""",
                (home_id,),
            ).fetchall()
        cameras: list[dict[str, object]] = []
        for row in rows:
            device_id, name, online, power, is_solar, enabled, raw_bbox = row
            if (
                not isinstance(device_id, UUID)
                or not isinstance(name, str)
                or type(online) is not bool
                or not isinstance(power, str)
                or type(is_solar) is not bool
                or type(enabled) is not bool
            ):
                raise RuntimeError("Postgres returned invalid package camera settings")
            cameras.append(
                {
                    "deviceId": str(device_id),
                    "name": name,
                    "online": online,
                    "powerSource": power,
                    "isSolar": is_solar,
                    "packageWatchEnabled": enabled,
                    "packageCropBbox": _package_bbox(raw_bbox),
                }
            )
        return {"cameras": cameras}

    return list_package_cameras


def package_watch_preview_endpoint(
    settings: Settings,
    providers: Mapping[Channel, NotificationProvider] | None = None,
    metrics: DeliveryMetrics | None = None,
) -> Callable[[UUID, UUID, Request], dict[str, str]]:
    def create_preview(home_id: UUID, device_id: UUID, request: Request) -> dict[str, str]:
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        active_providers = providers or {}
        active_metrics = metrics or DeliveryMetrics()
        signing_key = settings.live_view_signing_key
        app_origin = settings.app_origin
        if signing_key is None or app_origin is None:
            raise HTTPException(status_code=503, detail="Camera preview is not configured")
        _validate_app_origin(app_origin)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            member_id, role, is_person_at_home = _authorized_settings_member(
                connection, home_id, user_id
            )
            if not virtual_sensor_consent_active(connection, home_id):
                raise HTTPException(
                    status_code=409, detail="Virtual sensor consent is required for setup"
                )
            access_error = live_camera_access_error(
                connection,
                user_id,
                member_id,
                home_id,
                role,
                is_person_at_home,
                app_env=settings.app_env,
                staging_override=settings.billing_staging_override,
            )
            if access_error is not None:
                raise HTTPException(status_code=403, detail=access_error)
            _notify_preview_owner(
                connection,
                settings,
                providers=active_providers,
                metrics=active_metrics,
                home_id=home_id,
                user_id=user_id,
                now=now,
            )
            camera = connection.execute(
                """SELECT device.name, device.is_online, device.encryption_mode
                   FROM app.devices AS device
                   JOIN app.ring_links AS link ON link.home_id = device.home_id
                   WHERE device.id = %s AND device.home_id = %s AND link.status = 'active'
                   ORDER BY link.id LIMIT 1""",
                (device_id, home_id),
            ).fetchone()
            if camera is None:
                raise HTTPException(status_code=404, detail="Camera was not found")
            name, is_online, encryption_mode = camera
            if not isinstance(name, str) or type(is_online) is not bool:
                raise RuntimeError("Postgres returned invalid package camera metadata")
            if not is_online:
                raise HTTPException(status_code=409, detail="Camera is offline")
            if encryption_mode != "none":
                raise HTTPException(status_code=409, detail="Camera preview is unavailable")
            token, claims = mint_live_view_ticket(
                signing_key=signing_key.get_secret_value().encode("utf-8"),
                user_id=user_id,
                member_id=member_id,
                home_id=home_id,
                camera_id=device_id,
                role=cast(LiveViewRole, role),
                is_person_at_home=is_person_at_home,
                now=int(now.timestamp()),
            )
            connection.execute(
                """INSERT INTO app.live_camera_sessions
                   (ticket_id, user_id, member_id, home_id, device_id, role,
                    is_person_at_home, ticket_expires_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    claims.jti,
                    user_id,
                    member_id,
                    home_id,
                    device_id,
                    role,
                    is_person_at_home,
                    datetime.fromtimestamp(claims.exp, UTC),
                ),
            )
        return {"ticket": token, "camera_name": name}

    return create_preview


def _notify_preview_owner(
    connection: Connection[tuple[object, ...]],
    settings: Settings,
    *,
    providers: Mapping[Channel, NotificationProvider],
    metrics: DeliveryMetrics,
    home_id: UUID,
    user_id: UUID,
    now: datetime,
) -> None:
    owner = connection.execute(
        """SELECT member.id, member.user_id FROM app.members AS member
           JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.home_id = %s AND member.role = 'holder'
             AND member.invite_status = 'accepted' AND member.user_id = home.holder_user_id""",
        (home_id,),
    ).fetchone()
    if owner is None:
        raise HTTPException(status_code=409, detail="The home owner cannot be notified")
    owner_member_id, owner_user_id = owner
    if not isinstance(owner_member_id, UUID) or not isinstance(owner_user_id, UUID):
        raise RuntimeError("Postgres returned invalid package preview owner data")
    if owner_user_id == user_id:
        return
    result = deliver_notification(
        connection,
        Notification(
            home_id=home_id,
            member_id=owner_member_id,
            kind="camera_check",
            request_id=new_ulid(),
            body="A home member started live camera viewing.",
        ),
        providers,
        metrics,
        now,
        text_enabled="text" in providers,
        app_env=settings.app_env,
        staging_override=settings.billing_staging_override,
    )
    if result.status != "sent":
        raise HTTPException(
            status_code=409,
            detail="A live camera preview is unavailable until the home owner is notified",
        )


def _authorized_settings_member(
    connection: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> tuple[UUID, str, bool]:
    member_id, role = active_member(connection, home_id, user_id)
    resident_row = connection.execute(
        """SELECT is_person_at_home FROM app.members
           WHERE id = %s AND home_id = %s AND user_id = %s AND invite_status = 'accepted'""",
        (member_id, home_id, user_id),
    ).fetchone()
    if resident_row is None or type(resident_row[0]) is not bool:
        raise HTTPException(status_code=403, detail="Active home membership is required")
    if role not in {"holder", "manager"}:
        raise HTTPException(
            status_code=403,
            detail="Only a holder or manager can set up package monitoring",
        )
    return member_id, role, resident_row[0]


def _package_bbox(value: object) -> list[float] | None:
    if value is None:
        return None
    if isinstance(value, list):
        normalized = _normalized_bbox(cast(list[object], value))
        if normalized is not None:
            return normalized
    if isinstance(value, Mapping):
        fields = cast(Mapping[str, object], value)
        coordinates = [fields.get(key) for key in ("left", "top", "right", "bottom")]
        normalized = _normalized_bbox(coordinates)
        if normalized is not None:
            return normalized
    raise RuntimeError("Stored package crop rectangle is invalid")


def _normalized_bbox(coordinates: list[object]) -> list[float] | None:
    if len(coordinates) != 4 or any(
        not isinstance(coordinate, (int, float)) or isinstance(coordinate, bool)
        for coordinate in coordinates
    ):
        return None
    values = cast(tuple[int | float, int | float, int | float, int | float], tuple(coordinates))
    left, top, right, bottom = (float(coordinate) for coordinate in values)
    if 0 <= left < right <= 1 and 0 <= top < bottom <= 1:
        return [left, top, right, bottom]
    return None


def _validate_app_origin(value: str) -> None:
    parsed = urlsplit(value)
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise HTTPException(status_code=503, detail="Camera preview is not configured")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(status_code=503, detail="Camera preview is not configured")
