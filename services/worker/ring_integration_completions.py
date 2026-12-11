"""Run durable Ring Appstore integration-completion retries."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from services.worker.settings import Settings
from services.worker.supervision import LoopHealth
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.ring.integration_completion import (
    process_ring_integration_completion,
)
from suresight_core.ring.settings import RingSettings

logger = logging.getLogger(__name__)


async def run_ring_integration_completion_loop(
    settings: Settings,
    ring_settings: RingSettings,
    *,
    stop: asyncio.Event,
    clock: Callable[[], datetime] | None = None,
    metrics: WorkerMetrics | None = None,
    health: LoopHealth | None = None,
) -> None:
    """Poll due Ring integration-completion jobs until worker shutdown."""
    while not stop.is_set():
        if health is not None:
            health.heartbeat()
        now = datetime.now(UTC) if clock is None else clock()
        retry_delay = settings.ring_webhook_poll_interval_seconds
        try:
            processed = await asyncio.to_thread(
                process_one_ring_integration_completion,
                settings,
                ring_settings,
                settings.worker_id,
                now,
                metrics,
            )
            if health is not None:
                health.succeeded()
            if processed:
                continue
        except RuntimeError:
            raise
        except Exception:
            logger.exception("worker_ring_integration_poll_failed")
            if health is not None:
                retry_delay = health.failed()
        try:
            await asyncio.wait_for(stop.wait(), timeout=retry_delay)
        except TimeoutError:
            continue


def process_one_ring_integration_completion(
    settings: Settings,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
    metrics: WorkerMetrics | None = None,
) -> bool:
    """Process the next due integration-completion job through Ring core."""
    result = process_ring_integration_completion(
        settings.database_url,
        ring_settings,
        worker_id,
        now,
        observe_refresh_failure=(
            None if metrics is None else metrics.observe_ring_token_refresh_failure
        ),
    )
    return result is not None
