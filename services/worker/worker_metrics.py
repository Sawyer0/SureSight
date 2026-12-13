"""Bounded worker metrics without home or member labels."""

from __future__ import annotations

from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.telemetry import create_counter


class WorkerMetrics:
    """Keep bounded worker observations without home or member labels."""

    def __init__(self) -> None:
        self.delivery = DeliveryMetrics()
        self.oldest_queued: dict[str, float] = {}
        self.dead_jobs_by_urgency = {"critical": 0, "ticket": 0}
        self.ring_webhook_ages: list[float] = []
        self.ring_token_refresh_failures = 0
        self.unknown_ring_subtypes = 0
        self._otel_ring_token_refresh_failures = create_counter(
            "suresight_ring_token_refresh_failures_total"
        )
        self._otel_unknown_ring_subtypes = create_counter("suresight_ring_unknown_subtypes_total")

    def observe_ring_webhook_age(self, age_seconds: float) -> None:
        if age_seconds < 0:
            raise ValueError("Ring webhook age cannot be negative")
        self.ring_webhook_ages.append(age_seconds)
        if len(self.ring_webhook_ages) > 1000:
            del self.ring_webhook_ages[:-1000]

    def observe_ring_token_refresh_failure(self) -> None:
        self.ring_token_refresh_failures += 1
        self._otel_ring_token_refresh_failures.add(1, {"service_name": "worker"})

    def observe_unknown_ring_subtype(self) -> None:
        """Count unknown labels without adding provider strings as metric labels."""
        self.unknown_ring_subtypes += 1
        self._otel_unknown_ring_subtypes.add(1, {"service_name": "worker"})

    def snapshot(self) -> dict[str, object]:
        return {
            "worker_jobs_oldest_queued_seconds": dict(self.oldest_queued),
            "worker_dead_jobs_total": dict(self.dead_jobs_by_urgency),
            "ring_webhook_age_seconds": tuple(self.ring_webhook_ages[-1000:]),
            "ring_token_refresh_failures_total": self.ring_token_refresh_failures,
            "ring_unknown_subtypes_total": self.unknown_ring_subtypes,
            **self.delivery.snapshot(),
        }
