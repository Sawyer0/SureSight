"""Bounded worker metrics for Ring webhook and token-refresh paths."""

from __future__ import annotations

import pytest
from services.worker.worker_metrics import WorkerMetrics


def test_ring_metrics_record_webhook_age_and_refresh_failures() -> None:
    metrics = WorkerMetrics()

    metrics.observe_ring_webhook_age(2.5)
    metrics.observe_ring_token_refresh_failure()
    metrics.observe_unknown_ring_subtype()

    assert metrics.snapshot()["ring_webhook_age_seconds"] == (2.5,)
    assert metrics.snapshot()["ring_token_refresh_failures_total"] == 1
    assert metrics.snapshot()["ring_unknown_subtypes_total"] == 1


def test_ring_webhook_age_rejects_negative_values() -> None:
    with pytest.raises(ValueError, match="cannot be negative"):
        WorkerMetrics().observe_ring_webhook_age(-0.1)
