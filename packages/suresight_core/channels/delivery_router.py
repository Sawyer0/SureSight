"""Persist and route notifications across configured member channels."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from time import monotonic
from uuid import UUID

from psycopg import Connection

from suresight_core.billing.subscriptions import entitlement_allows_paid_features
from suresight_core.channels.delivery_preferences import quiet_end, recipient_preferences
from suresight_core.channels.delivery_records import (
    delivery_row,
    finish_delivery,
    require_utc,
    start_delivery,
)
from suresight_core.channels.delivery_types import (
    CHANNEL_ORDER,
    Channel,
    DeliveryKind,
    DeliveryMetricSink,
    DeliveryResult,
    DeliveryState,
    Notification,
    NotificationProvider,
    ProviderReceipt,
)
from suresight_core.jobs.ids import require_ulid
from suresight_core.telemetry import client_span

logger = logging.getLogger(__name__)


def build_dedupe_key(
    request_id: str,
    member_id: UUID,
    kind: DeliveryKind,
    channel: Channel,
    emergency_id: UUID | None,
) -> str:
    """Build the sole idempotency key for one recipient and channel."""
    require_ulid(request_id)
    if (kind == "emergency") != (emergency_id is not None):
        raise ValueError("Emergency notifications require an emergency id; other kinds forbid it")
    reference = str(emergency_id) if emergency_id is not None else "none"
    return f"{request_id}:{member_id}:{kind}:{channel}:{reference}"


def order_channels(preferences: list[Channel]) -> list[Channel]:
    """Filter member preferences through the product's fixed fallback order."""
    preferred = set(preferences)
    return [channel for channel in CHANNEL_ORDER if channel in preferred]


def deliver_notification(
    connection: Connection[tuple[object, ...]],
    notification: Notification,
    providers: Mapping[Channel, NotificationProvider],
    metrics: DeliveryMetricSink,
    now: datetime,
    *,
    text_enabled: bool,
    app_env: str = "production",
    staging_override: bool = False,
) -> DeliveryResult:
    """Send across configured channels, auditing each attempt before provider I/O.

    Each new sending record is committed before provider I/O. The caller should
    pass a PgBouncer-safe autocommit connection so this function's transactions
    have the required durability boundary.
    """
    require_utc(now)
    if not connection.autocommit:
        raise ValueError("Delivery routing requires an autocommit PostgreSQL connection")
    require_ulid(notification.request_id)
    preferences, timezone, quiet_hours = recipient_preferences(connection, notification)
    channels = order_channels(preferences)
    text_allowed_by_subscription = _text_subscription_allowed(
        connection,
        notification,
        channels,
        providers,
        app_env=app_env,
        staging_override=staging_override,
    )
    retry_at = quiet_end(now, timezone, quiet_hours)
    if notification.kind != "emergency" and retry_at is not None:
        return DeliveryResult("deferred", None, retry_at=retry_at)

    for channel in channels:
        if channel == "text" and (not text_enabled or not text_allowed_by_subscription):
            logger.info(
                "delivery_channel_skipped",
                extra={
                    "event": "delivery_channel_skipped",
                    "channel": channel,
                    "reason": (
                        "subscription_inactive"
                        if text_allowed_by_subscription is False
                        else "feature_disabled"
                    ),
                },
            )
            continue
        provider = providers.get(channel)
        if provider is None:
            logger.info(
                "delivery_channel_skipped",
                extra={
                    "event": "delivery_channel_skipped",
                    "channel": channel,
                    "reason": "provider_unconfigured",
                },
            )
            continue
        dedupe_key = build_dedupe_key(
            notification.request_id,
            notification.member_id,
            notification.kind,
            channel,
            notification.emergency_id,
        )
        existing = delivery_row(connection, dedupe_key)
        if existing is not None:
            result = _reconcile_existing(
                connection, channel, dedupe_key, existing, provider, metrics, now
            )
            if result is not None:
                return result
            continue
        result = _send_channel(
            connection, notification, channel, dedupe_key, provider, metrics, now
        )
        if result.status != "failed":
            return result
    return DeliveryResult("failed", channels[-1])


def _text_subscription_allowed(
    connection: Connection[tuple[object, ...]],
    notification: Notification,
    channels: list[Channel],
    providers: Mapping[Channel, NotificationProvider],
    *,
    app_env: str,
    staging_override: bool,
) -> bool:
    """Apply subscription gating only to configured non-emergency text delivery."""
    if notification.kind == "emergency" or "text" not in channels or "text" not in providers:
        return True
    subscription = connection.execute(
        "SELECT subscription_status FROM app.homes WHERE id = %s",
        (notification.home_id,),
    ).fetchone()
    if subscription is None or not isinstance(subscription[0], str):
        raise RuntimeError("Postgres returned an invalid home subscription status")
    return entitlement_allows_paid_features(
        subscription[0], app_env=app_env, staging_override=staging_override
    )


def _reconcile_existing(
    connection: Connection[tuple[object, ...]],
    channel: Channel,
    dedupe_key: str,
    existing: tuple[str, str | None],
    provider: NotificationProvider,
    metrics: DeliveryMetricSink,
    now: datetime,
) -> DeliveryResult | None:
    """Return prior result; a confirmed failed attempt permits fallback."""
    status, message_id = existing
    if status == "sent":
        return DeliveryResult("sent", channel, provider_message_id=message_id)
    if status != "sending":
        return None
    if channel != "text" or message_id is None:
        metrics.observe(channel, "sending", 0.0)
        return DeliveryResult("sending", channel, message_id)
    receipt = provider.status(message_id)
    if receipt.state == "pending":
        metrics.observe(channel, "sending", 0.0)
        return DeliveryResult("sending", channel, message_id)
    finish_delivery(connection, dedupe_key, receipt, now)
    state: DeliveryState = "sent" if receipt.state == "sent" else "failed"
    metrics.observe(channel, state, 0.0)
    if receipt.state == "sent":
        return DeliveryResult("sent", channel, receipt.provider_message_id)
    return None


def _send_channel(
    connection: Connection[tuple[object, ...]],
    notification: Notification,
    channel: Channel,
    dedupe_key: str,
    provider: NotificationProvider,
    metrics: DeliveryMetricSink,
    now: datetime,
) -> DeliveryResult:
    """Persist, submit, and record one channel attempt."""
    start_delivery(connection, notification, channel, dedupe_key, now)
    started = monotonic()
    try:
        with client_span(f"delivery.{channel}.send"):
            receipt = provider.send(notification, connection)
    except Exception as error:
        receipt = ProviderReceipt("failed", error_code=type(error).__name__)
    elapsed = monotonic() - started
    finish_delivery(connection, dedupe_key, receipt, now)
    state: DeliveryState = (
        "sent" if receipt.state == "sent" else "sending" if receipt.state == "pending" else "failed"
    )
    metrics.observe(channel, state, elapsed)
    if receipt.state == "sent":
        return DeliveryResult("sent", channel, receipt.provider_message_id)
    if receipt.state == "pending":
        return DeliveryResult("sending", channel, receipt.provider_message_id)
    return DeliveryResult("failed", channel, error_code=receipt.error_code)
