"""Create a bounded Ring WHEP session for an authenticated browser viewer."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from services.api.authentication import trusted_user_id
from services.api.live_camera_sdp import valid_ring_location, valid_sdp_answer, verified_video_offer
from services.api.live_camera_storage import (
    access_token,
    consume_ticket,
    discover_selected_camera,
    fail_ticket,
    record_session,
)
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.authz.live_view_tokens import LiveViewClaims
from suresight_core.db.live_camera_sessions import LiveCameraTicket
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.live_session_transport import (
    delete_ring_live_session,
    ring_whep_headers,
)

logger = logging.getLogger(__name__)


def _ring_start_error(status_code: int) -> HTTPException:
    """Map Ring's explicit offline response to the camera's offline state."""
    if status_code == 503:
        return HTTPException(status_code=503, detail="This camera is offline")
    return HTTPException(status_code=502, detail="Ring could not start a valid session")


class LiveCameraStartRoute:
    """Handle one browser offer and retain exact Ring cleanup state."""

    def __init__(self, settings: Settings, ring_settings: RingSettings) -> None:
        self.settings = settings
        self.ring_settings = ring_settings

    async def start(self, camera_id: UUID, request: Request) -> dict[str, str | int]:
        """Validate caller and SDP, atomically consume ticket, then negotiate Ring."""
        claims, sdp = await verified_video_offer(
            self.settings, camera_id, request, trusted_user_id(request)
        )
        try:
            camera = await run_in_threadpool(
                consume_ticket, self.settings, claims, datetime.now(UTC)
            )
        except PermissionError as error:
            raise HTTPException(status_code=403, detail=str(error)) from error
        if camera is None:
            raise HTTPException(status_code=409, detail="Live-view link was used or expired")
        return await self._open_session(camera, claims, sdp, request)

    async def _open_session(
        self,
        camera: LiveCameraTicket,
        claims: LiveViewClaims,
        sdp: bytes,
        request: Request,
    ) -> dict[str, str | int]:
        """Open Ring WHEP and persist its full Location and close deadline."""
        session_id = uuid4()
        ring_location: str | None = None
        session_persisted = False
        try:
            if camera.encryption_mode != "none":
                raise HTTPException(status_code=503, detail="This camera cannot start live view")
            discovered = await run_in_threadpool(
                discover_selected_camera,
                self.settings,
                self.ring_settings,
                camera.ring_link_id,
                camera.ring_device_id,
            )
            if not discovered.is_online or discovered.is_take:
                raise HTTPException(status_code=503, detail="This camera cannot start live view")
            token = await run_in_threadpool(
                access_token, self.settings, self.ring_settings, camera.ring_link_id
            )
            endpoint = (
                f"{self.ring_settings.api_base_url}/v1/devices/"
                f"{quote(discovered.ring_device_id, safe='')}/media/streaming/whep/sessions"
            )
            response = await request.app.state.ring_http_client.post(
                endpoint,
                content=sdp,
                headers=ring_whep_headers(
                    self.ring_settings,
                    token,
                    content_type="application/sdp",
                    accept="application/sdp",
                ),
                timeout=self.ring_settings.api_timeout_seconds,
            )
            returned_location = response.headers.get("location")
            if returned_location is not None and valid_ring_location(
                self.ring_settings.api_base_url, returned_location
            ):
                ring_location = returned_location
            if (
                response.status_code != 201
                or ring_location is None
                or not valid_sdp_answer(response)
            ):
                raise _ring_start_error(response.status_code)
            opened = datetime.now(UTC)
            cap_seconds = 60 if discovered.power_source == "wired" else 30
            session_persisted = await run_in_threadpool(
                record_session,
                self.settings,
                claims.jti,
                session_id,
                camera.ring_link_id,
                ring_location,
                opened,
                opened + timedelta(seconds=cap_seconds),
            )
            if not session_persisted:
                raise HTTPException(status_code=409, detail="Live session could not be saved")
            return {
                "session_id": str(session_id),
                "answer_sdp": response.text,
                "expires_in_seconds": cap_seconds,
            }
        except Exception as error:
            if isinstance(error, HTTPException):
                raise
            logger.error(
                "live_camera_session_start_failed",
                extra={
                    "event": "live_camera_session_start_failed",
                    "error_type": type(error).__name__,
                },
            )
            raise HTTPException(status_code=502, detail="Live camera setup failed") from error
        finally:
            if not session_persisted:
                await self._cleanup_failed_start(request, camera.ring_link_id, ring_location)
                try:
                    await run_in_threadpool(fail_ticket, self.settings, claims.jti)
                except Exception:
                    logger.exception(
                        "live_camera_ticket_failure_record_failed",
                        extra={"event": "live_camera_ticket_failure_record_failed"},
                    )

    async def _cleanup_failed_start(
        self, request: Request, ring_link_id: UUID, location: str | None
    ) -> None:
        """Close a validated upstream session while preserving the setup error."""
        if location is None:
            return
        try:
            token = await run_in_threadpool(
                access_token, self.settings, self.ring_settings, ring_link_id
            )
            await delete_ring_live_session(
                request.app.state.ring_http_client,
                location,
                token,
                float(self.ring_settings.api_timeout_seconds),
                self.ring_settings,
            )
        except Exception:
            logger.exception(
                "live_camera_start_cleanup_failed",
                extra={"event": "live_camera_start_cleanup_failed"},
            )
