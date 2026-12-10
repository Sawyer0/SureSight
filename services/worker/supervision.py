"""Health state shared by worker loop supervisors and readiness checks."""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any

from psycopg import Connection, connect


def connect_worker_database(
    database_url: str, *, autocommit: bool = True
) -> Connection[tuple[Any, ...]]:
    """Open a worker database connection with bounded connect and statement timeouts."""
    return connect(
        database_url,
        autocommit=autocommit,
        prepare_threshold=None,
        connect_timeout=5,
        options="-c statement_timeout=30000",
    )


@dataclass
class LoopHealth:
    """Track the heartbeat and recent failures for one worker loop."""

    poll_interval_seconds: float
    last_heartbeat_at: float | None = None
    consecutive_failures: int = 0
    state: str = "starting"
    task_done: bool = False

    def heartbeat(self) -> None:
        """Record loop progress using the monotonic clock."""
        self.last_heartbeat_at = monotonic()
        if not self.task_done and self.state == "starting":
            self.state = "healthy"

    def succeeded(self) -> None:
        """Clear the transient failure streak after a successful tick."""
        self.consecutive_failures = 0
        if not self.task_done:
            self.state = "healthy"

    def failed(self) -> float:
        """Record a transient failure and return its capped retry delay."""
        self.consecutive_failures += 1
        if self.consecutive_failures >= 10:
            self.state = "degraded"
        return min(self.poll_interval_seconds * 2 ** (self.consecutive_failures - 1), 60)

    def finished(self) -> None:
        """Mark an unexpectedly completed loop as unavailable."""
        self.task_done = True
        self.state = "stopped"
