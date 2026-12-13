"""Account-holder camera status, delivered snapshots, and one-camera live tickets."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast
from urllib.parse import urlsplit
from uuid import UUID

import boto3  # pyright: ignore[reportMissingTypeStubs]
from fastapi import FastAPI, HTTPException, Request, Response
from psycopg import Connection, connect
from psycopg.types.json import Jsonb
from services.api.account_access import account_holder_member_id
from services.api.authentication import trusted_user_id
from services.api.routes.ring_clients import ring_client_with_access_token
from services.api.settings import Settings

from suresight_core.alexa.camera_health import record_camera_quality_observation
from suresight_core.authz.live_camera_access import live_camera_access_error
from suresight_core.authz.live_view_tokens import mint_live_view_ticket
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token
from suresight_core.vision.capture import capture_frames
from suresight_core.vision.capture_contracts import CapturePower, CaptureRequest, FrameSource
from suresight_core.vision.lens_check import LensOutcome, check_frame
from suresight_core.vision.media_store import MediaStore, S3MediaClient
from suresight_core.vision.ring_media import RingMediaSource
from suresight_core.vision.ring_watermark_mask import mask_ring_watermark_corners

SNAPSHOT_RETENTION = timedelta(days=30)
SNAPSHOT_URL_TTL_SECONDS = 600
NEW_VIEW_FRAME_MAX_AGE = timedelta(minutes=5)


class S3UrlSigner(Protocol):
    """The S3 signing operation used to refresh a delivered snapshot URL."""

    def generate_presigned_url(
        self,
        ClientMethod: str,
        *,
        Params: Mapping[str, str],
        ExpiresIn: int,
    ) -> str: ...


class _NoLiveUrls:
    def url_for(self, device_id: str, protocol: str) -> str:
        raise SureSightError(
            "LIVE_TRANSPORT_UNVERIFIED", "On-demand dashboard snapshots do not use live URLs"
        )


def register_camera_dashboard_routes(
    app: FastAPI, settings: Settings, ring_settings: RingSettings | None = None
) -> None:
    """Register authorized camera dashboard and single-camera ticket endpoints."""
    app.add_api_route(
        "/homes/{home_id}/camera-dashboard",
        camera_dashboard_endpoint(settings),
        methods=["GET"],
    )
    app.add_api_route(
        "/homes/{home_id}/cameras/{device_id}/snapshot",
        camera_snapshot_endpoint(settings, ring_settings),
        methods=["POST"],
    )
    app.add_api_route(
        "/homes/{home_id}/cameras/{device_id}/accept-view",
        camera_accept_view_endpoint(settings, ring_settings),
        methods=["POST"],
    )
    app.add_api_route(
        "/homes/{home_id}/cameras/{device_id}/live-ticket",
        camera_live_ticket_endpoint(settings),
        methods=["POST"],
    )


def camera_dashboard_endpoint(
    settings: Settings,
    signer_factory: Callable[[str], S3UrlSigner] | None = None,
) -> Callable[[UUID, Request], dict[str, list[dict[str, object]]]]:
    def get_dashboard(home_id: UUID, request: Request) -> dict[str, list[dict[str, object]]]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            account_holder_member_id(connection, home_id, user_id)
            rows = connection.execute(
                """SELECT device.id, device.name, device.is_online, device.power_source,
                          device.last_delivered_snapshot_key,
                          device.last_delivered_snapshot_delivered_at,
                          device.last_delivered_snapshot_captured_at,
                          observation.outcome, device.lens_strikes,
                          EXISTS (
                              SELECT 1 FROM app.condition_alert_incidents AS incident
                              WHERE incident.home_id = device.home_id
                                AND incident.device_id = device.id
                                AND incident.condition = 'camera_needs_light'
                                AND incident.status = 'open'
                          )
                   FROM app.devices AS device
                   JOIN app.ring_device_coverage AS coverage
                     ON coverage.device_id = device.id AND coverage.home_id = device.home_id
                   JOIN app.ring_links AS link
                     ON link.home_id = device.home_id AND link.status = 'active'
                   LEFT JOIN LATERAL (
                       SELECT outcome FROM app.camera_health_observations AS health
                       WHERE health.device_id = device.id AND health.home_id = device.home_id
                         AND health.observed_at >= %s - interval '24 hours'
                       ORDER BY health.observed_at DESC LIMIT 1
                   ) AS observation ON TRUE
                   WHERE device.home_id = %s
                     AND device.is_camera IS TRUE
                     AND coverage.coverage_status IN ('trialing', 'active')
                     AND coverage.refreshed_at >= %s - interval '24 hours'
                   ORDER BY device.name, device.id""",
                (datetime.now(UTC), home_id, datetime.now(UTC)),
            ).fetchall()
        now = datetime.now(UTC)
        needs_signer = any(
            row[4] is not None
            and isinstance(row[5], datetime)
            and row[5] >= now - SNAPSHOT_RETENTION
            for row in rows
        )
        signer = _signer(settings, signer_factory) if needs_signer else None
        cameras: list[dict[str, object]] = []
        for row in rows:
            (
                device_id,
                name,
                online,
                power_source,
                snapshot_key,
                delivered_at,
                captured_at,
                outcome,
                lens_strikes,
                needs_light,
            ) = row
            if (
                not isinstance(device_id, UUID)
                or not isinstance(name, str)
                or type(online) is not bool
                or not isinstance(power_source, str)
                or (snapshot_key is not None and not isinstance(snapshot_key, str))
                or (delivered_at is not None and not isinstance(delivered_at, datetime))
                or (captured_at is not None and not isinstance(captured_at, datetime))
                or (outcome is not None and not isinstance(outcome, str))
                or type(lens_strikes) is not int
                or type(needs_light) is not bool
            ):
                raise RuntimeError("Postgres returned invalid camera dashboard data")
            snapshot_url = None
            if (
                snapshot_key is not None
                and delivered_at is not None
                and delivered_at >= now - SNAPSHOT_RETENTION
            ):
                if signer is None:
                    raise HTTPException(
                        status_code=503, detail="Camera snapshots are not configured"
                    )
                snapshot_url = _validated_snapshot_url(
                    signer.generate_presigned_url(
                        "get_object",
                        Params={"Bucket": cast(str, settings.media_s3_bucket), "Key": snapshot_key},
                        ExpiresIn=SNAPSHOT_URL_TTL_SECONDS,
                    )
                )
            cameras.append(
                {
                    "deviceId": str(device_id),
                    "name": name,
                    "status": _camera_status(online, lens_strikes, needs_light),
                    "online": online,
                    "powerSource": power_source,
                    "snapshotUrl": snapshot_url,
                    "snapshotCapturedAt": captured_at.isoformat()
                    if snapshot_url is not None and captured_at is not None
                    else None,
                    "viewChanged": outcome == "CAMERA_MOVED" and lens_strikes >= 2,
                }
            )
        return {"cameras": cameras}

    return get_dashboard


def camera_snapshot_endpoint(  # noqa: C901
    settings: Settings,
    ring_settings: RingSettings | None,
    *,
    frame_source_factory: Callable[[RingSettings, UUID, str], FrameSource] | None = None,
    media_store_factory: Callable[[S3MediaClient], MediaStore] | None = None,
) -> Callable[[UUID, UUID, Request], dict[str, object]]:
    def deliver_latest_snapshot(  # noqa: C901
        home_id: UUID, device_id: UUID, request: Request
    ) -> dict[str, object]:
        user_id = trusted_user_id(request)
        if ring_settings is None:
            raise HTTPException(status_code=503, detail="Ring camera access is not configured")
        if not settings.media_s3_bucket or not settings.aws_region:
            raise HTTPException(status_code=503, detail="Camera snapshots are not configured")
        now = datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            member_id = account_holder_member_id(connection, home_id, user_id)
            member = connection.execute(
                """SELECT is_person_at_home FROM app.members
                   WHERE id = %s AND home_id = %s AND user_id = %s
                     AND invite_status = 'accepted'""",
                (member_id, home_id, user_id),
            ).fetchone()
            if member is None or type(member[0]) is not bool:
                raise HTTPException(status_code=403, detail="Active home membership is required")
            camera = connection.execute(
                """SELECT device.name, device.is_online, device.power_source,
                          device.ring_device_id, device.encryption_mode, link.id,
                          observation.outcome, device.lens_strikes,
                          EXISTS (
                              SELECT 1 FROM app.condition_alert_incidents AS incident
                              WHERE incident.home_id = device.home_id
                                AND incident.device_id = device.id
                                AND incident.condition = 'camera_needs_light'
                                AND incident.status = 'open'
                          )
                   FROM app.devices AS device
                   JOIN app.ring_device_coverage AS coverage
                     ON coverage.device_id = device.id AND coverage.home_id = device.home_id
                   JOIN app.ring_links AS link
                     ON link.home_id = device.home_id AND link.status = 'active'
                   LEFT JOIN LATERAL (
                       SELECT outcome FROM app.camera_health_observations AS health
                       WHERE health.device_id = device.id AND health.home_id = device.home_id
                         AND health.observed_at >= %s - interval '24 hours'
                       ORDER BY health.observed_at DESC LIMIT 1
                   ) AS observation ON TRUE
                   WHERE device.id = %s AND device.home_id = %s
                     AND device.is_camera IS TRUE
                     AND coverage.coverage_status IN ('trialing', 'active')
                     AND coverage.refreshed_at >= %s - interval '24 hours'
                   ORDER BY link.id LIMIT 1""",
                (now, device_id, home_id, now),
            ).fetchone()
            if camera is None:
                raise HTTPException(status_code=404, detail="Covered camera was not found")
            (
                name,
                online,
                power,
                ring_device_id,
                encryption_mode,
                link_id,
                outcome,
                lens_strikes,
                needs_light,
            ) = camera
            if (
                not isinstance(name, str)
                or type(online) is not bool
                or not isinstance(power, str)
                or not isinstance(ring_device_id, str)
                or not isinstance(encryption_mode, str)
                or not isinstance(link_id, UUID)
                or (outcome is not None and not isinstance(outcome, str))
                or type(lens_strikes) is not int
                or type(needs_light) is not bool
            ):
                raise RuntimeError("Postgres returned invalid camera snapshot metadata")
            if not online:
                raise HTTPException(status_code=503, detail="This camera is offline")
            if encryption_mode != "none":
                raise HTTPException(status_code=409, detail="Camera snapshots are unavailable")
            access_error = live_camera_access_error(
                connection,
                user_id,
                member_id,
                home_id,
                "holder",
                member[0],
                app_env=settings.app_env,
                staging_override=settings.billing_staging_override,
            )
            if access_error is not None:
                status_code = (
                    403 if access_error in {"NOT_ALLOWED", "LIVE_VIEW_UNAUTHORIZED"} else 409
                )
                raise HTTPException(status_code=status_code, detail=access_error)
            token = get_ring_token(connection, link_id, ring_settings, new_ulid())
        source = (
            frame_source_factory(ring_settings, link_id, token)
            if frame_source_factory is not None
            else RingMediaSource(
                ring_client_with_access_token(ring_settings, token, link_id),
                _NoLiveUrls(),
                http_client=None,
                api_base_url=ring_settings.api_base_url,
                ice_server_url=None,
                ring_settings=ring_settings,
            )
        )
        capture_power = CapturePower.WIRED if power == "wired" else CapturePower.BATTERY
        try:
            captured = asyncio.run(
                capture_frames(
                    source,
                    CaptureRequest(
                        device_id=ring_device_id,
                        since=now - timedelta(hours=24),
                        power=capture_power,
                        stream_protocol=None,
                    ),
                )
            )
        except SureSightError as error:
            logger_code = error.code
            if logger_code == "DEVICE_OFFLINE":
                raise HTTPException(
                    status_code=503, detail="A recent camera snapshot is unavailable"
                ) from error
            if logger_code == "LIVE_TRANSPORT_UNVERIFIED":
                raise HTTPException(
                    status_code=409, detail="Camera snapshot transport is unavailable"
                ) from error
            raise HTTPException(
                status_code=502, detail="Camera snapshot retrieval failed"
            ) from error
        if not captured.frames:
            raise HTTPException(status_code=503, detail="A recent camera snapshot is unavailable")
        client = _s3_client(settings.aws_region)
        store = (
            media_store_factory(client)
            if media_store_factory is not None
            else MediaStore(client, settings.media_s3_bucket)
        )
        delivered = store.store_for_delivery(home_id, captured.frames[0])
        captured_at = (
            datetime.fromtimestamp(captured.timestamp_ms / 1000, UTC)
            if captured.timestamp_ms is not None
            else None
        )
        delivered_at = datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            access_error = live_camera_access_error(
                connection,
                user_id,
                member_id,
                home_id,
                "holder",
                member[0],
                app_env=settings.app_env,
                staging_override=settings.billing_staging_override,
            )
            if access_error is not None:
                raise HTTPException(status_code=403, detail=access_error)
            updated = connection.execute(
                """UPDATE app.devices AS device
                   SET last_delivered_snapshot_key = %s,
                       last_delivered_snapshot_delivered_at = %s,
                       last_delivered_snapshot_captured_at = %s
                   FROM app.ring_device_coverage AS coverage
                   WHERE device.id = %s AND device.home_id = %s
                     AND coverage.device_id = device.id AND coverage.home_id = device.home_id
                     AND coverage.coverage_status IN ('trialing', 'active')
                     AND coverage.refreshed_at >= %s - interval '24 hours'
                   RETURNING device.id""",
                (
                    delivered.object_key,
                    delivered_at,
                    captured_at,
                    device_id,
                    home_id,
                    delivered_at,
                ),
            ).fetchone()
        if updated is None:
            raise HTTPException(status_code=409, detail="Camera coverage is no longer active")
        return {
            "deviceId": str(device_id),
            "name": name,
            "status": _camera_status(online, lens_strikes, needs_light),
            "online": online,
            "powerSource": power,
            "snapshotUrl": delivered.url,
            "snapshotCapturedAt": captured_at.isoformat() if captured_at is not None else None,
            "viewChanged": outcome == "CAMERA_MOVED" and lens_strikes >= 2,
        }

    return deliver_latest_snapshot


def camera_accept_view_endpoint(
    settings: Settings,
    ring_settings: RingSettings | None,
    *,
    frame_source_factory: Callable[[RingSettings, UUID, str], FrameSource] | None = None,
) -> Callable[[UUID, UUID, Request], Response]:
    """Capture, display, and explicitly accept a newly moved camera view."""

    def accept_view(home_id: UUID, device_id: UUID, request: Request) -> Response:
        user_id = trusted_user_id(request)
        if ring_settings is None:
            raise HTTPException(status_code=503, detail="Ring camera access is not configured")
        now = datetime.now(UTC)
        power, ring_device_id, link_id, token = _authorized_view_capture(
            settings, ring_settings, home_id, device_id, user_id, now
        )
        source = _view_frame_source(ring_settings, link_id, token, frame_source_factory)
        frame, captured_at = _capture_current_view(source, ring_device_id, power, now)
        signature = _new_view_signature(frame)
        _save_accepted_view(settings, home_id, device_id, user_id, signature, now)
        return Response(
            content=frame,
            media_type="image/jpeg",
            headers={
                "Cache-Control": "no-store",
                "X-SureSight-Captured-At": captured_at.isoformat(),
            },
        )

    return accept_view


def _accept_view_camera(
    connection: Connection[tuple[object, ...]], home_id: UUID, device_id: UUID, now: datetime
) -> tuple[bool, str, str, str, UUID]:
    """Load an online, covered, unencrypted camera whose current view changed."""
    query = """SELECT device.is_online, device.power_source,
                      device.ring_device_id, device.encryption_mode, link.id,
                      observation.outcome, device.lens_strikes
               FROM app.devices AS device
               JOIN app.ring_device_coverage AS coverage
                 ON coverage.device_id = device.id AND coverage.home_id = device.home_id
               JOIN app.ring_links AS link
                 ON link.home_id = device.home_id AND link.status = 'active'
               LEFT JOIN LATERAL (
                   SELECT outcome FROM app.camera_health_observations AS health
                   WHERE health.device_id = device.id AND health.home_id = device.home_id
                     AND health.observed_at >= %s - interval '24 hours'
                   ORDER BY health.observed_at DESC LIMIT 1
               ) AS observation ON TRUE
               WHERE device.id = %s AND device.home_id = %s
                 AND device.is_camera IS TRUE
                 AND coverage.coverage_status IN ('trialing', 'active')
                 AND coverage.refreshed_at >= %s - interval '24 hours'
               ORDER BY link.id LIMIT 1"""
    row = connection.execute(query, (now, device_id, home_id, now)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Covered camera was not found")
    online, power, ring_device_id, encryption_mode, link_id, outcome, lens_strikes = row
    if (
        type(online) is not bool
        or not isinstance(power, str)
        or not isinstance(ring_device_id, str)
        or not isinstance(encryption_mode, str)
        or not isinstance(link_id, UUID)
        or type(lens_strikes) is not int
        or outcome != "CAMERA_MOVED"
    ):
        if outcome != "CAMERA_MOVED":
            raise HTTPException(status_code=409, detail="The camera view has not changed")
        raise RuntimeError("Postgres returned invalid camera view metadata")
    if lens_strikes < 2:
        raise HTTPException(status_code=409, detail="The camera view needs a confirming check")
    return online, power, ring_device_id, encryption_mode, link_id


def _authorized_view_capture(
    settings: Settings,
    ring_settings: RingSettings,
    home_id: UUID,
    device_id: UUID,
    user_id: UUID,
    now: datetime,
) -> tuple[str, str, UUID, str]:
    """Authorize the holder and load current Ring credentials for one moved camera."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        member_id = account_holder_member_id(connection, home_id, user_id)
        member = connection.execute(
            """SELECT is_person_at_home FROM app.members
               WHERE id = %s AND home_id = %s AND user_id = %s
                 AND invite_status = 'accepted'""",
            (member_id, home_id, user_id),
        ).fetchone()
        if member is None or type(member[0]) is not bool:
            raise HTTPException(status_code=403, detail="Active home membership is required")
        online, power, ring_device_id, encryption_mode, link_id = _accept_view_camera(
            connection, home_id, device_id, now
        )
        if not online:
            raise HTTPException(status_code=503, detail="This camera is offline")
        if encryption_mode != "none":
            raise HTTPException(status_code=409, detail="Camera view cannot be analyzed")
        _require_live_camera_access(connection, settings, user_id, member_id, home_id, member[0])
        token = get_ring_token(connection, link_id, ring_settings, new_ulid())
    return power, ring_device_id, link_id, token


def _require_live_camera_access(
    connection: Connection[tuple[object, ...]],
    settings: Settings,
    user_id: UUID,
    member_id: UUID,
    home_id: UUID,
    is_person_at_home: bool,
) -> None:
    access_error = live_camera_access_error(
        connection,
        user_id,
        member_id,
        home_id,
        "holder",
        is_person_at_home,
        app_env=settings.app_env,
        staging_override=settings.billing_staging_override,
    )
    if access_error is not None:
        status_code = 403 if access_error in {"NOT_ALLOWED", "LIVE_VIEW_UNAUTHORIZED"} else 409
        raise HTTPException(status_code=status_code, detail=access_error)


def _view_frame_source(
    ring_settings: RingSettings,
    link_id: UUID,
    token: str,
    factory: Callable[[RingSettings, UUID, str], FrameSource] | None,
) -> FrameSource:
    if factory is not None:
        return factory(ring_settings, link_id, token)
    return RingMediaSource(
        ring_client_with_access_token(ring_settings, token, link_id),
        _NoLiveUrls(),
        http_client=None,
        api_base_url=ring_settings.api_base_url,
        ice_server_url=None,
        ring_settings=ring_settings,
    )


def _capture_current_view(
    source: FrameSource, ring_device_id: str, power: str, now: datetime
) -> tuple[bytes, datetime]:
    try:
        captured = asyncio.run(
            capture_frames(
                source,
                CaptureRequest(
                    device_id=ring_device_id,
                    since=now - NEW_VIEW_FRAME_MAX_AGE,
                    power=CapturePower.WIRED if power == "wired" else CapturePower.BATTERY,
                    stream_protocol=None,
                ),
            )
        )
    except SureSightError as error:
        status_code = 503 if error.code == "DEVICE_OFFLINE" else 502
        raise HTTPException(
            status_code=status_code, detail="A current camera frame is unavailable"
        ) from error
    if not captured.frames or captured.timestamp_ms is None:
        raise HTTPException(status_code=503, detail="A current camera frame is unavailable")
    captured_at = datetime.fromtimestamp(captured.timestamp_ms / 1000, UTC)
    if captured_at < now - NEW_VIEW_FRAME_MAX_AGE or captured_at > now + timedelta(seconds=30):
        raise HTTPException(status_code=503, detail="A current camera frame is unavailable")
    return captured.frames[0], captured_at


def _new_view_signature(frame: bytes) -> bytes:
    """Analyze only a watermark-masked in-memory copy of the delivered frame."""
    try:
        analysis = check_frame(mask_ring_watermark_corners(frame))
    except ValueError as error:
        raise HTTPException(
            status_code=502, detail="The camera frame could not be analyzed"
        ) from error
    if analysis.outcome is not LensOutcome.CLEAR:
        raise HTTPException(status_code=409, detail="The camera frame is not clear enough")
    return analysis.baseline_signature


def _save_accepted_view(
    settings: Settings,
    home_id: UUID,
    device_id: UUID,
    user_id: UUID,
    signature: bytes,
    now: datetime,
) -> None:
    encoded_baseline = Jsonb(
        {
            "encoding": "base64-gray-signature-v1",
            "value": base64.b64encode(signature).decode("ascii"),
        }
    )
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        member_id = account_holder_member_id(connection, home_id, user_id)
        member = connection.execute(
            """SELECT is_person_at_home FROM app.members
               WHERE id = %s AND home_id = %s AND user_id = %s
                 AND invite_status = 'accepted'""",
            (member_id, home_id, user_id),
        ).fetchone()
        if member is None or type(member[0]) is not bool:
            raise HTTPException(status_code=403, detail="Active home membership is required")
        _require_live_camera_access(connection, settings, user_id, member_id, home_id, member[0])
        with connection.transaction():
            updated = connection.execute(
                """UPDATE app.devices AS device
               SET day_baseline_sig = %s, updated_at = %s
               FROM app.ring_device_coverage AS coverage
               WHERE device.id = %s AND device.home_id = %s AND device.lens_strikes >= 2
                 AND coverage.device_id = device.id AND coverage.home_id = device.home_id
                 AND coverage.coverage_status IN ('trialing', 'active')
                 AND coverage.refreshed_at >= %s - interval '24 hours'
                 AND EXISTS (
                     SELECT 1 FROM app.camera_health_observations AS health
                     WHERE health.device_id = device.id AND health.home_id = device.home_id
                       AND health.outcome = 'CAMERA_MOVED'
                       AND health.observed_at >= %s - interval '24 hours'
                       AND NOT EXISTS (
                           SELECT 1 FROM app.camera_health_observations AS latest
                           WHERE latest.device_id = device.id AND latest.home_id = device.home_id
                             AND latest.observed_at > health.observed_at
                             AND latest.observed_at >= %s - interval '24 hours'
                       )
                 )
               RETURNING device.id""",
                (encoded_baseline, now, device_id, home_id, now, now, now),
            ).fetchone()
            if updated is None:
                raise HTTPException(
                    status_code=409, detail="The camera view no longer needs to be changed"
                )
            record_camera_quality_observation(
                connection,
                home_id,
                device_id,
                f"accepted-view:{new_ulid()}",
                "clear",
                now,
                new_ulid(),
            )


def camera_live_ticket_endpoint(
    settings: Settings,
) -> Callable[[UUID, UUID, Request], dict[str, str]]:
    def create_ticket(home_id: UUID, device_id: UUID, request: Request) -> dict[str, str]:
        user_id = trusted_user_id(request)
        signing_key = settings.live_view_signing_key
        if signing_key is None:
            raise HTTPException(status_code=503, detail="Live camera viewing is not configured")
        now = datetime.now(UTC)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
            member_id = account_holder_member_id(connection, home_id, user_id)
            member = connection.execute(
                """SELECT is_person_at_home FROM app.members
                   WHERE id = %s AND home_id = %s AND user_id = %s
                     AND invite_status = 'accepted'""",
                (member_id, home_id, user_id),
            ).fetchone()
            if member is None or type(member[0]) is not bool:
                raise HTTPException(status_code=403, detail="Active home membership is required")
            camera = connection.execute(
                """SELECT device.name, device.is_online,
                          device.last_delivered_snapshot_key,
                          device.last_delivered_snapshot_delivered_at,
                          device.last_delivered_snapshot_captured_at
                   FROM app.devices AS device
                   JOIN app.ring_device_coverage AS coverage
                     ON coverage.device_id = device.id AND coverage.home_id = device.home_id
                   JOIN app.ring_links AS link ON link.home_id = device.home_id
                   WHERE device.id = %s AND device.home_id = %s
                     AND device.is_camera IS TRUE
                     AND coverage.coverage_status IN ('trialing', 'active')
                     AND coverage.refreshed_at >= %s - interval '24 hours'
                     AND link.status = 'active'
                   ORDER BY link.id LIMIT 1""",
                (device_id, home_id, now),
            ).fetchone()
            if camera is None:
                raise HTTPException(status_code=404, detail="Covered camera was not found")
            if (
                not isinstance(camera[0], str)
                or type(camera[1]) is not bool
                or (camera[2] is not None and not isinstance(camera[2], str))
                or (camera[3] is not None and not isinstance(camera[3], datetime))
                or (camera[4] is not None and not isinstance(camera[4], datetime))
            ):
                raise RuntimeError("Postgres returned invalid live-camera metadata")
            if not camera[1]:
                raise HTTPException(status_code=503, detail="Camera is offline")
            access_error = live_camera_access_error(
                connection,
                user_id,
                member_id,
                home_id,
                "holder",
                member[0],
                app_env=settings.app_env,
                staging_override=settings.billing_staging_override,
            )
            if access_error is not None:
                status_code = (
                    403 if access_error in {"NOT_ALLOWED", "LIVE_VIEW_UNAUTHORIZED"} else 409
                )
                raise HTTPException(status_code=status_code, detail=access_error)
            snapshot_url = None
            if (
                camera[2] is not None
                and camera[3] is not None
                and camera[3] >= now - SNAPSHOT_RETENTION
            ):
                signer = _signer(settings, None)
                snapshot_url = _validated_snapshot_url(
                    signer.generate_presigned_url(
                        "get_object",
                        Params={
                            "Bucket": cast(str, settings.media_s3_bucket),
                            "Key": camera[2],
                        },
                        ExpiresIn=SNAPSHOT_URL_TTL_SECONDS,
                    )
                )
            token, claims = mint_live_view_ticket(
                signing_key=signing_key.get_secret_value().encode("utf-8"),
                user_id=user_id,
                member_id=member_id,
                home_id=home_id,
                camera_id=device_id,
                role="holder",
                is_person_at_home=member[0],
                snapshot_url=snapshot_url,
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
                    "holder",
                    member[0],
                    datetime.fromtimestamp(claims.exp, UTC),
                ),
            )
        return {"ticket": token}

    return create_ticket


def _signer(
    settings: Settings,
    signer_factory: Callable[[str], S3UrlSigner] | None,
) -> S3UrlSigner:
    if settings.media_s3_bucket is None or not settings.media_s3_bucket.strip():
        raise HTTPException(status_code=503, detail="Camera snapshots are not configured")
    if settings.aws_region is None or not settings.aws_region.strip():
        raise HTTPException(status_code=503, detail="Camera snapshots are not configured")
    client: S3UrlSigner = (
        signer_factory(settings.aws_region) if signer_factory else _s3_client(settings.aws_region)
    )
    return client


def _s3_client(region: str) -> S3MediaClient:
    """Keep boto3's dynamically typed factory behind the media client contract."""
    raw_client: object = cast(
        object,
        boto3.client("s3", region_name=region),  # pyright: ignore[reportUnknownMemberType]
    )
    return cast(S3MediaClient, raw_client)


def _camera_status(online: bool, lens_strikes: int, needs_light: bool = False) -> str:
    if not online:
        return "offline"
    if needs_light:
        return "needs_light"
    if lens_strikes >= 2:
        return "needs_attention"
    return "online"


def _validated_snapshot_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname is None
        or not (parsed.hostname == "amazonaws.com" or parsed.hostname.endswith(".amazonaws.com"))
    ):
        raise HTTPException(status_code=503, detail="Camera snapshot URL is invalid")
    return value
