"""Validate browser offers and Ring responses for video-only WHEP sessions."""

from __future__ import annotations

from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import HTTPException, Request
from services.api.settings import Settings

from suresight_core.authz.live_view_tokens import (
    LiveViewClaims,
    LiveViewTokenError,
    verify_live_view_ticket,
)

_MAX_SDP_BYTES = 65536
_TICKET_HEADER = "X-SureSight-Live-View-Ticket"


async def verified_video_offer(
    settings: Settings, camera_id: UUID, request: Request, user_id: UUID
) -> tuple[LiveViewClaims, bytes]:
    """Validate ticket identity, request media type, and video-only receive SDP."""
    key = settings.live_view_signing_key
    if key is None:
        raise HTTPException(status_code=503, detail="Live viewing is not configured")
    try:
        claims = verify_live_view_ticket(
            request.headers.get(_TICKET_HEADER, ""), key.get_secret_value().encode("utf-8")
        )
    except (LiveViewTokenError, ValueError) as error:
        raise HTTPException(status_code=401, detail="Live-view ticket is invalid") from error
    if claims.user_id != user_id or claims.camera_id != camera_id:
        raise HTTPException(status_code=403, detail="Live-view ticket is not authorized")
    media_type = request.headers.get("content-type", "").split(";", maxsplit=1)[0]
    if media_type != "application/sdp":
        raise HTTPException(status_code=415, detail="Content-Type must be application/sdp")
    sdp = await request.body()
    if len(sdp) > _MAX_SDP_BYTES or not video_only_recvonly_sdp(sdp):
        raise HTTPException(status_code=422, detail="A video-only receive offer is required")
    return claims, sdp


def video_only_recvonly_sdp(sdp: bytes) -> bool:
    """Accept exactly one video media section with receive-only direction."""
    try:
        lines = sdp.decode("ascii").splitlines()
    except UnicodeDecodeError:
        return False
    media = [line for line in lines if line.startswith("m=")]
    if len(media) != 1 or not media[0].startswith("m=video "):
        return False
    return "a=recvonly" in lines and not any(
        line in {"a=sendrecv", "a=sendonly", "a=inactive"} for line in lines
    )


def valid_sdp_answer(response: httpx.Response) -> bool:
    """Require a non-empty SDP answer containing video and no audio section."""
    media_type = response.headers.get("content-type", "").split(";", maxsplit=1)[0]
    if media_type.strip().lower() != "application/sdp":
        return False
    try:
        lines = response.content.decode("ascii").splitlines()
    except UnicodeDecodeError:
        return False
    sections = [line for line in lines if line.startswith("m=")]
    return len(sections) == 1 and sections[0].startswith("m=video ")


def valid_ring_location(api_base_url: str, location: str) -> bool:
    """Reject relative and cross-origin Locations before any bearer DELETE."""
    api = urlsplit(api_base_url)
    session = urlsplit(location)
    return (
        session.scheme == api.scheme
        and session.netloc == api.netloc
        and session.path.startswith("/v1/devices/")
    )
