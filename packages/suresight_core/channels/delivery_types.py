"""Typed channel contracts shared by providers and the notification router."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from psycopg import Connection

Channel = Literal["text", "push", "email", "alexa"]
CHANNEL_ORDER: tuple[Channel, ...] = ("text", "push", "email", "alexa")
DeliveryKind = Literal[
    "check_in",
    "emergency",
    "watch",
    "camera_check",
    "nightly_sweep",
    "storm_check",
    "message",
    "confirmation",
    "ring_link_lapsed",
    "condition_alert",
]
ProviderState = Literal["sent", "failed", "pending"]
DeliveryState = Literal["sent", "failed", "sending", "deferred"]


@dataclass(frozen=True)
class Notification:
    """One durable notification request, without provider credentials."""

    home_id: UUID
    member_id: UUID
    kind: DeliveryKind
    request_id: str
    body: str
    emergency_id: UUID | None = None


@dataclass(frozen=True)
class ProviderReceipt:
    """Provider outcome and opaque message identifier, if created."""

    state: ProviderState
    provider_message_id: str | None = None
    error_code: str | None = None


class NotificationProvider(Protocol):
    """Configured provider adapter for one delivery channel."""

    def send(
        self, notification: Notification, connection: Connection[tuple[object, ...]]
    ) -> ProviderReceipt:
        """Submit a notification and return its provider receipt."""
        ...

    def status(self, provider_message_id: str) -> ProviderReceipt:
        """Read provider status without submitting a second notification."""
        ...


class DeliveryMetricSink(Protocol):
    """Bounded-cardinality metrics interface."""

    def observe(self, channel: Channel, status: DeliveryState, elapsed_seconds: float) -> None:
        """Record channel, status, and latency without recipient identifiers."""
        ...


@dataclass(frozen=True)
class DeliveryResult:
    """Result of one routed notification."""

    status: DeliveryState
    channel: Channel | None
    provider_message_id: str | None = None
    error_code: str | None = None
    retry_at: datetime | None = None
