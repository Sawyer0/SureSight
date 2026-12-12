"""Persist bounded timeline metadata for Ring provider events."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.ring.webhook_events import RingWebhookEvent


def project_ring_home_activity_event(
    connection: Connection[tuple[object, ...]],
    ring_webhook_event_id: UUID,
    event: RingWebhookEvent,
) -> bool:
    """Insert a Ring event's metadata once, scoped to its linked home/device."""
    payload = event.payload
    data = _mapping(payload.get("data"), "Ring event data")
    attributes = _optional_mapping(data.get("attributes"), "Ring event attributes")
    metadata = _optional_mapping(payload.get("meta"), "Ring event metadata")
    event_type = _required_text(data.get("type"), "Ring event type")
    event_subtype = _optional_exact_text(
        None if attributes is None else attributes.get("sub_type"),
        "Ring event subtype",
    )
    provider_event_id = _optional_exact_text(data.get("id"), "Ring provider event ID")
    provider_request_id = _optional_exact_text(
        None if metadata is None else metadata.get("request_id"),
        "Ring provider request ID",
    )
    provider_device_id = _optional_exact_text(
        None if attributes is None else attributes.get("source"),
        "Ring provider device ID",
    )
    provider_timestamp = _provider_timestamp(attributes)
    occurred_at = _parse_provider_timestamp(provider_timestamp) or event.received_at

    home_id: UUID | None = None
    device_id: UUID | None = None
    if event.ring_account_id is not None:
        link = connection.execute(
            """SELECT home_id FROM app.ring_links
               WHERE ring_account_id = %s AND status = 'active'
               ORDER BY id LIMIT 1""",
            (event.ring_account_id,),
        ).fetchone()
        if link is not None:
            if not isinstance(link[0], UUID):
                raise RuntimeError("Postgres returned an invalid Ring event home ID")
            home_id = link[0]
            if provider_device_id is not None:
                device = connection.execute(
                    """SELECT id FROM app.devices
                       WHERE home_id = %s AND ring_device_id = %s
                       ORDER BY id LIMIT 1""",
                    (home_id, provider_device_id),
                ).fetchone()
                if device is not None:
                    if not isinstance(device[0], UUID):
                        raise RuntimeError("Postgres returned an invalid Ring event device ID")
                    device_id = device[0]

    inserted = connection.execute(
        """INSERT INTO app.home_activity_events (
               id, home_id, device_id, ring_webhook_event_id, source_type,
               event_type, event_subtype, provider_event_id, provider_request_id,
               provider_device_id, provider_timestamp, occurred_at, received_at
           ) VALUES (%s, %s, %s, %s, 'ring_event', %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (ring_webhook_event_id) DO NOTHING
           RETURNING id""",
        (
            uuid4(),
            home_id,
            device_id,
            ring_webhook_event_id,
            event_type,
            event_subtype,
            provider_event_id,
            provider_request_id,
            provider_device_id,
            provider_timestamp,
            occurred_at,
            event.received_at,
        ),
    ).fetchone()
    return inserted is not None


def _mapping(value: object, name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    return cast(Mapping[str, object], value)


def _optional_mapping(value: object, name: str) -> Mapping[str, object] | None:
    if value is None:
        return None
    return _mapping(value, name)


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _optional_exact_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string when present")
    return value


def _provider_timestamp(attributes: Mapping[str, object] | None) -> str | None:
    if attributes is None:
        return None
    value = attributes.get("timestamp")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Ring provider timestamp must be a string when present")
    return value


def _parse_provider_timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        return None
    return parsed
