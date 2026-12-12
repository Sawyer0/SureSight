"""Bounded labels for deterministic Postgres rate-limit decision metrics."""

from __future__ import annotations

from typing import cast

import pytest
from opentelemetry.metrics import Counter

from suresight_core.db import rate_limit_metrics


class RecordingCounter:
    def __init__(self) -> None:
        self.records: list[tuple[int, dict[str, str]]] = []

    def add(self, amount: int, attributes: dict[str, str]) -> None:
        self.records.append((amount, attributes))


def test_postgres_rate_limit_metric_has_only_fixed_decision_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counter = RecordingCounter()
    monkeypatch.setattr(rate_limit_metrics, "_COUNTER", cast(Counter, counter))

    rate_limit_metrics.record_postgres_rate_limit_decision("camera_check", "allowed")
    rate_limit_metrics.record_postgres_rate_limit_decision("camera_check", "rejected")

    assert counter.records == [
        (1, {"operation": "camera_check", "decision": "allowed"}),
        (1, {"operation": "camera_check", "decision": "rejected"}),
    ]


def test_postgres_rate_limit_metric_rejects_unbounded_labels() -> None:
    try:
        operation = cast(rate_limit_metrics.RateLimitOperation, "account-123")
        rate_limit_metrics.record_postgres_rate_limit_decision(operation, "allowed")
    except ValueError as error:
        assert str(error) == "Rate limit metric labels must use registered values"
    else:
        raise AssertionError("Unregistered metric labels must fail loudly")
