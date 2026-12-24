"""Load and validate durable Ring webhook inbox records."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from psycopg import Connection
from pydantic import BaseModel, ConfigDict


class RingWebhookEvent(BaseModel):
    """Minimal durable event fields needed for worker dispatch."""

    model_config = ConfigDict(strict=True, extra="ignore")

    event_type: str
    ring_account_id: str | None
    payload: dict[str, object]
    received_at: datetime


def ring_webhook_event_source_time(event: RingWebhookEvent) -> datetime:
    """Return Ring's verified provider timestamp, or intake time when absent."""
    data = event.payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("Ring event data must be an object")
    attributes = cast(Mapping[str, object], data).get("attributes")
    if attributes is None:
        return event.received_at
    if not isinstance(attributes, Mapping):
        raise ValueError("Ring event attributes must be an object")
    raw_timestamp = cast(Mapping[str, object], attributes).get("timestamp")
    if raw_timestamp is None:
        return event.received_at
    return parse_ring_provider_timestamp(raw_timestamp)


def parse_ring_provider_timestamp(raw_timestamp: object) -> datetime:
    """Parse Ring epoch milliseconds or a timezone-aware ISO timestamp to UTC."""
    if isinstance(raw_timestamp, int) and not isinstance(raw_timestamp, bool):
        if raw_timestamp < 0:
            raise ValueError("Ring provider timestamp is invalid when present")
        try:
            return datetime.fromtimestamp(raw_timestamp / 1000, UTC)
        except (OverflowError, OSError, ValueError) as error:
            raise ValueError("Ring provider timestamp is invalid when present") from error
    if not isinstance(raw_timestamp, str):
        raise ValueError("Ring provider timestamp is invalid when present")
    if raw_timestamp.isascii() and raw_timestamp.isdigit():
        try:
            return datetime.fromtimestamp(int(raw_timestamp) / 1000, UTC)
        except (OverflowError, OSError, ValueError) as error:
            raise ValueError("Ring provider timestamp is invalid when present") from error
    try:
        parsed = datetime.fromisoformat(raw_timestamp.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("Ring provider timestamp is invalid when present") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("Ring provider timestamp is invalid when present")
    return parsed.astimezone(UTC)


def ring_provider_timestamp_text(raw_timestamp: object) -> str:
    """Preserve supported timestamp values as text for durable event records."""
    if isinstance(raw_timestamp, int) and not isinstance(raw_timestamp, bool):
        parse_ring_provider_timestamp(raw_timestamp)
        return str(raw_timestamp)
    if isinstance(raw_timestamp, str):
        parse_ring_provider_timestamp(raw_timestamp)
        return raw_timestamp
    raise ValueError("Ring provider timestamp is invalid when present")


def load_ring_webhook_event(
    connection: Connection[tuple[object, ...]], event_id: UUID
) -> RingWebhookEvent:
    """Load a webhook inbox row by its validated identifier."""
    row = connection.execute(
        """
        SELECT event_type, ring_account_id, payload, received_at
        FROM app.ring_webhook_events WHERE id = %s
        """,
        (event_id,),
    ).fetchone()
    if row is None:
        raise ValueError("Ring webhook event referenced by the job is missing")
    return RingWebhookEvent.model_validate(
        {
            "event_type": row[0],
            "ring_account_id": row[1],
            "payload": row[2],
            "received_at": row[3],
        }
    )


def ring_webhook_event_id(value: object) -> UUID:
    """Parse the inbox event ID from a leased job payload."""
    if not isinstance(value, Mapping):
        raise ValueError("Ring webhook job payload must be an object")
    raw_id = cast(Mapping[str, object], value).get("event_id")
    if not isinstance(raw_id, str):
        raise ValueError("Ring webhook job is missing its event ID")
    try:
        return UUID(raw_id)
    except ValueError as error:
        raise ValueError("Ring webhook job has an invalid event ID") from error


def ring_webhook_event_source(payload: Mapping[str, object]) -> str:
    """Extract a Ring device ID from the verified webhook resource."""
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValueError("Ring device event is missing data")
    attributes = cast(Mapping[str, object], data).get("attributes")
    if not isinstance(attributes, Mapping):
        raise ValueError("Ring device event is missing attributes")
    source = cast(Mapping[str, object], attributes).get("source")
    if not isinstance(source, str) or not source:
        raise ValueError("Ring device event is missing its source device ID")
    return source


def mark_ring_webhook_event_processed(
    connection: Connection[tuple[object, ...]], event_id: UUID, now: datetime
) -> None:
    """Mark an event complete in the transaction that completes its job."""
    updated = connection.execute(
        "UPDATE app.ring_webhook_events SET processed_at = %s WHERE id = %s",
        (now, event_id),
    )
    if updated.rowcount != 1:
        raise RuntimeError("Ring webhook event disappeared before completion")
