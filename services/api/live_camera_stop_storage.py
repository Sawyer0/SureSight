"""Application-role access to owned live-session close state."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from psycopg import connect
from services.api.settings import Settings

from suresight_core.db.live_camera_sessions import (
    DueLiveCameraSession,
    live_camera_session_state,
    mark_live_camera_session_closed,
)


def load_owned_session(
    settings: Settings, session_id: UUID, user_id: UUID
) -> tuple[str, DueLiveCameraSession | None] | None:
    """Read one owned session's cleanup state through the application role."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return live_camera_session_state(connection, session_id, user_id)


def mark_closed(settings: Settings, session_id: UUID, now: datetime) -> None:
    """Persist explicit close after Ring accepted the exact Location DELETE."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        mark_live_camera_session_closed(connection, session_id, now)
