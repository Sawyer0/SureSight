"""Real-Postgres coverage for V1 push, email, and Alexa delivery routing."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from psycopg import Connection, connect
from psycopg.types.json import Jsonb

from database_settings import DatabaseSettings
from suresight_core.channels.delivery_records import recover_stuck_deliveries
from suresight_core.channels.delivery_router import (
    build_dedupe_key,
    deliver_notification,
    order_channels,
)
from suresight_core.channels.delivery_types import (
    Channel,
    DeliveryState,
    Notification,
    ProviderReceipt,
)
from suresight_core.jobs.ids import new_ulid


def _dsn() -> str:
    """Load the configured real-Postgres test URL."""
    return DatabaseSettings.load().database_url


class Provider:
    """Deterministic provider test double with observable sends and status reads."""

    def __init__(self, receipt: ProviderReceipt) -> None:
        self.receipt = receipt
        self.sent = 0
        self.status_checks = 0

    def send(
        self,
        notification: Notification,
        connection: Connection[tuple[object, ...]],
    ) -> ProviderReceipt:
        del notification, connection
        self.sent += 1
        return self.receipt

    def status(self, provider_message_id: str) -> ProviderReceipt:
        del provider_message_id
        self.status_checks += 1
        return self.receipt


class Metrics:
    """Capture bounded delivery observations for assertions."""

    def __init__(self) -> None:
        self.events: list[tuple[Channel, DeliveryState, float]] = []

    def observe(self, channel: Channel, status: DeliveryState, elapsed_seconds: float) -> None:
        self.events.append((channel, status, elapsed_seconds))


@pytest.fixture
def delivery_fixture() -> Iterator[tuple[UUID, UUID]]:
    """Create one account-holder home with push, email, and Alexa preferences."""
    user_id, home_id, member_id = (uuid4() for _ in range(3))
    with connect(_dsn()) as connection:
        connection.execute(
            "INSERT INTO app.users (id, email) VALUES (%s, %s)",
            (user_id, f"{user_id}@test.invalid"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'Delivery test')",
            (home_id, user_id),
        )
        connection.execute(
            """INSERT INTO app.members (id, home_id, user_id, short_ref, display_name, role,
                       invite_status, channels, quiet_hours)
               VALUES (%s, %s, %s, 'h-delivery', 'Delivery holder', 'holder',
                       'accepted', ARRAY['push','email','alexa'], NULL)""",
            (member_id, home_id, user_id),
        )
    try:
        yield home_id, member_id
    finally:
        with connect(_dsn()) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _notification(home_id: UUID, member_id: UUID) -> Notification:
    """Build an immutable camera-check notification with a fresh request ID."""
    return Notification(
        home_id=home_id,
        member_id=member_id,
        kind="camera_check",
        request_id=new_ulid(),
        body="A camera check is ready.",
    )


def test_order_channels_ignores_member_preference_order() -> None:
    assert order_channels(["alexa", "email", "push"]) == ["push", "email", "alexa"]


def test_failed_push_falls_back_to_email(delivery_fixture: tuple[UUID, UUID]) -> None:
    """Failed push falls through to email."""
    home_id, member_id = delivery_fixture
    notification = _notification(home_id, member_id)
    providers: dict[Channel, Provider] = {
        "push": Provider(ProviderReceipt("failed", error_code="unavailable")),
        "email": Provider(ProviderReceipt("sent", provider_message_id="mail-1")),
    }
    metrics = Metrics()
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(
            connection, notification, providers, metrics, datetime.now(UTC)
        )
        rows = connection.execute(
            "SELECT channel, status FROM app.deliveries WHERE request_id = %s",
            (notification.request_id,),
        ).fetchall()
    assert (result.status, result.channel, result.provider_message_id) == (
        "sent",
        "email",
        "mail-1",
    )
    assert dict(rows) == {"push": "failed", "email": "sent"}
    assert [event[:2] for event in metrics.events] == [("push", "failed"), ("email", "sent")]


def test_unconfigured_alexa_is_skipped_without_delivery_row(
    delivery_fixture: tuple[UUID, UUID],
) -> None:
    """Alexa preference without a configured provider is not counted as delivered."""
    home_id, member_id = delivery_fixture
    notification = _notification(home_id, member_id)
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.members SET channels = ARRAY['alexa'] WHERE id = %s", (member_id,)
        )
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(connection, notification, {}, Metrics(), datetime.now(UTC))
        rows = connection.execute(
            "SELECT channel, status FROM app.deliveries WHERE request_id = %s",
            (notification.request_id,),
        ).fetchall()
    assert (result.status, result.channel) == ("failed", "alexa")
    assert rows == []


def test_quiet_hours_defer_delivery(delivery_fixture: tuple[UUID, UUID]) -> None:
    """Configured notifications defer until the home timezone quiet period ends."""
    home_id, member_id = delivery_fixture
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.homes SET timezone = 'America/New_York' WHERE id = %s", (home_id,)
        )
        connection.execute(
            "UPDATE app.members SET quiet_hours = %s WHERE id = %s",
            (Jsonb({"start": "22:00", "end": "07:00"}), member_id),
        )
    now = datetime(2026, 12, 9, 3, tzinfo=UTC)
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(
            connection,
            _notification(home_id, member_id),
            {"push": Provider(ProviderReceipt("sent", "push-1"))},
            Metrics(),
            now,
        )
    assert result.status == "deferred"
    assert result.retry_at == datetime(2026, 12, 9, 12, tzinfo=UTC)


def test_stuck_unknown_delivery_is_failed_without_resend(
    delivery_fixture: tuple[UUID, UUID],
) -> None:
    """An old sending row with no provider ID becomes unknown_outcome."""
    home_id, member_id = delivery_fixture
    notification = _notification(home_id, member_id)
    key = build_dedupe_key(notification.request_id, member_id, "camera_check", "push")
    now = datetime.now(UTC)
    with connect(_dsn(), autocommit=True) as connection:
        connection.execute(
            """INSERT INTO app.deliveries
               (id, home_id, member_id, kind, request_id, dedupe_key, channel, status,
                created_at, updated_at)
               VALUES (%s, %s, %s, 'camera_check', %s, %s, 'push', 'sending', %s, %s)""",
            (
                uuid4(),
                home_id,
                member_id,
                notification.request_id,
                key,
                now - timedelta(minutes=6),
                now - timedelta(minutes=6),
            ),
        )
        count = recover_stuck_deliveries(connection, now, {})
        row = connection.execute(
            "SELECT status, last_error FROM app.deliveries WHERE dedupe_key = %s", (key,)
        ).fetchone()
    assert count == 1
    assert row == ("failed", "unknown_outcome")


def test_pending_provider_attempt_is_not_submitted_twice(
    delivery_fixture: tuple[UUID, UUID],
) -> None:
    """An existing pending delivery stays pending rather than being resubmitted."""
    home_id, member_id = delivery_fixture
    notification = _notification(home_id, member_id)
    key = build_dedupe_key(notification.request_id, member_id, "camera_check", "push")
    provider = Provider(ProviderReceipt("pending", provider_message_id="push-pending"))
    with connect(_dsn(), autocommit=True) as connection:
        connection.execute(
            """INSERT INTO app.deliveries
               (id, home_id, member_id, kind, request_id, dedupe_key, channel,
                provider_message_id, status)
               VALUES (%s, %s, %s, 'camera_check', %s, %s, 'push', 'push-pending', 'sending')""",
            (uuid4(), home_id, member_id, notification.request_id, key),
        )
        result = deliver_notification(
            connection,
            notification,
            {"push": provider},
            Metrics(),
            datetime.now(UTC),
        )
    assert (result.status, result.channel) == ("sending", "push")
    assert provider.status_checks == 1
    assert provider.sent == 0
