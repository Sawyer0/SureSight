"""Bounded worker metrics without home or member labels."""

from __future__ import annotations

from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.telemetry import create_counter, create_histogram


class WorkerMetrics:
    """Keep bounded worker observations without home or member labels."""

    def __init__(self) -> None:
        self.delivery = DeliveryMetrics()
        self.oldest_queued: dict[str, float] = {}
        self.prompt_latencies: list[float] = []
        self.ring_webhook_ages: list[float] = []
        self.ring_token_refresh_failures = 0
        self._otel_ring_token_refresh_failures = create_counter(
            "suresight_ring_token_refresh_failures_total"
        )
        self._otel_prompt_latency = create_histogram(
            "suresight_worker_prompt_latency_seconds", unit="s"
        )

    def observe_ring_webhook_age(self, age_seconds: float) -> None:
        if age_seconds < 0:
            raise ValueError("Ring webhook age cannot be negative")
        self.ring_webhook_ages.append(age_seconds)
        if len(self.ring_webhook_ages) > 1000:
            del self.ring_webhook_ages[:-1000]

    def observe_ring_token_refresh_failure(self) -> None:
        self.ring_token_refresh_failures += 1
        self._otel_ring_token_refresh_failures.add(1, {"service_name": "worker"})

    def observe_prompt(self, latency_seconds: float) -> None:
        if latency_seconds < 0:
            raise ValueError("Prompt latency cannot be negative")
        self.prompt_latencies.append(latency_seconds)
        if len(self.prompt_latencies) > 1000:
            del self.prompt_latencies[:-1000]
        self._otel_prompt_latency.record(latency_seconds, {"service_name": "worker"})

    def snapshot(self) -> dict[str, object]:
        return {
            "worker_jobs_oldest_queued_seconds": dict(self.oldest_queued),
            "check_in_prompt_latency_seconds": tuple(self.prompt_latencies[-1000:]),
            "ring_webhook_age_seconds": tuple(self.ring_webhook_ages[-1000:]),
            "ring_token_refresh_failures_total": self.ring_token_refresh_failures,
            **self.delivery.snapshot(),
        }
