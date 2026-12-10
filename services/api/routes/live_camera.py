"""Register browser live-camera endpoints by operation."""

from __future__ import annotations

from fastapi import FastAPI
from services.api.settings import Settings

from suresight_core.ring.settings import RingSettings


def register_live_camera_start_route(
    app: FastAPI, settings: Settings, ring_settings: RingSettings
) -> None:
    """Register the authenticated single-use-ticket WHEP start endpoint."""
    from services.api.routes.live_camera_start import LiveCameraStartRoute

    app.add_api_route(
        "/v1/live/{camera_id}/sessions",
        LiveCameraStartRoute(settings, ring_settings).start,
        methods=["POST"],
    )


def register_live_camera_stop_route(
    app: FastAPI, settings: Settings, ring_settings: RingSettings
) -> None:
    """Register the authenticated owner-only WHEP stop endpoint."""
    from services.api.routes.live_camera_stop import LiveCameraStopRoute

    app.add_api_route(
        "/v1/live/sessions/{session_id}",
        LiveCameraStopRoute(settings, ring_settings).stop,
        methods=["DELETE"],
        status_code=204,
    )
