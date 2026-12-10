"""Bounded worker metrics without home or member labels."""

from __future__ import annotations

from suresight_core.channels.delivery_metrics import DeliveryMetrics


class WorkerMetrics:
    """Keep bounded worker observations without home or member labels."""

    def __init__(self) -> None:
        self.delivery = DeliveryMetrics()
        self.oldest_queued: dict[str, float] = {}
        self.prompt_latencies: list[float] = []

    def observe_prompt(self, latency_seconds: float) -> None:
        if latency_seconds < 0:
            raise ValueError("Prompt latency cannot be negative")
        self.prompt_latencies.append(latency_seconds)

    def snapshot(self) -> dict[str, object]:
        return {
            "worker_jobs_oldest_queued_seconds": dict(self.oldest_queued),
            "check_in_prompt_latency_seconds": tuple(self.prompt_latencies[-1000:]),
            **self.delivery.snapshot(),
        }
