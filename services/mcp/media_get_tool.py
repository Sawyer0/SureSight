"""Permission-gated delivery of recorded Ring snapshots and short clips."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.camera_tool_access import (
    camera_tool_state,
    media_delivery_access_error,
    media_get_access_error,
)
from services.mcp.camera_tool_queries import CameraRecord, media_sharing_state, select_cameras
from services.mcp.camera_tool_runtime import CameraToolRuntime
from services.mcp.camera_tool_sources import create_frame_source
from services.mcp.database import ToolDatabasePools

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.domain.errors import SureSightError
from suresight_core.vision.capture import capture_frames, image_at_timestamp_with_metadata
from suresight_core.vision.capture_contracts import (
    CapturePower,
    CaptureRequest,
    FrameSource,
)
from suresight_core.vision.encryption_modes import metadata_only_media_status


class ClipMediaSource(Protocol):
    """Bounded Ring recorded clip download supported by the Ring adapter."""

    async def recorded_clip(
        self, device_id: str, timestamp_ms: int, *, duration_seconds: int
    ) -> bytes | None: ...


def create_media_get_tool(runtime: CameraToolRuntime) -> Callable[..., object]:
    """Bind configured media delivery adapters to the media_get MCP contract."""

    async def media_get(
        kind: str,
        device: str,
        context: Context,
        at: str | None = None,
        start: str | None = None,
        duration_seconds: int = 20,
    ) -> object:
        state = await camera_tool_state(context)
        if isinstance(state, ToolResult):
            return state
        if kind not in {"snapshot", "clip"}:
            return ToolResult(content="VALIDATION: kind must be snapshot or clip", is_error=True)
        if not 1 <= duration_seconds <= 60:
            return ToolResult(content="VALIDATION: duration_seconds must be 1–60", is_error=True)
        return await _deliver_requested_media(
            runtime,
            state.claims,
            state.read_pool,
            state.pools,
            kind,
            device,
            at,
            start,
            duration_seconds,
        )

    return media_get


async def _deliver_requested_media(
    runtime: CameraToolRuntime,
    claims: SessionClaims,
    read_pool: ConnectionPool[Connection[tuple[object, ...]]],
    pools: ToolDatabasePools,
    kind: str,
    device: str,
    at: str | None,
    start: str | None,
    duration_seconds: int,
) -> object:
    camera_or_error = _authorized_camera(claims, read_pool, kind, device)
    if isinstance(camera_or_error, ToolResult):
        return camera_or_error
    camera = camera_or_error
    metadata_status = metadata_only_media_status(camera.encryption_mode)
    if metadata_status is not None:
        return {
            "device": camera.short_ref,
            "status": metadata_status,
            "is_online": camera.is_online,
        }
    if not camera.is_online:
        return {"device": camera.short_ref, "status": "DEVICE_OFFLINE", "is_online": False}
    if runtime.ring_settings is None and runtime.frame_source_factory is None:
        return ToolResult(
            content="NOT_CONFIGURED: Ring media access is not configured", is_error=True
        )
    return await _fetch_and_deliver(
        runtime, claims, read_pool, pools, camera, kind, at, start, duration_seconds
    )


def _authorized_camera(
    claims: SessionClaims,
    read_pool: ConnectionPool[Connection[tuple[object, ...]]],
    kind: str,
    device: str,
) -> CameraRecord | ToolResult:
    if claims.home_id is None or claims.member_id is None:
        return ToolResult(
            content="NOT_ALLOWED: media access requires a verified home member", is_error=True
        )
    access_error = media_get_access_error(claims)
    if access_error is not None:
        return ToolResult(content=access_error, is_error=True)
    photos_enabled, clips_enabled = media_sharing_state(read_pool, claims.home_id)
    sharing_enabled = photos_enabled if kind == "snapshot" else clips_enabled
    if not sharing_enabled:
        return ToolResult(
            content="MEDIA_NOT_ALLOWED: ask the person at home to enable media sharing",
            is_error=True,
        )
    cameras = select_cameras(read_pool, claims.home_id, device)
    if not cameras:
        return ToolResult(
            content="DEVICE_NOT_FOUND: no camera matches this home and selector", is_error=True
        )
    if device.casefold() == "all":
        return ToolResult(content="VALIDATION: request one device at a time", is_error=True)
    camera = cameras[0]
    return camera


async def _fetch_and_deliver(
    runtime: CameraToolRuntime,
    claims: SessionClaims,
    read_pool: ConnectionPool[Connection[tuple[object, ...]]],
    pools: ToolDatabasePools,
    camera: CameraRecord,
    kind: str,
    at: str | None,
    start: str | None,
    duration_seconds: int,
) -> object:
    if claims.home_id is None:
        return ToolResult(
            content="NOT_ALLOWED: media access requires a verified home", is_error=True
        )
    try:
        at_time = parse_media_timestamp(at, "at")
        start_time = parse_media_timestamp(start, "start")
    except ValueError as error:
        return ToolResult(content=f"VALIDATION: {error}", is_error=True)
    request_id = claims.request_id or claims.jti
    try:
        source = create_frame_source(runtime, pools, read_pool, claims.home_id, request_id)
        media, captured_timestamp_ms = await _read_media(
            source, camera, kind, at_time, start_time, duration_seconds
        )
    except SureSightError as error:
        return ToolResult(content=f"{error.code}: {error}", is_error=True)
    except (ValueError, OSError) as error:
        return ToolResult(content=f"MEDIA_NOT_FOUND: {error}", is_error=True)
    if media is None:
        return ToolResult(
            content="MEDIA_NOT_FOUND: no authorized recording was available", is_error=True
        )
    access_error = media_delivery_access_error(read_pool, claims, kind=kind)
    if access_error is not None:
        return ToolResult(content=access_error, is_error=True)
    try:
        store = runtime.media_store()
        delivered = (
            store.store_for_delivery(camera.home_id, media)
            if kind == "snapshot"
            else store.store_clip_for_delivery(camera.home_id, media)
        )
    except ValueError as error:
        return ToolResult(content=f"MEDIA_DELIVERY_UNAVAILABLE: {error}", is_error=True)
    captured_at = (
        datetime.fromtimestamp(captured_timestamp_ms / 1000, UTC)
        if kind == "snapshot" and captured_timestamp_ms is not None
        else None
    )
    if kind == "snapshot":
        with pools.readwrite.connection() as connection:
            connection.execute(
                """UPDATE app.devices
                   SET last_delivered_snapshot_key = %s,
                       last_delivered_snapshot_delivered_at = %s,
                       last_delivered_snapshot_captured_at = %s
                   WHERE id = %s AND home_id = %s""",
                (
                    delivered.object_key,
                    datetime.now(UTC),
                    captured_at,
                    camera.id,
                    camera.home_id,
                ),
            )
    return {
        "device": camera.short_ref,
        "kind": kind,
        "status": "DELIVERED",
        "media_url": delivered.url,
        "expires_at": delivered.expires_at.isoformat(),
        **({"captured_at": captured_at.isoformat()} if captured_at is not None else {}),
    }


async def _read_media(
    source: FrameSource,
    camera: CameraRecord,
    kind: str,
    at_time: datetime | None,
    start_time: datetime | None,
    duration_seconds: int,
) -> tuple[bytes | None, int | None]:
    device_id = camera.ring_device_id
    now = datetime.now(UTC)
    if kind == "clip":
        if start_time is None:
            raise ValueError("start is required for a clip")
        timestamp_ms = int(start_time.timestamp() * 1000)
        return (
            await cast(ClipMediaSource, source).recorded_clip(
                device_id,
                timestamp_ms,
                duration_seconds=duration_seconds,
            ),
            timestamp_ms,
        )
    if at_time is not None:
        timestamp_ms = int(at_time.timestamp() * 1000)
        return await image_at_timestamp_with_metadata(source, device_id, timestamp_ms)
    captured = await capture_frames(
        source,
        CaptureRequest(
            device_id=device_id,
            since=now - timedelta(hours=24),
            power=(CapturePower.WIRED if camera.power_source == "wired" else CapturePower.BATTERY),
            stream_protocol=None,
        ),
    )
    return (
        captured.frames[0] if captured.frames else None,
        captured.timestamp_ms,
    )


def parse_media_timestamp(value: str | None, label: str) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{label} must be an RFC 3339 timestamp") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include a timezone")
    result = parsed.astimezone(UTC)
    if result > datetime.now(UTC):
        raise ValueError(f"{label} cannot be in the future")
    return result
