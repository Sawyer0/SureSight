"""Bounded worker metrics without home or member labels."""

from __future__ import annotations

from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.telemetry import create_counter, create_histogram


class WorkerMetrics:
    """Keep bounded worker observations without home or member labels."""

    def __init__(self) -> None:
        self.delivery = DeliveryMetrics()
        self.oldest_queued: dict[str, float] = {}
        self.undelivered_expected_check_ins = 0
        self.dead_jobs_by_urgency = {"critical": 0, "ticket": 0}
        self.overdue_emergency_first_contacts = 0
        self.prompt_latencies: list[float] = []
        self.ring_webhook_ages: list[float] = []
        self.ring_token_refresh_failures = 0
        self.unknown_ring_subtypes = 0
        self._otel_ring_token_refresh_failures = create_counter(
            "suresight_ring_token_refresh_failures_total"
        )
        self._otel_unknown_ring_subtypes = create_counter(
            "suresight_ring_unknown_subtypes_total"
        )
        self._otel_prompt_latency = create_histogram(
            "suresight_worker_prompt_latency_seconds", unit="s"
        )
        self._otel_slo_evaluations = create_counter("suresight_slo_evaluations_total")
        self._otel_emergency_first_contact_latency = create_histogram(
            "suresight_emergency_first_contact_latency_seconds", unit="s"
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

    def observe_unknown_ring_subtype(self) -> None:
        """Count unknown labels without adding provider strings as metric labels."""
        self.unknown_ring_subtypes += 1
        self._otel_unknown_ring_subtypes.add(1, {"service_name": "worker"})

    def observe_prompt(self, latency_seconds: float) -> None:
        if latency_seconds < 0:
            raise ValueError("Prompt latency cannot be negative")
        self.prompt_latencies.append(latency_seconds)
        if len(self.prompt_latencies) > 1000:
            del self.prompt_latencies[:-1000]
        self._otel_prompt_latency.record(latency_seconds, {"service_name": "worker"})

    def observe_slo_outcome(
        self, sli_name: str, outcome: str, latency_seconds: float | None
    ) -> None:
        """Record a daily SLI outcome without home, member, or event identifiers."""
        if sli_name not in {"check_in_prompt", "emergency_first_contact"}:
            raise ValueError("SLO metric name is not supported")
        if outcome not in {"good", "missing"}:
            raise ValueError("SLO metric outcome is not supported")
        if latency_seconds is not None and latency_seconds < 0:
            raise ValueError("SLO latency cannot be negative")
        self._otel_slo_evaluations.add(1, {"sli_name": sli_name, "outcome": outcome})
        if sli_name == "emergency_first_contact" and latency_seconds is not None:
            self._otel_emergency_first_contact_latency.record(
                latency_seconds, {"sli_name": sli_name}
            )

    def snapshot(self) -> dict[str, object]:
        return {
            "worker_jobs_oldest_queued_seconds": dict(self.oldest_queued),
            "worker_expected_check_ins_undelivered_total": self.undelivered_expected_check_ins,
            "worker_dead_jobs_total": dict(self.dead_jobs_by_urgency),
            "worker_emergency_first_contacts_overdue_total": self.overdue_emergency_first_contacts,
            "check_in_prompt_latency_seconds": tuple(self.prompt_latencies[-1000:]),
            "ring_webhook_age_seconds": tuple(self.ring_webhook_ages[-1000:]),
            "ring_token_refresh_failures_total": self.ring_token_refresh_failures,
            "ring_unknown_subtypes_total": self.unknown_ring_subtypes,
            **self.delivery.snapshot(),
        }
