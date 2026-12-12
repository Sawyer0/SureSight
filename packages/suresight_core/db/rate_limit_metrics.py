"""Bounded decision metrics for deterministic Postgres rate limits."""

from __future__ import annotations

from typing import Literal

from opentelemetry import metrics

RateLimitOperation = Literal["extra_check_in", "invite_link", "camera_check", "battery_watch"]
RateLimitDecision = Literal["allowed", "rejected"]

_OPERATIONS = frozenset({"extra_check_in", "invite_link", "camera_check", "battery_watch"})
_DECISIONS = frozenset({"allowed", "rejected"})
_COUNTER = metrics.get_meter("suresight").create_counter(
    "suresight_postgres_rate_limit_decisions_total"
)


def record_postgres_rate_limit_decision(
    operation: RateLimitOperation, decision: RateLimitDecision
) -> None:
    """Record a database cap decision with fixed low-cardinality labels."""
    if operation not in _OPERATIONS or decision not in _DECISIONS:
        raise ValueError("Rate limit metric labels must use registered values")
    _COUNTER.add(1, {"operation": operation, "decision": decision})


