"""Health state shared by worker loop supervisors and readiness checks."""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic, time


@dataclass
class LoopHealth:
    """Track the heartbeat and recent failures for one worker loop."""

    poll_interval_seconds: float
    last_heartbeat_at: float | None = None
    last_heartbeat_timestamp_seconds: float | None = None
    last_success_timestamp_seconds: float | None = None
    consecutive_failures: int = 0
    state: str = "starting"
    task_done: bool = False

    def heartbeat(self) -> None:
        """Record loop progress using the monotonic clock."""
        self.last_heartbeat_at = monotonic()
        self.last_heartbeat_timestamp_seconds = time()
        if not self.task_done and self.state == "starting":
            self.state = "healthy"

    def succeeded(self) -> None:
        """Clear the transient failure streak after a successful tick."""
        self.consecutive_failures = 0
        self.last_success_timestamp_seconds = time()
        if not self.task_done:
            self.state = "healthy"

    def failed(self) -> float:
        """Record a transient failure and return its capped retry delay."""
        self.consecutive_failures += 1
        if self.consecutive_failures >= 10:
            self.state = "degraded"
        exponent = min(self.consecutive_failures - 1, 16)
        return min(self.poll_interval_seconds * 2**exponent, 60)

    def finished(self) -> None:
        """Mark an unexpectedly completed loop as unavailable."""
        self.task_done = True
        self.state = "stopped"
