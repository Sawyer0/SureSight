"""Application-role persistence and Ring identity lookup for live sessions."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from psycopg import connect
from services.api.routes.ring_clients import ring_client_with_access_token
from services.api.settings import Settings

from suresight_core.authz.live_camera_access import live_camera_access_error
from suresight_core.authz.live_view_tokens import LiveViewClaims
from suresight_core.db.live_camera_sessions import (
    LiveCameraTicket,
    consume_live_camera_ticket,
    fail_live_camera_ticket,
    record_live_camera_session,
)
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.device_discovery import DiscoveredCamera, discover_cameras
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token


def consume_ticket(
    settings: Settings, claims: LiveViewClaims, now: datetime
) -> LiveCameraTicket | None:
    """Recheck current identity and atomically consume the ticket nonce."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        denied = live_camera_access_error(
            connection,
            claims.user_id,
            claims.member_id,
            claims.home_id,
            claims.role,
            claims.is_person_at_home,
            app_env=settings.app_env,
            staging_override=settings.billing_staging_override,
        )
        if denied is not None:
            raise PermissionError(denied)
        return consume_live_camera_ticket(connection, claims, now)


def access_token(settings: Settings, ring_settings: RingSettings, link_id: UUID) -> str:
    """Load a current Ring credential through the serialized refresh path."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return get_ring_token(connection, link_id, ring_settings, new_ulid())


def discover_selected_camera(
    settings: Settings, ring_settings: RingSettings, link_id: UUID, device_id: str
) -> DiscoveredCamera:
    """Resolve the stored camera only through Ring's current device inventory."""
    token = access_token(settings, ring_settings, link_id)
    client = ring_client_with_access_token(ring_settings, token, link_id)
    cameras = discover_cameras(client, frozenset({device_id}))
    if len(cameras) != 1:
        raise SureSightError("RING_DEVICE_NOT_AVAILABLE", "Camera is absent from Ring inventory")
    return cameras[0]


def record_session(
    settings: Settings,
    ticket_id: str,
    session_id: UUID,
    link_id: UUID,
    location: str,
    opened_at: datetime,
    close_at: datetime,
) -> bool:
    """Persist the complete Ring Location and power-specific deadline."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return record_live_camera_session(
            connection, ticket_id, session_id, link_id, location, opened_at, close_at
        )


def fail_ticket(settings: Settings, ticket_id: str) -> None:
    """Record a WHEP start that could not be retained as an active session."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        fail_live_camera_ticket(connection, ticket_id)
