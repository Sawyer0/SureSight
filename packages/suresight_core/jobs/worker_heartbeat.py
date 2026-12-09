"""Bounded async job work that renews and enforces worker leases."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from suresight_core.domain.errors import SureSightError

_HEARTBEAT_INTERVAL = 30


class WorkerLeaseLostError(SureSightError):
    """The worker's lease was fenced by another worker or expired."""

    def __init__(self) -> None:
        """Create a coded conflict for work whose lease is no longer owned."""
        super().__init__("CONFLICT", "The worker job lease is no longer owned")


async def run_with_heartbeat[T](
    operation: Callable[[], Awaitable[T]],
    heartbeat: Callable[[], bool],
    semaphore: asyncio.Semaphore,
) -> T:
    """Run bounded async work while renewing its lease every 30 seconds."""
    finished = asyncio.Event()

    async def maintain_lease() -> None:
        while not finished.is_set():
            try:
                await asyncio.wait_for(finished.wait(), timeout=_HEARTBEAT_INTERVAL)
            except TimeoutError:
                if not heartbeat():
                    raise WorkerLeaseLostError() from None

    async def run_operation() -> T:
        return await operation()

    async with semaphore:
        heartbeat_task = asyncio.create_task(maintain_lease())
        operation_task = asyncio.create_task(run_operation())
        try:
            done, _ = await asyncio.wait(
                {heartbeat_task, operation_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if heartbeat_task in done:
                await heartbeat_task
            return await operation_task
        finally:
            finished.set()
            heartbeat_task.cancel()
            operation_task.cancel() if not operation_task.done() else None
            await asyncio.gather(heartbeat_task, operation_task, return_exceptions=True)
