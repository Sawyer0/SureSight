"""Verified Ring media source construction for MCP camera requests."""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.camera_tool_queries import active_ring_link
from services.mcp.camera_tool_runtime import CameraToolRuntime
from services.mcp.database import ToolDatabasePools

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token
from suresight_core.vision.capture_contracts import FrameSource
from suresight_core.vision.ring_media import RingMediaSource


class UnverifiedLiveSession:
    """Reject live capture until the partner transport is verified on the kit."""

    def url_for(self, device_id: str, protocol: str) -> str:
        raise SureSightError(
            "LIVE_TRANSPORT_UNVERIFIED",
            "Live RTSPS/WHEP transport has not been verified on the Ring kit",
        )


def create_frame_source(
    runtime: CameraToolRuntime,
    pools: ToolDatabasePools,
    read_pool: ConnectionPool[Connection[tuple[object, ...]]],
    home_id: UUID,
    request_id: str,
) -> FrameSource:
    """Build one Ring media source or fail explicitly when credentials are absent."""
    factory = runtime.frame_source_factory
    link_id = active_ring_link(read_pool, home_id)
    if link_id is None:
        raise SureSightError("RING_LINK_BROKEN", "No active Ring link is available")
    if factory is not None:
        return factory(pools, link_id, request_id)
    settings = runtime.ring_settings
    if settings is None:
        raise SureSightError("NOT_CONFIGURED", "Ring camera access is not configured")
    client = RingClient(
        settings,
        link_id,
        lambda requested_link: _ring_token(pools.readwrite, requested_link, settings, request_id),
    )
    if runtime.whep_http_client is None:
        raise SureSightError("NOT_CONFIGURED", "WHEP HTTP client is not configured")
    return RingMediaSource(
        client,
        UnverifiedLiveSession(),
        http_client=runtime.whep_http_client,
        api_base_url=settings.api_base_url,
        ice_server_url=runtime.vision_settings.whep_stun_url,
        ring_settings=settings,
    )


def _ring_token(
    pool: ConnectionPool[Connection[tuple[object, ...]]],
    link_id: UUID,
    settings: RingSettings,
    request_id: str,
) -> str:
    with pool.connection() as connection:
        return get_ring_token(connection, link_id, settings, request_id)
