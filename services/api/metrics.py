"""Bounded API operational counters."""

from __future__ import annotations

from threading import Lock

from suresight_core.telemetry import create_counter


class ApiMetrics:
    """Collect API process counters without request or account labels."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._ring_token_refresh_failures = 0
        self._otel_ring_token_refresh_failures = create_counter(
            "suresight_ring_token_refresh_failures_total"
        )

    def observe_ring_token_refresh_failure(self) -> None:
        """Count one unsuccessful Ring refresh attempt."""
        with self._lock:
            self._ring_token_refresh_failures += 1
        self._otel_ring_token_refresh_failures.add(1, {"service_name": "api"})

    def snapshot(self) -> dict[str, int]:
        """Return a copy of API metric counters."""
        with self._lock:
            return {"ring_token_refresh_failures_total": self._ring_token_refresh_failures}
