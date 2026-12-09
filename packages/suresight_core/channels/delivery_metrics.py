"""Bounded-cardinality delivery counters and latency histogram buckets."""

from __future__ import annotations

from dataclasses import dataclass, field

from suresight_core.channels.delivery_types import Channel, DeliveryState

_LATENCY_BUCKETS_SECONDS: tuple[float, ...] = (0.1, 0.5, 1.0, 2.5, 5.0, 10.0, float("inf"))
_STATUSES: tuple[DeliveryState, ...] = ("sent", "failed", "sending", "deferred")
_CHANNELS: tuple[Channel, ...] = ("text", "push", "email", "alexa")


@dataclass
class DeliveryMetrics:
    """Accumulate bounded delivery totals and histogram observations per process."""

    _totals: dict[tuple[Channel, DeliveryState], int] = field(default_factory=lambda: {})
    _latencies: dict[Channel, list[int]] = field(default_factory=lambda: {})

    def observe(self, channel: Channel, status: DeliveryState, elapsed_seconds: float) -> None:
        """Increment one delivery_total series and one latency histogram."""
        if channel not in _CHANNELS or status not in _STATUSES:
            raise ValueError("Delivery metric labels must use the bounded channel and status enums")
        if elapsed_seconds < 0:
            raise ValueError("Delivery latency cannot be negative")
        key = (channel, status)
        self._totals[key] = self._totals.get(key, 0) + 1
        buckets = self._latencies.setdefault(channel, [0] * len(_LATENCY_BUCKETS_SECONDS))
        for index, boundary in enumerate(_LATENCY_BUCKETS_SECONDS):
            if elapsed_seconds <= boundary:
                buckets[index] += 1

    def snapshot(self) -> dict[str, object]:
        """Return metric series with channel/status labels only."""
        return {
            "delivery_total": {
                f"{channel},{status}": self._totals.get((channel, status), 0)
                for channel in _CHANNELS
                for status in _STATUSES
            },
            "delivery_latency_seconds": {
                channel: tuple(self._latencies.get(channel, [0] * len(_LATENCY_BUCKETS_SECONDS)))
                for channel in _CHANNELS
            },
            "delivery_latency_buckets_seconds": _LATENCY_BUCKETS_SECONDS,
        }
