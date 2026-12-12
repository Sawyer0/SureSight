"""OpenSpec task 3.2: exact human and vehicle subtypes route only opt-in checks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.webhook_events import RingWebhookEvent
from suresight_core.ring.webhook_followups import (
    _enqueue_event_visual_checks,  # pyright: ignore[reportPrivateUsage]
)


class _Cursor:
    def __init__(self, rows: list[tuple[object, ...]] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Connection:
    def __init__(self, device_id: UUID) -> None:
        self.device_id = device_id
        self.queries: list[str] = []
        self.inserts: list[tuple[object, ...]] = []

    def execute(self, query: object, params: object) -> _Cursor:
        query_text = str(query)
        self.queries.append(query_text)
        if "SELECT device.id" in query_text:
            return _Cursor([(self.device_id,)])
        if "INSERT INTO app.worker_jobs" in query_text:
            self.inserts.append(cast(tuple[object, ...], params))
            return _Cursor(rowcount=1)
        raise AssertionError(f"Unexpected query: {query_text}")


def _event(subtype: str | None, timestamp: str | None = "2026-12-12T10:30:00Z") -> RingWebhookEvent:
    attributes: dict[str, object] = {"source": "provider-camera-id"}
    if timestamp is not None:
        attributes["timestamp"] = timestamp
    if subtype is not None:
        attributes["sub_type"] = subtype
    return RingWebhookEvent(
        event_type="motion_detected",
        ring_account_id="account-id",
        payload={"data": {"attributes": attributes}},
        received_at=datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
    )


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_supported_event_subtypes_enqueue_camera_scoped_checks() -> None:
    """OpenSpec task 3.2: subtype routes a fixed visual feature without claiming proof."""
    for subtype in ("human", "vehicle"):
        device_id, event_id = uuid4(), uuid4()
        connection = _Connection(device_id)
        event = _event(subtype)

        inserted = _enqueue_event_visual_checks(
            cast(Connection[tuple[object, ...]], connection),
            uuid4(),
            "provider-camera-id",
            event,
            event_id,
            datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
            "01JGPQX0Y1Z9M5W3STAKF0V6RM",
        )

        assert inserted == 1
        assert f"{subtype}_event_check_enabled" in connection.queries[0]
        assert len(connection.inserts) == 1
        payload = cast(Jsonb, connection.inserts[0][1]).obj
        assert payload["event_feature"] == subtype
        assert payload["event_type"] == "motion_detected"
        assert payload["event_subtype"] == subtype
        assert payload["event_id"] == str(event_id)
        assert payload["provider_timestamp"] == "2026-12-12T10:30:00Z"


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_unknown_or_missing_subtype_does_not_enqueue_visual_check() -> None:
    """OpenSpec task 3.2: unknown subtype never starts general-purpose vision."""
    connection = _Connection(uuid4())
    event_id = uuid4()

    for subtype in (None, "other_motion", "human_like"):
        inserted = _enqueue_event_visual_checks(
            cast(Connection[tuple[object, ...]], connection),
            uuid4(),
            "provider-camera-id",
            _event(subtype),
            event_id,
            datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
            "01JGPQX0Y1Z9M5W3STAKF0V6RM",
        )
        assert inserted == 0

    assert connection.queries == []
    assert connection.inserts == []


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_missing_provider_timestamp_skips_event_visual_check() -> None:
    """OpenSpec task 3.2: skip the check when an event-associated frame cannot be selected."""
    connection = _Connection(uuid4())

    inserted = _enqueue_event_visual_checks(
        cast(Connection[tuple[object, ...]], connection),
        uuid4(),
        "provider-camera-id",
        _event("human", timestamp=None),
        uuid4(),
        datetime(2026, 12, 12, 10, 30, tzinfo=UTC),
        "01JGPQX0Y1Z9M5W3STAKF0V6RM",
    )

    assert inserted == 0
    assert connection.queries == []
    assert connection.inserts == []
