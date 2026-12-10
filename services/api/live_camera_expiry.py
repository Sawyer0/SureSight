"""Close overdue Ring live sessions from durable Postgres state."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

import httpx
from psycopg import connect
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.db.live_camera_sessions import (
    DueLiveCameraSession,
    due_live_camera_sessions,
    mark_live_camera_session_closed,
    record_live_camera_close_failure,
)
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token
from suresight_core.vision.live_session_transport import delete_ring_live_session

logger = logging.getLogger(__name__)
_EXPIRY_POLL_SECONDS = 1.0
_EXPIRY_BATCH_SIZE = 50


async def close_overdue_live_sessions(
    settings: Settings,
    ring_settings: RingSettings,
    http_client: httpx.AsyncClient,
    now: datetime,
) -> int:
    """Close a bounded set of due sessions and preserve failed cleanup for retry."""
    sessions = await run_in_threadpool(_load_due_sessions, settings.database_url, now)
    closed = 0
    for session in sessions:
        try:
            token = await run_in_threadpool(
                _access_token, settings.database_url, ring_settings, session.ring_link_id
            )
            await delete_ring_live_session(
                http_client,
                session.ring_location_url,
                token,
                float(ring_settings.api_timeout_seconds),
                ring_settings,
            )
            if await run_in_threadpool(
                _mark_closed, settings.database_url, session.session_id, now
            ):
                closed += 1
        except Exception as error:
            error_type = type(error).__name__
            try:
                await run_in_threadpool(
                    _record_close_failure,
                    settings.database_url,
                    session.session_id,
                    datetime.now(UTC),
                )
            except Exception as persistence_error:
                logger.error(
                    "live_camera_close_retry_state_failed",
                    extra={"event": "live_camera_close_retry_state_failed"},
                )
                error_type = type(persistence_error).__name__
            logger.error(
                "live_camera_session_expiry_failed",
                extra={
                    "event": "live_camera_session_expiry_failed",
                    "error_type": error_type,
                },
            )
    return closed


async def run_live_camera_expiry_loop(
    settings: Settings,
    ring_settings: RingSettings,
    http_client: httpx.AsyncClient,
    stop: asyncio.Event,
) -> None:
    """Poll durable session deadlines and retry cleanup after process restarts."""
    while not stop.is_set():
        try:
            await close_overdue_live_sessions(
                settings, ring_settings, http_client, datetime.now(UTC)
            )
        except Exception:
            logger.exception(
                "live_camera_expiry_sweep_failed",
                extra={"event": "live_camera_expiry_sweep_failed"},
            )
        try:
            await asyncio.wait_for(stop.wait(), timeout=_EXPIRY_POLL_SECONDS)
        except TimeoutError:
            continue


def _load_due_sessions(database_url: str, now: datetime) -> tuple[DueLiveCameraSession, ...]:
    """Read due sessions through the configured runtime database role."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return due_live_camera_sessions(connection, now, _EXPIRY_BATCH_SIZE)


def _access_token(database_url: str, ring_settings: RingSettings, ring_link_id: UUID) -> str:
    """Refresh or load a Ring token under the link row's refresh lock."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return get_ring_token(connection, ring_link_id, ring_settings, new_ulid())


def _mark_closed(database_url: str, session_id: UUID, now: datetime) -> bool:
    """Persist successful cleanup and remove the private Location from storage."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return mark_live_camera_session_closed(connection, session_id, now)


def _record_close_failure(database_url: str, session_id: UUID, now: datetime) -> bool:
    """Persist bounded cleanup retry timing without retaining exception details."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return record_live_camera_close_failure(connection, session_id, now)
