"""OpenSpec ring-event-ingestion coverage for provider timestamp preservation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.home_activity import project_ring_home_activity_event
from suresight_core.ring.webhook_events import (
    RingWebhookEvent,
    parse_ring_provider_timestamp,
    ring_provider_timestamp_text,
    ring_webhook_event_source_time,
)

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


class _Connection:
    def __init__(self) -> None:
        self.insert_values: tuple[object, ...] | None = None

    def execute(self, query: str, params: object) -> _Cursor:
        if "INSERT INTO app.home_activity_events" not in query:
            raise AssertionError(f"Unexpected query: {query}")
        self.insert_values = cast(tuple[object, ...], params)
        return _Cursor((uuid4(),))


def test_absent_provider_timestamp_uses_received_at() -> None:
    """OpenSpec ring-event-ingestion: distinguish absent timestamp from invalid value."""
    received_at = datetime(2026, 12, 12, tzinfo=UTC)
    event = RingWebhookEvent(
        event_type="motion_detected",
        ring_account_id=None,
        payload={"data": {"type": "motion_detected"}},
        received_at=received_at,
    )
    connection = _Connection()

    assert project_ring_home_activity_event(
        cast(Connection[tuple[object, ...]], connection), uuid4(), event
    )

    assert connection.insert_values is not None
    assert connection.insert_values[9] is None
    assert connection.insert_values[10] == received_at


def test_malformed_present_provider_timestamp_fails_loudly() -> None:
    """OpenSpec ring-event-ingestion: never replace a malformed provider timestamp."""
    event = RingWebhookEvent(
        event_type="motion_detected",
        ring_account_id=None,
        payload={
            "data": {
                "type": "motion_detected",
                "attributes": {"timestamp": "not-a-provider-timestamp"},
            }
        },
        received_at=datetime(2026, 12, 12, tzinfo=UTC),
    )

    with pytest.raises(ValueError, match="Ring provider timestamp is invalid when present"):
        project_ring_home_activity_event(
            cast(Connection[tuple[object, ...]], _Connection()), uuid4(), event
        )


def test_epoch_millisecond_provider_timestamp_is_preserved_and_parsed() -> None:
    """OpenSpec ring-event-ingestion: accept Ring's documented epoch milliseconds."""
    timestamp_ms = 1_699_457_230_000
    received_at = datetime(2026, 12, 12, tzinfo=UTC)
    event = RingWebhookEvent(
        event_type="contact_sensor_faulted",
        ring_account_id=None,
        payload={
            "data": {
                "type": "contact_sensor_faulted",
                "attributes": {"timestamp": timestamp_ms},
            }
        },
        received_at=received_at,
    )
    connection = _Connection()

    assert project_ring_home_activity_event(
        cast(Connection[tuple[object, ...]], connection), uuid4(), event
    )
    assert connection.insert_values is not None
    assert connection.insert_values[9] == str(timestamp_ms)
    assert ring_webhook_event_source_time(event) == datetime.fromtimestamp(timestamp_ms / 1000, UTC)
    stored_timestamp = ring_provider_timestamp_text(timestamp_ms)
    assert stored_timestamp == str(timestamp_ms)
    assert parse_ring_provider_timestamp(stored_timestamp) == datetime.fromtimestamp(
        timestamp_ms / 1000, UTC
    )


def test_negative_epoch_millisecond_timestamp_is_rejected() -> None:
    """OpenSpec ring-event-ingestion: provider timestamps before epoch are invalid."""
    with pytest.raises(ValueError, match="Ring provider timestamp is invalid"):
        parse_ring_provider_timestamp(-1)
