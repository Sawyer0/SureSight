"""Checks that Ring OAuth staging-token cleanup keeps its own worker loop."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from services.worker.ring_token_expiry import run_ring_token_expiry_loop
from services.worker.settings import Settings

from ring_sandbox import RingVerificationTag


class FixedClock:
    """Return one deterministic instant for the token cleanup sweep."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self) -> datetime:
        return self.instant


@pytest.mark.ring_behavior(tag=RingVerificationTag.ASSUMED.value)
async def test_ring_token_expiry_loop_uses_injected_clock() -> None:
    """Local cleanup of Ring OAuth staging tokens runs once and stops cleanly."""
    instant = datetime(2026, 12, 8, 12, tzinfo=UTC)
    settings = Settings(
        database_url="postgresql://worker@localhost/suresight",
        app_alembic_head="head",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
        ring_token_expiry_interval_seconds=60,
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    observed: list[tuple[Settings, datetime]] = []

    def sweep(sweep_settings: Settings, now: datetime) -> int:
        observed.append((sweep_settings, now))
        loop.call_soon_threadsafe(stop.set)
        return 0

    await run_ring_token_expiry_loop(
        settings,
        clock=FixedClock(instant),
        sweep=sweep,
        stop=stop,
    )

    assert observed == [(settings, instant)]
