"""Run durable Ring webhook follow-up jobs from the worker service."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from services.worker.settings import Settings
from services.worker.supervision import LoopHealth
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.ring.settings import RingSettings
from suresight_core.ring.webhook_followups import (
    process_one_ring_webhook_followup as process_core_ring_webhook_followup,
)

logger = logging.getLogger(__name__)


async def run_ring_webhook_followup_loop(
    settings: Settings,
    ring_settings: RingSettings,
    *,
    stop: asyncio.Event,
    clock: Callable[[], datetime] | None = None,
    metrics: WorkerMetrics | None = None,
    health: LoopHealth | None = None,
) -> None:
    """Poll leased Ring webhook jobs until worker shutdown."""
    while not stop.is_set():
        if health is not None:
            health.heartbeat()
        now = datetime.now(UTC) if clock is None else clock()
        retry_delay = settings.ring_webhook_poll_interval_seconds
        try:
            processed = await asyncio.to_thread(
                process_one_ring_webhook_followup,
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
            logger.exception("worker_ring_webhook_poll_failed")
            if health is not None:
                retry_delay = health.failed()
        try:
            await asyncio.wait_for(stop.wait(), timeout=retry_delay)
        except TimeoutError:
            continue


def process_one_ring_webhook_followup(
    settings: Settings,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
    metrics: WorkerMetrics | None = None,
) -> bool:
    """Process one webhook job through the shared Ring core."""
    return process_core_ring_webhook_followup(
        settings.database_url,
        ring_settings,
        worker_id,
        now,
        None if metrics is None else metrics.observe_ring_webhook_age,
        None if metrics is None else metrics.observe_ring_token_refresh_failure,
        None if metrics is None else metrics.observe_unknown_ring_subtype,
    )
