"""Deliver checked camera frames or return safe metadata-only results."""

from __future__ import annotations

from datetime import UTC, datetime

from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.camera_tool_queries import CameraRecord
from services.mcp.camera_tool_runtime import CameraToolRuntime


async def deliver_camera_frame(
    runtime: CameraToolRuntime,
    camera: CameraRecord,
    status: str,
    summary: str,
    frame: bytes,
    write_pool: ConnectionPool[Connection[tuple[object, ...]]],
    captured_at: datetime | None = None,
) -> dict[str, object]:
    """Store a frame for delivery and return its short-lived URL."""
    try:
        delivered = runtime.media_store().store_for_delivery(camera.home_id, frame)
    except ValueError as error:
        return camera_metadata_result(camera, "MEDIA_DELIVERY_UNAVAILABLE", str(error))
    delivered_at = datetime.now(UTC)
    with write_pool.connection() as connection:
        connection.execute(
            """UPDATE app.devices
               SET last_delivered_snapshot_key = %s,
                   last_delivered_snapshot_delivered_at = %s,
                   last_delivered_snapshot_captured_at = %s
               WHERE id = %s AND home_id = %s""",
            (delivered.object_key, delivered_at, captured_at, camera.id, camera.home_id),
        )
    return {
        "device": camera.short_ref,
        "status": status,
        "summary": summary,
        "media_url": delivered.url,
        "expires_at": delivered.expires_at.isoformat(),
        "captured_at": captured_at.isoformat() if captured_at is not None else None,
    }


def camera_metadata_result(
    camera: CameraRecord, status: str, detail: str | None = None
) -> dict[str, object]:
    """Describe camera state without exposing Ring identity or a raw frame."""
    result: dict[str, object] = {
        "device": camera.short_ref,
        "name": camera.name,
        "status": status,
        "is_online": camera.is_online,
        "power_source": camera.power_source,
        "encryption_mode": camera.encryption_mode,
    }
    if detail is not None:
        result["detail"] = detail
    return result
