"""Close an owned Ring WHEP session using its complete Location URL."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, Request, Response
from services.api.authentication import trusted_user_id
from services.api.live_camera_stop_storage import load_owned_session, mark_closed
from services.api.live_camera_storage import access_token
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.live_session_transport import delete_ring_live_session


class LiveCameraStopRoute:
    """Serve idempotent owner-only live-session close operations."""

    def __init__(self, settings: Settings, ring_settings: RingSettings) -> None:
        self.settings = settings
        self.ring_settings = ring_settings

    async def stop(self, session_id: UUID, request: Request) -> Response:
        """Delete Ring's exact Location and mark the SureSight session closed."""
        user_id = trusted_user_id(request)
        owned_state = await run_in_threadpool(
            load_owned_session, self.settings, session_id, user_id
        )
        if owned_state is None:
            raise HTTPException(status_code=404, detail="Live session was not found")
        status, session = owned_state
        if status == "closed":
            return Response(status_code=204)
        if session is None:
            raise HTTPException(status_code=404, detail="Live session was not found")
        token = await run_in_threadpool(
            access_token, self.settings, self.ring_settings, session.ring_link_id
        )
        try:
            await delete_ring_live_session(
                request.app.state.ring_http_client,
                session.ring_location_url,
                token,
                float(self.ring_settings.api_timeout_seconds),
                self.ring_settings,
            )
        except SureSightError as error:
            raise HTTPException(
                status_code=502, detail="Ring could not close the live session"
            ) from error
        await run_in_threadpool(mark_closed, self.settings, session_id, datetime.now(UTC))
        return Response(status_code=204)
