"""Durable delivery audit rows and recipient delivery preferences."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.channels.delivery_preferences import delivery_channel
from suresight_core.channels.delivery_types import (
    CHANNEL_ORDER,
    Channel,
    DeliveryState,
    Notification,
    NotificationProvider,
    ProviderReceipt,
    ProviderState,
)


def mark_circle_unreached(
    connection: Connection[tuple[object, ...]], emergency_id: UUID, now: datetime
) -> str:
    """Close exhausted waves and distinguish no successful send from no claim."""
    require_utc(now)
    with connection.transaction():
        emergency = connection.execute(
            """SELECT home_id, status, claimed_by_member_id FROM app.emergencies
               WHERE id = %s FOR UPDATE""",
            (emergency_id,),
        ).fetchone()
        if emergency is None:
            raise LookupError("Emergency does not exist")
        home_id, status, claimed_by = emergency
        if status in {"claimed", "resolved"} or claimed_by is not None:
            return "claimed"
        counts = connection.execute(
            """SELECT count(*) FILTER (WHERE status = 'sent'),
                      count(*) FILTER (WHERE status = 'sending')
               FROM app.deliveries WHERE kind = 'emergency' AND ref_id = %s""",
            (emergency_id,),
        ).fetchone()
        if counts is None or not all(isinstance(value, int) for value in counts):
            raise RuntimeError("Postgres returned invalid emergency delivery counts")
        sent_count, pending_count = counts
        if pending_count:
            return "pending"
        outcome = "reached_no_claim" if sent_count else "nobody_reachable"
        cursor = connection.execute(
            """UPDATE app.emergencies SET status = 'circle_unreached', updated_at = %s
               WHERE id = %s AND home_id = %s AND status IN ('open', 'circle_unreached')""",
            (now, emergency_id, home_id),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Emergency status changed while marking circle unreached")
        return outcome


def recover_stuck_deliveries(
    connection: Connection[tuple[object, ...]],
    now: datetime,
    status_providers: Mapping[Channel, NotificationProvider],
    *,
    limit: int = 100,
) -> int:
    """Reconcile sends older than five minutes; unknown outcomes fail closed."""
    require_utc(now)
    if limit < 1:
        raise ValueError("limit must be positive")
    with connection.transaction():
        rows = connection.execute(
            """SELECT id, channel, provider_message_id FROM app.deliveries
               WHERE status = 'sending' AND created_at <= %s
               ORDER BY created_at, id FOR UPDATE SKIP LOCKED LIMIT %s""",
            (now - timedelta(minutes=5), limit),
        ).fetchall()
        recovered = 0
        for delivery_id, raw_channel, message_id in rows:
            channel = delivery_channel(raw_channel)
            provider = status_providers.get(channel)
            if provider is not None and isinstance(message_id, str):
                receipt = provider.status(message_id)
                state, error_code = receipt.state, receipt.error_code
            else:
                state, error_code = "failed", "unknown_outcome"
            if state == "pending":
                continue
            status = "sent" if state == "sent" else "failed"
            connection.execute(
                """UPDATE app.deliveries SET status = %s, last_error = %s,
                          sent_at = CASE WHEN %s = 'sent' THEN %s ELSE sent_at END,
                          updated_at = %s WHERE id = %s AND status = 'sending'""",
                (status, error_code, status, now, now, delivery_id),
            )
            recovered += 1
    return recovered


def delivery_row(
    connection: Connection[tuple[object, ...]], dedupe_key: str
) -> tuple[str, str | None] | None:
    row = connection.execute(
        "SELECT status, provider_message_id FROM app.deliveries WHERE dedupe_key = %s",
        (dedupe_key,),
    ).fetchone()
    if row is None:
        return None
    status, message_id = row
    if not isinstance(status, str) or (message_id is not None and not isinstance(message_id, str)):
        raise RuntimeError("Postgres returned invalid delivery values")
    return status, message_id


def start_delivery(
    connection: Connection[tuple[object, ...]],
    notification: Notification,
    channel: Channel,
    dedupe_key: str,
    now: datetime,
) -> None:
    """Commit a sending audit row before provider I/O begins."""
    with connection.transaction():
        connection.execute(
            """INSERT INTO app.deliveries
               (id, home_id, member_id, kind, ref_id, request_id, dedupe_key, channel,
                status, created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'sending', %s, %s)""",
            (
                uuid4(),
                notification.home_id,
                notification.member_id,
                notification.kind,
                notification.emergency_id,
                notification.request_id,
                dedupe_key,
                channel,
                now,
                now,
            ),
        )


def finish_delivery(
    connection: Connection[tuple[object, ...]],
    dedupe_key: str,
    receipt: ProviderReceipt,
    now: datetime,
) -> None:
    """Persist the provider outcome while the durable row is sending."""
    status_by_provider_state: dict[ProviderState, DeliveryState] = {
        "sent": "sent",
        "failed": "failed",
        "pending": "sending",
    }
    status = status_by_provider_state[receipt.state]
    error_code = receipt.error_code
    with connection.transaction():
        row = connection.execute(
            """SELECT channel FROM app.deliveries
               WHERE dedupe_key = %s AND status = 'sending' FOR UPDATE""",
            (dedupe_key,),
        ).fetchone()
        if row is None or row[0] not in CHANNEL_ORDER:
            raise RuntimeError("Delivery row changed while provider outcome was being recorded")
        if row[0] == "email" and receipt.provider_message_id is not None:
            event = connection.execute(
                """SELECT normalized_status, event_type FROM app.email_webhook_events
                   WHERE provider_message_id = %s
                   ORDER BY received_at DESC, provider_event_id DESC LIMIT 1""",
                (receipt.provider_message_id,),
            ).fetchone()
            if event is not None:
                if event[0] not in {"sending", "sent", "failed"} or not isinstance(event[1], str):
                    raise RuntimeError("Resend webhook state is invalid")
                status = cast(DeliveryState, event[0])
                error_code = event[1] if status == "failed" else None
        cursor = connection.execute(
            """UPDATE app.deliveries SET status = %s, provider_message_id = %s,
                      last_error = %s,
                      sent_at = CASE WHEN %s = 'sent' THEN %s ELSE sent_at END,
                      updated_at = %s WHERE dedupe_key = %s AND status = 'sending'""",
            (status, receipt.provider_message_id, error_code, status, now, now, dedupe_key),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Delivery row changed while provider outcome was being recorded")


def require_utc(value: datetime) -> None:
    """Require UTC timestamps for persisted delivery decisions."""
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC timestamp")
