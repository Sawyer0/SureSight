"""Fresh, per-camera Ring coverage cache operations."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection

from suresight_core.billing.subscriptions import RingSubscriptionsResponse

_COVERAGE_MAX_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class DeviceCoverage:
    """Coverage state and freshness for one selected Ring camera."""

    covered: bool
    status: str
    source_updated_at: datetime | None
    refreshed_at: datetime | None
    current: bool


def cache_subscription_coverage(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    ring_location_id: str,
    devices: tuple[tuple[UUID, str], ...],
    snapshot: RingSubscriptionsResponse,
    source_updated_at: datetime,
    now: datetime,
) -> int:
    """Serialize and persist one merged coverage record per selected camera."""
    saved = 0
    for device_id, ring_device_id in devices:
        status, source_updated_at = snapshot.status_for_device(
            ring_device_id, ring_location_id, source_updated_at
        )
        connection.execute(
            """INSERT INTO app.ring_device_coverage (
                   device_id, home_id, ring_device_id, ring_location_id,
                   coverage_status, source_updated_at, refreshed_at
               ) VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (device_id) DO UPDATE SET
                   home_id = EXCLUDED.home_id,
                   ring_device_id = EXCLUDED.ring_device_id,
                   ring_location_id = EXCLUDED.ring_location_id,
                   coverage_status = CASE
                       WHEN EXCLUDED.source_updated_at > app.ring_device_coverage.source_updated_at
                         OR (EXCLUDED.source_updated_at = app.ring_device_coverage.source_updated_at
                             AND EXCLUDED.coverage_status = 'lapsed'
                             AND app.ring_device_coverage.coverage_status <> 'lapsed')
                         OR (EXCLUDED.source_updated_at = app.ring_device_coverage.source_updated_at
                             AND EXCLUDED.coverage_status = 'active'
                             AND app.ring_device_coverage.coverage_status = 'trialing')
                       THEN EXCLUDED.coverage_status
                       ELSE app.ring_device_coverage.coverage_status
                   END,
                   source_updated_at = GREATEST(
                       app.ring_device_coverage.source_updated_at,
                       EXCLUDED.source_updated_at
                   ),
                   refreshed_at = EXCLUDED.refreshed_at""",
            (device_id, home_id, ring_device_id, ring_location_id, status, source_updated_at, now),
        )
        saved += 1
    return saved


def load_device_coverage(
    connection: Connection[tuple[object, ...]], device_id: UUID, now: datetime
) -> DeviceCoverage:
    """Load coverage while treating missing or older-than-24-hour data as uncovered."""
    row = connection.execute(
        """SELECT coverage_status, source_updated_at, refreshed_at
           FROM app.ring_device_coverage WHERE device_id = %s""",
        (device_id,),
    ).fetchone()
    if row is None:
        return DeviceCoverage(False, "lapsed", None, None, False)
    status, source_updated_at, refreshed_at = row
    if (
        not isinstance(status, str)
        or not isinstance(source_updated_at, datetime)
        or not isinstance(refreshed_at, datetime)
    ):
        raise RuntimeError("Postgres returned an invalid Ring device coverage record")
    if now < refreshed_at:
        raise ValueError("Coverage check time cannot precede the latest refresh")
    current = now - refreshed_at <= _COVERAGE_MAX_AGE
    return DeviceCoverage(
        current and status in {"active", "trialing"},
        status,
        source_updated_at,
        refreshed_at,
        current,
    )
