"""Periodic cleanup of expired, unclaimed Ring OAuth tokens."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Protocol
from uuid import UUID

from services.worker.settings import Settings
from services.worker.supervision import LoopHealth

from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.oauth import delete_expired_unclaimed_ring_tokens
from suresight_core.ring.oauth_client import RingTokenRefreshError
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import RingLinkBrokenError, get_ring_token
from suresight_core.telemetry import create_histogram

logger = logging.getLogger(__name__)
_SWEEP_DURATION = create_histogram("ring_token_expiry_sweep_duration", unit="s")


class Clock(Protocol):
    """Supply the current UTC instant to the cleanup loop."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        ...


class SystemClock:
    """Read the system UTC clock for production cleanup sweeps."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        return datetime.now(UTC)


TokenExpirySweep = Callable[[Settings, datetime], int]


def sweep_expired_ring_tokens(
    settings: Settings,
    now: datetime,
    ring_settings: RingSettings | None = None,
    observe_refresh_failure: Callable[[], None] | None = None,
) -> int:
    """Clean staged tokens and refresh active links due for their daily rotation."""
    with connect_worker_database(settings.database_url) as connection:
        deleted = delete_expired_unclaimed_ring_tokens(connection, now)
    refreshed = 0
    if ring_settings is not None:
        with connect_worker_database(settings.database_url) as connection:
            rows = connection.execute(
                """SELECT id FROM app.ring_links
                   WHERE status = 'active'
                     AND (last_refreshed_at IS NULL OR last_refreshed_at <= %s)
                   ORDER BY last_refreshed_at NULLS FIRST, id""",
                (now - timedelta(hours=24),),
            ).fetchall()
        for row in rows:
            link_id = row[0]
            if not isinstance(link_id, UUID):
                raise RuntimeError("Postgres returned an invalid Ring link ID")

            def observe_proactive_refresh() -> None:
                nonlocal refreshed
                refreshed += 1

            try:
                with connect_worker_database(settings.database_url) as connection:
                    get_ring_token(
                        connection,
                        link_id,
                        ring_settings,
                        request_id=new_ulid(),
                        clock=_FixedClock(now),
                        observe_refresh_failure=observe_refresh_failure,
                        refresh_if_older_than=timedelta(hours=24),
                        observe_proactive_refresh=observe_proactive_refresh,
                    )
            except RingLinkBrokenError:
                logger.info(
                    "worker_ring_proactive_refresh_link_broken",
                    extra={"event": "worker_ring_proactive_refresh_link_broken"},
                )
            except RingTokenRefreshError as error:
                logger.exception(
                    "worker_ring_proactive_refresh_failed",
                    extra={
                        "event": "worker_ring_proactive_refresh_failed",
                        "error_code": error.code,
                    },
                )
                continue
    if deleted:
        logger.info(
            "worker_unclaimed_ring_tokens_expired",
            extra={"event": "worker_unclaimed_ring_tokens_expired", "count": deleted},
        )
    if refreshed:
        logger.info(
            "worker_ring_tokens_proactively_refreshed",
            extra={"event": "worker_ring_tokens_proactively_refreshed", "count": refreshed},
        )
    return deleted


class _FixedClock:
    """Supply one sweep timestamp to deterministic Ring token rotation."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


async def run_ring_token_expiry_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    sweep: TokenExpirySweep = sweep_expired_ring_tokens,
    stop: asyncio.Event,
    health: LoopHealth | None = None,
) -> None:
    """Periodically remove expired Ring OAuth staging tokens."""
    current_clock = clock or SystemClock()
    while not stop.is_set():
        if health is not None:
            health.heartbeat()
        retry_delay = settings.ring_token_expiry_interval_seconds
        started_at = perf_counter()
        try:
            deleted_count = await asyncio.to_thread(sweep, settings, current_clock.now())
            if health is not None:
                health.succeeded()
            if deleted_count:
                logger.info(
                    "worker_ring_token_expiry_sweep_completed",
                    extra={
                        "event": "worker_ring_token_expiry_sweep_completed",
                        "count": deleted_count,
                    },
                )
        except RuntimeError:
            raise
        except Exception:
            logger.exception(
                "worker_ring_token_expiry_sweep_failed",
                extra={"event": "worker_ring_token_expiry_sweep_failed"},
            )
            if health is not None:
                retry_delay = health.failed()
        finally:
            _SWEEP_DURATION.record(perf_counter() - started_at, {"service_name": "worker"})
        try:
            await asyncio.wait_for(stop.wait(), timeout=retry_delay)
        except TimeoutError:
            continue
