"""Authenticated camera_check implementation with deterministic quality gates."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.camera_tool_access import (
    CameraToolState,
    camera_access_error,
    camera_tool_state,
    consume_camera_check,
    notify_person_at_home,
)
from services.mcp.camera_tool_delivery import camera_metadata_result, deliver_camera_frame
from services.mcp.camera_tool_live_view import attach_live_view_link, issue_live_view_links
from services.mcp.camera_tool_queries import CameraRecord, select_cameras
from services.mcp.camera_tool_runtime import CameraToolRuntime
from services.mcp.camera_tool_sources import create_frame_source

from suresight_core.alexa.camera_health import record_camera_quality_observation
from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.domain.errors import SureSightError
from suresight_core.vision.bedrock_vision import BedrockVision
from suresight_core.vision.capture import capture_frames
from suresight_core.vision.capture_contracts import (
    CapturePower,
    CaptureRequest,
    FrameSource,
)
from suresight_core.vision.encryption_modes import metadata_only_media_status
from suresight_core.vision.lens_check import LensOutcome, check_frame
from suresight_core.vision.ring_watermark_mask import mask_ring_watermark_corners

_UNSAFE_QUESTION = re.compile(
    r"\b(who\s+is|who's|identify|recognize|name\s+the\s+person|intruder|"
    r"trespasser|security\s+threat|emergency|call\s+911|routine|usually|regularly|"
    r"occupancy|occupied|unoccupied|same\s+(person|vehicle)|is\s+(someone|anyone)\s+"
    r"(home|inside)|nobody\s+is\s+home)\b",
    re.IGNORECASE,
)


def create_camera_check_tool(runtime: CameraToolRuntime) -> Callable[..., object]:
    """Bind process camera services to the camera_check tool contract."""

    async def camera_check(device: str, context: Context, question: str | None = None) -> object:
        state = await camera_tool_state(context)
        if isinstance(state, ToolResult):
            return state
        if question is not None and not question.strip():
            return ToolResult(content="VALIDATION: question cannot be blank", is_error=True)
        if question is not None and _UNSAFE_QUESTION.search(question):
            return ToolResult(
                content=(
                    "NOT_ALLOWED: camera questions cannot identify people or make security claims"
                ),
                is_error=True,
            )
        return await _run_camera_check(runtime, state, device, question)

    return camera_check


async def _run_camera_check(
    runtime: CameraToolRuntime,
    state: CameraToolState,
    selector: str,
    question: str | None,
) -> object:
    claims = state.claims
    if claims.home_id is None or claims.member_id is None:
        return ToolResult(
            content="NOT_ALLOWED: camera access requires a verified home member", is_error=True
        )
    now = datetime.now(UTC)
    with state.read_pool.connection() as connection:
        access_error = camera_access_error(
            connection,
            claims,
            app_env=runtime.app_env,
            staging_override=runtime.billing_staging_override,
        )
    if access_error is not None:
        return ToolResult(content=access_error, is_error=True)
    cameras = select_cameras(state.read_pool, claims.home_id, selector)
    if not cameras:
        return ToolResult(
            content="DEVICE_NOT_FOUND: no camera matches this home and selector",
            is_error=True,
        )
    eligible_cameras = [
        camera
        for camera in cameras
        if metadata_only_media_status(camera.encryption_mode) is None and camera.is_online
    ]
    if not eligible_cameras:
        metadata = [
            camera_metadata_result(
                camera,
                metadata_only_media_status(camera.encryption_mode) or "DEVICE_OFFLINE",
            )
            for camera in cameras
        ]
        return {"cameras": metadata} if selector.casefold() == "all" else metadata[0]
    request_id = claims.request_id or claims.jti
    try:
        source = create_frame_source(
            runtime, state.pools, state.read_pool, claims.home_id, request_id
        )
    except SureSightError as error:
        return ToolResult(content=f"{error.code}: {error}", is_error=True)
    with state.pools.readwrite.connection() as connection:
        if not consume_camera_check(connection, claims, now):
            return ToolResult(
                content="RATE_LIMITED: camera_check limit is 3 per hour", is_error=True
            )
        notification_status = notify_person_at_home(
            connection,
            claims,
            request_id,
            runtime.notification_providers,
            runtime.delivery_metrics,
            now,
            app_env=runtime.app_env,
            staging_override=runtime.billing_staging_override,
        )
    if notification_status not in {"sent", "not_required"}:
        return ToolResult(
            content=(
                f"NOTIFICATION_UNAVAILABLE: person-at-home notice status is {notification_status}"
            ),
            is_error=True,
        )
    results = await _check_cameras(
        runtime, cameras, source, question, now, request_id, state.pools.readwrite
    )
    if question is None:
        results = _attach_camera_live_view_links(
            runtime,
            state,
            claims,
            cameras,
            eligible_cameras,
            results,
            request_id,
            now,
        )
    if selector.casefold() == "all":
        return {"cameras": results}
    return results[0]


async def _check_cameras(
    runtime: CameraToolRuntime,
    cameras: list[CameraRecord],
    source: FrameSource,
    question: str | None,
    now: datetime,
    request_id: str,
    write_pool: ConnectionPool[Connection[tuple[object, ...]]],
) -> list[dict[str, object]]:
    """Evaluate the selected cameras against the same frame and vision settings."""
    vision = BedrockVision(runtime.vision_settings)
    results: list[dict[str, object]] = []
    for camera in cameras:
        camera_result = await _check_camera(
            runtime, camera, source, vision, question, now, request_id, write_pool
        )
        camera_result["device"] = camera.short_ref
        camera_result["name"] = camera.name
        camera_result["checked_at"] = now.isoformat()
        results.append(camera_result)
    return results


def _attach_camera_live_view_links(
    runtime: CameraToolRuntime,
    state: CameraToolState,
    claims: SessionClaims,
    cameras: list[CameraRecord],
    eligible_cameras: list[CameraRecord],
    results: list[dict[str, object]],
    request_id: str,
    now: datetime,
) -> list[dict[str, object]]:
    """Issue ticket-bound snapshots after capture and attach explicit notice state."""
    snapshot_urls = {
        camera.id: str(result["media_url"])
        for camera, result in zip(cameras, results, strict=True)
        if isinstance(result.get("media_url"), str)
    }
    links, notice_status = issue_live_view_links(
        runtime,
        state.pools.readwrite,
        claims,
        eligible_cameras,
        request_id,
        now,
        snapshot_urls,
    )
    eligible_ids = {camera.id for camera in eligible_cameras}
    return [
        attach_live_view_link(
            result,
            links.get(camera.id),
            notice_status=notice_status if camera.id in eligible_ids else "not_required",
        )
        for camera, result in zip(cameras, results, strict=True)
    ]


async def _check_camera(
    runtime: CameraToolRuntime,
    camera: CameraRecord,
    source: FrameSource,
    vision: BedrockVision,
    question: str | None,
    now: datetime,
    request_id: str,
    write_pool: ConnectionPool[Connection[tuple[object, ...]]],
) -> dict[str, object]:
    metadata_status = metadata_only_media_status(camera.encryption_mode)
    if metadata_status is not None:
        return camera_metadata_result(camera, metadata_status)
    if not camera.is_online:
        return camera_metadata_result(camera, "DEVICE_OFFLINE")
    power = CapturePower.WIRED if camera.power_source == "wired" else CapturePower.BATTERY
    try:
        captured = await _capture_latest(runtime, camera, source, power, now)
    except SureSightError as error:
        return camera_metadata_result(camera, error.code, str(error))
    selected: bytes | None = None
    selected_for_analysis: bytes | None = None
    selected_digest: str | None = None
    snapshot_time = (
        datetime.fromtimestamp(captured.timestamp_ms / 1000, UTC)
        if captured.timestamp_ms is not None
        else None
    )
    for frame in captured.frames:
        try:
            analysis_frame = mask_ring_watermark_corners(frame)
            quality = check_frame(analysis_frame, baseline_signature=camera.baseline_signature)
        except ValueError:
            return camera_metadata_result(
                camera, "UNCLEAR", "The camera frame could not be decoded."
            )
        if quality.outcome is not LensOutcome.CLEAR:
            _record_health(
                write_pool,
                camera,
                request_id,
                quality.outcome.value,
                quality.crop_digest,
                now,
            )
            return await deliver_camera_frame(
                runtime,
                camera,
                quality.outcome.value,
                quality.outcome.value,
                frame,
                write_pool,
                snapshot_time,
            )
        selected = frame
        selected_for_analysis = analysis_frame
        selected_digest = quality.crop_digest
        break
    if selected is None:
        _record_health(write_pool, camera, request_id, "CAMERA_CANT_SEE", None, now)
        return camera_metadata_result(
            camera, "CAMERA_CANT_SEE", "The camera returned no usable frame."
        )
    _record_health(write_pool, camera, request_id, "clear", selected_digest, now)
    if question is None:
        return await deliver_camera_frame(
            runtime,
            camera,
            "LIVE_VIEW_UNAVAILABLE",
            "A recent frame is available; a live-view session is not configured.",
            selected,
            write_pool,
            snapshot_time,
        )
    if selected_for_analysis is None:
        raise RuntimeError("The selected camera frame is missing its in-memory analysis copy")
    return await _answer_question(
        runtime,
        camera,
        vision,
        question,
        selected,
        selected_for_analysis,
        write_pool,
        snapshot_time,
    )


def _record_health(
    write_pool: ConnectionPool[Connection[tuple[object, ...]]],
    camera: CameraRecord,
    request_id: str,
    outcome: str,
    frame_digest: str | None,
    now: datetime,
) -> None:
    """Feed on-demand deterministic frame quality into shared camera health."""
    with write_pool.connection() as connection:
        record_camera_quality_observation(
            connection,
            camera.home_id,
            camera.id,
            f"frame:{frame_digest}" if frame_digest is not None else f"camera_check:{request_id}",
            outcome,
            now,
            request_id,
        )


async def _capture_latest(
    runtime: CameraToolRuntime,
    camera: CameraRecord,
    source: FrameSource,
    power: CapturePower,
    now: datetime,
):
    return await capture_frames(
        source,
        CaptureRequest(
            device_id=camera.ring_device_id,
            since=now - timedelta(hours=24),
            power=power,
            stream_protocol=runtime.vision_settings.stream_protocol,
            live_transport_verified=runtime.vision_settings.live_transport_verified,
        ),
    )


async def _answer_question(
    runtime: CameraToolRuntime,
    camera: CameraRecord,
    vision: BedrockVision,
    question: str,
    selected: bytes,
    analysis_frame: bytes,
    write_pool: ConnectionPool[Connection[tuple[object, ...]]],
    captured_at: datetime | None,
) -> dict[str, object]:
    if not runtime.vision_settings.bedrock_enabled:
        return await deliver_camera_frame(
            runtime,
            camera,
            "UNCLEAR",
            "Camera image analysis is disabled.",
            selected,
            write_pool,
            captured_at,
        )
    try:
        answer = await vision.answer(analysis_frame, question)
    except (SureSightError, ValueError) as error:
        code = error.code if isinstance(error, SureSightError) else "UNCLEAR"
        return camera_metadata_result(camera, code, str(error))
    return await deliver_camera_frame(
        runtime, camera, "CLEAR", answer.answer, selected, write_pool, captured_at
    )
