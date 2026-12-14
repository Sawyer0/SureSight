"""OpenSpec: proactive-condition-alerts, incident dedupe and recovery delivery."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from psycopg import Connection, connect
from services.worker.condition_alert_jobs import dispatch_condition_alert
from services.worker.settings import Settings as WorkerSettings
from services.worker.worker_metrics import WorkerMetrics

from database_settings import DatabaseSettings
from suresight_core.channels.condition_alerts import (
    enqueue_condition_reminder,
    open_condition_alert,
    resolve_condition_alert,
)
from suresight_core.channels.delivery_types import (
    Channel,
    Notification,
    NotificationProvider,
    ProviderReceipt,
)
from suresight_core.jobs.job_records import WorkerJob


@pytest.fixture
def condition_alert_camera() -> Iterator[tuple[UUID, UUID, UUID]]:
    user_id, home_id, member_id, device_id = (uuid4() for _ in range(4))
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id, email) VALUES (%s, %s)",
            (user_id, f"{user_id}@test.invalid"),
        )
        connection.execute(
            (
                "INSERT INTO app.homes (id, holder_user_id, name, timezone) "
                "VALUES (%s, %s, 'Alert test home', 'UTC')"
            ),
            (home_id, user_id),
        )
        connection.execute(
            """INSERT INTO app.members (id, home_id, user_id, short_ref, display_name,
                       role, invite_status, channels)
               VALUES (%s, %s, %s, 'alert-holder', 'Alert holder', 'holder', 'accepted',
                       ARRAY['push','email'])""",
            (member_id, home_id, user_id),
        )
        connection.execute(
            """INSERT INTO app.devices (id, home_id, ring_device_id, short_ref, name, is_camera)
               VALUES (%s, %s, %s, 'alert-camera', 'Door camera', TRUE)""",
            (device_id, home_id, f"ring-{device_id}"),
        )
        connection.execute(
            """INSERT INTO app.ring_device_coverage
                   (device_id, home_id, ring_device_id, ring_location_id, coverage_status,
                    source_updated_at, refreshed_at)
               VALUES (%s, %s, %s, %s, 'active', %s, %s)""",
            (
                device_id,
                home_id,
                f"ring-{device_id}",
                "ring-location",
                datetime.now(UTC),
                datetime.now(UTC),
            ),
        )
    try:
        yield home_id, device_id, member_id
    finally:
        with connect(DatabaseSettings.load().database_url) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def test_incident_dedupes_open_and_sends_one_recovery(
    condition_alert_camera: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec alerts: each active condition has one opening and one recovery event."""
    home_id, device_id, _member_id = condition_alert_camera
    now = datetime.now(UTC)
    due_at = now + timedelta(minutes=5)
    with connect(DatabaseSettings.load().database_url) as connection:
        incident_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is offline and needs attention.",
            due_at=due_at,
            now=now,
        )
        duplicate_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is offline and needs attention.",
            due_at=due_at,
            now=now,
        )
        assert duplicate_id == incident_id
        connection.execute(
            """UPDATE app.condition_alert_outbox SET status = 'sent'
               WHERE incident_id = %s AND transition = 'opened'""",
            (incident_id,),
        )
        recovered = resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is back online.",
            due_at=now,
            now=now,
        )
        duplicate_recovery = resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is back online.",
            due_at=now,
            now=now,
        )
        transitions = connection.execute(
            """SELECT transition FROM app.condition_alert_outbox
               WHERE incident_id = %s ORDER BY transition""",
            (incident_id,),
        ).fetchall()
        queued_jobs = connection.execute(
            """SELECT count(*) FROM app.worker_jobs
               WHERE kind = 'condition_alert_delivery' AND payload->>'outbox_id' IN (
                   SELECT id::text FROM app.condition_alert_outbox WHERE incident_id = %s
               )""",
            (incident_id,),
        ).fetchone()

    assert recovered == incident_id
    assert duplicate_recovery is None
    assert {row[0] for row in transitions} == {"opened", "recovered"}
    assert queued_jobs == (2,)


def test_resolution_before_open_alert_due_suppresses_both_notifications(
    condition_alert_camera: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec alerts: transient conditions recover before the wait without a notice."""
    home_id, device_id, _member_id = condition_alert_camera
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        incident_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_needs_light",
            body="Your camera needs more light.",
            due_at=now + timedelta(minutes=15),
            now=now,
        )
        resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_needs_light",
            body="Lighting has improved.",
            due_at=now,
            now=now,
        )
        rows = connection.execute(
            "SELECT transition, status FROM app.condition_alert_outbox WHERE incident_id = %s",
            (incident_id,),
        ).fetchall()

    assert rows == [("opened", "suppressed")]


class _Provider:
    def __init__(self, receipt: ProviderReceipt) -> None:
        self.receipt = receipt
        self.notifications: list[Notification] = []

    def send(
        self,
        notification: Notification,
        connection: Connection[tuple[object, ...]],
    ) -> ProviderReceipt:
        del connection
        self.notifications.append(notification)
        return self.receipt

    def status(self, provider_message_id: str) -> ProviderReceipt:
        del provider_message_id
        return self.receipt


def _condition_alert_job(
    connection: Connection[tuple[object, ...]], outbox_id: UUID, home_id: UUID
) -> WorkerJob:
    row = connection.execute(
        "SELECT request_id FROM app.condition_alert_outbox WHERE id = %s", (outbox_id,)
    ).fetchone()
    assert row is not None and isinstance(row[0], str)
    return WorkerJob(
        id=1,
        home_id=home_id,
        kind="condition_alert_delivery",
        payload={"outbox_id": str(outbox_id)},
        attempts=1,
        max_attempts=3,
        request_id=row[0],
        parent_job_id=None,
        pending_children=0,
    )


def test_alert_delivery_falls_back_to_email_and_sends_recovery(
    condition_alert_camera: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec alerts: push failure falls back to verified email and recovery is sent."""
    home_id, device_id, _member_id = condition_alert_camera
    now = datetime.now(UTC)
    push = _Provider(ProviderReceipt("failed", error_code="push_unavailable"))
    email = _Provider(ProviderReceipt("sent", provider_message_id="email-open"))
    providers: dict[Channel, NotificationProvider] = {"push": push, "email": email}
    settings = WorkerSettings.model_construct(app_env="test", billing_staging_override=False)
    with connect(DatabaseSettings.load().database_url, autocommit=True) as connection:
        connection.execute("UPDATE app.devices SET is_online = FALSE WHERE id = %s", (device_id,))
        incident_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is offline.",
            due_at=now,
            now=now,
        )
        opening = connection.execute(
            "SELECT id FROM app.condition_alert_outbox WHERE incident_id = %s "
            "AND transition = 'opened'",
            (incident_id,),
        ).fetchone()
        assert opening is not None and isinstance(opening[0], UUID)
        opened = dispatch_condition_alert(
            connection,
            _condition_alert_job(connection, opening[0], home_id),
            now,
            providers,
            settings,
            WorkerMetrics(),
        )
        connection.execute("UPDATE app.devices SET is_online = TRUE WHERE id = %s", (device_id,))
        resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is back online.",
            due_at=now,
            now=now,
        )
        recovery = connection.execute(
            "SELECT id FROM app.condition_alert_outbox WHERE incident_id = %s "
            "AND transition = 'recovered'",
            (incident_id,),
        ).fetchone()
        assert recovery is not None and isinstance(recovery[0], UUID)
        recovered = dispatch_condition_alert(
            connection,
            _condition_alert_job(connection, recovery[0], home_id),
            now,
            {"push": _Provider(ProviderReceipt("sent"))},
            settings,
            WorkerMetrics(),
        )

    assert opened["status"] == "sent"
    assert opened["channel"] == "email"
    assert len(push.notifications) == 1
    assert len(email.notifications) == 1
    assert recovered["status"] == "sent"
    assert recovered["transition"] == "recovered"


def test_failed_open_notice_does_not_create_recovery_notice(
    condition_alert_camera: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec alerts: recovery is sent only after an opening notice succeeds."""
    home_id, device_id, _member_id = condition_alert_camera
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url, autocommit=True) as connection:
        connection.execute("UPDATE app.devices SET is_online = FALSE WHERE id = %s", (device_id,))
        incident_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is offline.",
            due_at=now,
            now=now,
        )
        opening_row = connection.execute(
            "SELECT id FROM app.condition_alert_outbox WHERE incident_id = %s",
            (incident_id,),
        ).fetchone()
        assert opening_row is not None and isinstance(opening_row[0], UUID)
        opening_id = opening_row[0]
        failed_providers: dict[Channel, NotificationProvider] = {
            "push": _Provider(ProviderReceipt("failed", error_code="push_down")),
            "email": _Provider(ProviderReceipt("failed", error_code="email_down")),
        }
        result = dispatch_condition_alert(
            connection,
            _condition_alert_job(connection, opening_id, home_id),
            now,
            failed_providers,
            WorkerSettings.model_construct(app_env="test", billing_staging_override=False),
            WorkerMetrics(),
        )
        resolve_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is back online.",
            due_at=now,
            now=now,
        )
        transitions = connection.execute(
            "SELECT transition, status FROM app.condition_alert_outbox WHERE incident_id = %s",
            (incident_id,),
        ).fetchall()

    assert result["status"] == "failed"
    assert transitions == [("opened", "suppressed")]


def test_quiet_hours_defer_delivery_and_queue_retry(
    condition_alert_camera: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec alerts: quiet hours defer a non-urgent notice without losing its incident."""
    home_id, device_id, member_id = condition_alert_camera
    now = datetime(2026, 12, 14, 12, tzinfo=UTC)
    with connect(DatabaseSettings.load().database_url, autocommit=True) as connection:
        connection.execute(
            "UPDATE app.ring_device_coverage SET refreshed_at = %s WHERE device_id = %s",
            (now, device_id),
        )
        connection.execute("UPDATE app.devices SET is_online = FALSE WHERE id = %s", (device_id,))
        connection.execute(
            "UPDATE app.members SET quiet_hours = %s WHERE id = %s",
            ('{"start":"09:00","end":"17:00"}', member_id),
        )
        incident_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_offline",
            body="Your camera is offline.",
            due_at=now,
            now=now,
        )
        outbox_row = connection.execute(
            "SELECT id FROM app.condition_alert_outbox WHERE incident_id = %s",
            (incident_id,),
        ).fetchone()
        assert outbox_row is not None and isinstance(outbox_row[0], UUID)
        outbox_id = outbox_row[0]
        providers: dict[Channel, NotificationProvider] = {
            "push": _Provider(ProviderReceipt("sent"))
        }
        result = dispatch_condition_alert(
            connection,
            _condition_alert_job(connection, outbox_id, home_id),
            now,
            providers,
            WorkerSettings.model_construct(app_env="test", billing_staging_override=False),
            WorkerMetrics(),
        )
        outbox_status = connection.execute(
            "SELECT status FROM app.condition_alert_outbox WHERE id = %s", (outbox_id,)
        ).fetchone()
        retry = connection.execute(
            """SELECT run_at FROM app.worker_jobs WHERE kind = 'condition_alert_delivery'
               AND idempotency_key LIKE %s""",
            (f"condition-alert-retry:{outbox_id}:%",),
        ).fetchone()

    assert result["status"] == "deferred"
    assert outbox_status == ("deferred",)
    assert retry == (datetime(2026, 12, 14, 17, tzinfo=UTC),)


def test_active_incident_has_at_most_one_reminder_per_day(
    condition_alert_camera: tuple[UUID, UUID, UUID],
) -> None:
    """OpenSpec alerts: repeated reminder scheduling is idempotent for one incident/day."""
    home_id, device_id, _member_id = condition_alert_camera
    now = datetime.now(UTC)
    due_at = now + timedelta(days=1)
    with connect(DatabaseSettings.load().database_url) as connection:
        incident_id = open_condition_alert(
            connection,
            home_id=home_id,
            device_id=device_id,
            condition="camera_view_blocked",
            body="Your camera view is blocked.",
            due_at=now,
            now=now,
        )
        first = enqueue_condition_reminder(
            connection,
            incident_id=incident_id,
            home_id=home_id,
            body="Your camera view is still blocked.",
            due_at=due_at,
            now=now,
        )
        duplicate = enqueue_condition_reminder(
            connection,
            incident_id=incident_id,
            home_id=home_id,
            body="Your camera view is still blocked.",
            due_at=due_at,
            now=now,
        )
        count = connection.execute(
            "SELECT count(*) FROM app.condition_alert_outbox WHERE incident_id = %s "
            "AND transition = 'reminder'",
            (incident_id,),
        ).fetchone()

    assert first is True
    assert duplicate is False
    assert count == (1,)
