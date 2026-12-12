"""Issue one-use viewer links and notify the home owner."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from urllib.parse import quote, urlsplit
from uuid import UUID

from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.camera_tool_queries import CameraRecord
from services.mcp.camera_tool_runtime import CameraToolRuntime

from suresight_core.authz.live_view_tokens import LiveViewRole, mint_live_view_ticket
from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import Channel, Notification, NotificationProvider
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import require_ulid

logger = logging.getLogger(__name__)


def issue_live_view_links(
    runtime: CameraToolRuntime,
    write_pool: ConnectionPool[Connection[tuple[object, ...]]],
    claims: SessionClaims,
    cameras: list[CameraRecord],
    request_id: str,
    now: datetime,
    snapshot_urls: Mapping[UUID, str] | None = None,
) -> tuple[dict[UUID, str], str]:
    """Notify the owner, persist one-use tickets, and return camera-bound links."""
    if not cameras:
        return {}, "not_required"
    require_ulid(request_id)
    with write_pool.connection() as connection:
        owner_status = notify_live_view_owner(
            connection,
            claims,
            request_id,
            runtime.notification_providers,
            runtime.delivery_metrics,
            now,
            app_env=runtime.app_env,
            staging_override=runtime.billing_staging_override,
        )
    if owner_status not in {"sent", "not_required"}:
        logger.warning("live_view_link_unavailable", extra={"reason": owner_status})
        return {}, owner_status
    links: dict[UUID, str] = {}
    for camera in cameras:
        try:
            with write_pool.connection() as connection, connection.transaction():
                links[camera.id] = issue_live_view_link(
                    runtime,
                    connection,
                    claims,
                    camera.id,
                    now,
                    (snapshot_urls or {}).get(camera.id),
                )
        except (SureSightError, ValueError) as error:
            code = error.code if isinstance(error, SureSightError) else "INVALID_LIVE_VIEW_CONFIG"
            logger.warning("live_view_link_unavailable", extra={"reason": code})
    return links, owner_status


def attach_live_view_link(
    result: dict[str, object], link: str | None, *, notice_status: str = "sent"
) -> dict[str, object]:
    """Expose a viewer link alongside a successful snapshot fallback."""
    if link is not None:
        result["live_view_url"] = link
        result["live_view_status"] = "AVAILABLE"
        if result.get("status") == "LIVE_VIEW_UNAVAILABLE":
            result["status"] = "LIVE_VIEW_AVAILABLE"
            result["summary"] = "A live camera view is ready."
        elif result.get("status") == "LIVE_TRANSPORT_UNVERIFIED":
            result["summary"] = "A live camera view is ready."
    elif notice_status == "deferred":
        result["live_view_status"] = "NOTICE_DEFERRED"
        result["summary"] = (
            "The owner notice is deferred during quiet hours; no live link was issued."
        )
    elif result.get("status") == "LIVE_TRANSPORT_UNVERIFIED":
        result["summary"] = "Live transport is unverified and no recent snapshot is available."
    return result


def issue_live_view_link(
    runtime: CameraToolRuntime,
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    camera_id: UUID,
    now: datetime,
    snapshot_url: str | None = None,
) -> str:
    """Persist a one-use ticket and return its browser viewer URL."""
    if runtime.live_view_signing_key is None or runtime.app_origin is None:
        raise SureSightError("NOT_CONFIGURED", "Live-view signing key or app origin is missing")
    if claims.user_id is None or claims.home_id is None or claims.member_id is None:
        raise SureSightError("NOT_ALLOWED", "Live-view tickets require a verified member")
    origin = _validate_app_origin(runtime.app_origin)
    token, ticket = mint_live_view_ticket(
        signing_key=runtime.live_view_signing_key,
        user_id=claims.user_id,
        member_id=claims.member_id,
        home_id=claims.home_id,
        camera_id=camera_id,
        role=_ticket_role(claims.role),
        is_person_at_home=claims.is_person_at_home,
        snapshot_url=snapshot_url,
        now=int(now.timestamp()),
    )
    connection.execute(
        """INSERT INTO app.live_camera_sessions
           (ticket_id, user_id, member_id, home_id, device_id, role,
            is_person_at_home, ticket_expires_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (
            ticket.jti,
            claims.user_id,
            claims.member_id,
            claims.home_id,
            camera_id,
            ticket.role,
            ticket.is_person_at_home,
            datetime.fromtimestamp(ticket.exp, UTC),
        ),
    )
    return f"{origin}/live/{quote(token, safe='')}"


def notify_live_view_owner(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    request_id: str,
    providers: Mapping[Channel, NotificationProvider],
    metrics: DeliveryMetrics,
    now: datetime,
    *,
    app_env: str = "production",
    staging_override: bool = False,
) -> str:
    """Send a generic live-look-in notice to the accepted holder member."""
    if claims.home_id is None or claims.user_id is None:
        return "not_required"
    require_ulid(request_id)
    row = connection.execute(
        """SELECT member.id, member.user_id FROM app.members AS member
           JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.home_id = %s AND member.role = 'holder'
             AND member.invite_status = 'accepted' AND member.user_id = home.holder_user_id""",
        (claims.home_id,),
    ).fetchone()
    if row is None:
        return "owner_missing"
    owner_id, owner_user_id = row
    if not isinstance(owner_id, UUID) or not isinstance(owner_user_id, UUID):
        raise RuntimeError("Postgres returned invalid owner membership data")
    if owner_user_id == claims.user_id:
        return "not_required"
    notification = Notification(
        home_id=claims.home_id,
        member_id=owner_id,
        kind="camera_check",
        request_id=request_id,
        body="A home member started live camera viewing.",
    )
    result = deliver_notification(
        connection,
        notification,
        providers,
        metrics,
        now,
        text_enabled="text" in providers,
        app_env=app_env,
        staging_override=staging_override,
    )
    return result.status


def _ticket_role(role: str) -> LiveViewRole:
    """Narrow authenticated role values to roles eligible for live viewing."""
    if role not in {"holder", "manager", "circle_member"}:
        raise SureSightError("FORBIDDEN_ROLE", "This member cannot start live camera viewing")
    return cast(LiveViewRole, role)


def _validate_app_origin(value: str) -> str:
    """Require a secure browser origin or a local development origin."""
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("The configured app origin is invalid")
    if parsed.scheme != "https:" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("The configured app origin must use HTTPS")
    return value.rstrip("/")
