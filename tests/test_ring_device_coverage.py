"""OpenSpec coverage: Ring device coverage is reconciled and fails closed when stale."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from psycopg import Connection

from suresight_core.billing.coverage import load_device_coverage
from suresight_core.billing.subscriptions import RingSubscriptionsResponse


def _subscription(
    *,
    subscription_id: str,
    status: str,
    sub_type: str,
    device_id: str | None = None,
    location_id: str | None = None,
) -> dict[str, Any]:
    devices = [] if device_id is None else [{"type": "devices", "id": device_id}]
    locations = [] if location_id is None else [{"type": "location", "id": location_id}]
    return {
        "type": "subscriptions",
        "id": subscription_id,
        "attributes": {
            "sub_type": sub_type,
            "status": status,
            "plan_id": "plan" if sub_type == "paid" else None,
        },
        "relationships": {"devices": {"data": devices}, "locations": {"data": locations}},
    }


def test_openspec_ring_coverage_merges_device_and_location_and_inactive_wins_a_tie() -> None:
    """Camera actions require current Ring coverage; equal-time inactive state wins."""
    source_time = datetime(2026, 12, 1, tzinfo=UTC)
    snapshot = RingSubscriptionsResponse.model_validate(
        {
            "data": [
                _subscription(
                    subscription_id="location-plan",
                    status="active",
                    sub_type="paid",
                    location_id="location-a",
                ),
                _subscription(
                    subscription_id="device-ended",
                    status="inactive",
                    sub_type="paid",
                    device_id="camera-a",
                ),
            ]
        }
    )

    assert snapshot.status_for_device("camera-a", "location-a", source_time) == (
        "lapsed",
        source_time,
    )
    assert snapshot.status_for_device("camera-b", "location-a", source_time) == (
        "active",
        source_time,
    )


def test_openspec_ring_coverage_prefers_paid_active_over_trial_at_same_source_time() -> None:
    """Camera actions use one merged status across device and location relationships."""
    source_time = datetime(2026, 12, 1, tzinfo=UTC)
    snapshot = RingSubscriptionsResponse.model_validate(
        {
            "data": [
                _subscription(
                    subscription_id="location-paid",
                    status="active",
                    sub_type="paid",
                    location_id="location-a",
                ),
                _subscription(
                    subscription_id="device-trial",
                    status="active",
                    sub_type="trial",
                    device_id="camera-a",
                ),
            ]
        }
    )

    assert snapshot.status_for_device("camera-a", "location-a", source_time) == (
        "active",
        source_time,
    )


class _CoverageConnection:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row
        self.query: str | None = None
        self.parameters: tuple[object, ...] | None = None

    def execute(self, query: str, parameters: tuple[object, ...]) -> _CoverageConnection:
        self.query = query
        self.parameters = parameters
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


def test_openspec_ring_coverage_expires_after_24_hours_and_missing_is_denied() -> None:
    """Camera actions require current Ring coverage; stale or missing data denies."""
    refreshed = datetime(2026, 12, 1, tzinfo=UTC)
    device_id = uuid4()
    current_connection = cast(
        Connection[tuple[object, ...]],
        _CoverageConnection(("active", refreshed, refreshed)),
    )
    current = load_device_coverage(current_connection, device_id, refreshed + timedelta(hours=24))
    expired = load_device_coverage(
        current_connection, device_id, refreshed + timedelta(hours=24, seconds=1)
    )
    missing_connection = cast(Connection[tuple[object, ...]], _CoverageConnection(None))
    missing = load_device_coverage(missing_connection, device_id, refreshed)

    assert current.covered and current.current
    assert not expired.covered and not expired.current
    assert not missing.covered and not missing.current
