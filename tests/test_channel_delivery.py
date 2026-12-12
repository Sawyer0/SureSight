"""Real-Postgres coverage for notification routing and delivery audit."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection, connect
from psycopg.types.json import Jsonb

from database_settings import DatabaseSettings
from suresight_core.channels.delivery_records import (
    mark_circle_unreached,
    recover_stuck_deliveries,
)
from suresight_core.channels.delivery_router import (
    build_dedupe_key,
    deliver_notification,
    order_channels,
)
from suresight_core.channels.delivery_types import (
    Channel,
    DeliveryKind,
    DeliveryState,
    Notification,
    ProviderReceipt,
)
from suresight_core.jobs.ids import new_ulid


def _dsn() -> str:
    """Load the configured real-Postgres test URL."""
    return DatabaseSettings.load().database_url


class Provider:
    """Deterministic provider test double with observable sends."""

    def __init__(self, receipt: ProviderReceipt) -> None:
        self.receipt = receipt
        self.sent = 0
        self.status_checks = 0

    def send(
        self,
        notification: Notification,
        connection: Connection[tuple[object, ...]],
    ) -> ProviderReceipt:
        del connection
        self.sent += 1
        return self.receipt

    def status(self, provider_message_id: str) -> ProviderReceipt:
        self.status_checks += 1
        return self.receipt


class Metrics:
    """Capture bounded delivery observations for assertions."""

    def __init__(self) -> None:
        self.events: list[tuple[Channel, DeliveryState, float]] = []

    def observe(self, channel: Channel, status: DeliveryState, elapsed_seconds: float) -> None:
        self.events.append((channel, status, elapsed_seconds))


@pytest.fixture
def delivery_fixture() -> Iterator[tuple[UUID, UUID, UUID]]:
    """Create a home, accepted member, and emergency row in real Postgres."""
    user_id, home_id, member_id, emergency_id, holder_member_id = (uuid4() for _ in range(5))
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
                       'accepted', ARRAY['text','push','email'], NULL),
                      (%s, %s, NULL, 'm-delivery', 'Delivery recipient', 'circle_member',
                       'accepted', ARRAY['text','push','email'], NULL)""",
            (holder_member_id, home_id, user_id, member_id, home_id),
        )
        connection.execute(
            """INSERT INTO app.emergencies (id, home_id, short_ref, reason)
               VALUES (%s, %s, 'em-delivery', 'check_in_help')""",
            (emergency_id, home_id),
        )
    try:
        yield home_id, member_id, emergency_id
    finally:
        with connect(_dsn()) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _notification(
    home_id: UUID, member_id: UUID, *, kind: str = "check_in", emergency_id: UUID | None = None
) -> Notification:
    """Build an immutable test notification with a unique request ID."""
    return Notification(
        home_id=home_id,
        member_id=member_id,
        kind=cast(DeliveryKind, kind),
        request_id=new_ulid(),
        body="A check-in is ready.",
        emergency_id=emergency_id,
    )


def test_order_channels_ignores_member_preference_order() -> None:
    assert order_channels(["alexa", "email", "push", "text"]) == [
        "text",
        "push",
        "email",
        "alexa",
    ]


def test_disabled_text_falls_back_across_push_to_email(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Disabled text is skipped, then failed push falls through to email."""
    home_id, member_id, _ = delivery_fixture
    notification = _notification(home_id, member_id)
    providers: dict[Channel, Provider] = {
        "push": Provider(ProviderReceipt("failed", error_code="unavailable")),
        "email": Provider(ProviderReceipt("sent", provider_message_id="mail-1")),
    }
    metrics = Metrics()
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(
            connection, notification, providers, metrics, datetime.now(UTC), text_enabled=False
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
    assert providers["push"].sent == providers["email"].sent == 1


def test_stage4_task_1_2_subscription_blocks_non_emergency_text_only(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Stage 4 task 1.2: unpaid status suppresses SMS but preserves fallback channels."""
    home_id, member_id, emergency_id = delivery_fixture
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.homes SET subscription_status = 'canceled' WHERE id = %s", (home_id,)
        )
    text = Provider(ProviderReceipt("sent", "sms-1"))
    push = Provider(ProviderReceipt("sent", "push-1"))
    now = datetime.now(UTC)
    with connect(_dsn(), autocommit=True) as connection:
        routine = deliver_notification(
            connection,
            _notification(home_id, member_id),
            {"text": text, "push": push},
            Metrics(),
            now,
            text_enabled=True,
        )
        emergency = deliver_notification(
            connection,
            _notification(home_id, member_id, kind="emergency", emergency_id=emergency_id),
            {"text": text},
            Metrics(),
            now,
            text_enabled=True,
        )
        rows = connection.execute(
            "SELECT kind, channel FROM app.deliveries WHERE home_id = %s ORDER BY kind, channel",
            (home_id,),
        ).fetchall()
    assert (routine.status, routine.channel) == ("sent", "push")
    assert (emergency.status, emergency.channel) == ("sent", "text")
    assert rows == [("check_in", "push"), ("emergency", "text")]
    assert text.sent == push.sent == 1


def test_unconfigured_channels_are_skipped_without_delivery_rows(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Missing adapters are logged by the router and do not count as delivery attempts."""
    home_id, member_id, _ = delivery_fixture
    notification = _notification(home_id, member_id)
    push = Provider(ProviderReceipt("sent", "push-configured"))
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(
            connection,
            notification,
            {"push": push},
            Metrics(),
            datetime.now(UTC),
            text_enabled=True,
        )
        rows = connection.execute(
            "SELECT channel, status FROM app.deliveries WHERE request_id = %s ORDER BY id",
            (notification.request_id,),
        ).fetchall()
    assert (result.status, result.channel) == ("sent", "push")
    assert rows == [("push", "sent")]


def test_reversed_member_preferences_still_use_fixed_text_first_order(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Member channel ordering cannot alter the text, push, email fallback contract."""
    home_id, member_id, _ = delivery_fixture
    notification = _notification(home_id, member_id)
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.members SET channels = ARRAY['alexa','email','push','text'] WHERE id = %s",
            (member_id,),
        )
    providers: dict[Channel, Provider] = {
        "text": Provider(ProviderReceipt("sent", "sms-1")),
        "push": Provider(ProviderReceipt("sent", "push-1")),
        "email": Provider(ProviderReceipt("sent", "mail-1")),
    }
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(
            connection,
            notification,
            providers,
            Metrics(),
            datetime.now(UTC),
            text_enabled=True,
        )
        rows = connection.execute(
            "SELECT channel, status FROM app.deliveries WHERE request_id = %s ORDER BY id",
            (notification.request_id,),
        ).fetchall()
    assert (result.status, result.channel) == ("sent", "text")
    assert rows == [("text", "sent")]
    assert providers["text"].sent == 1
    assert providers["push"].sent == providers["email"].sent == 0


def test_unconfigured_alexa_is_skipped_without_delivery_row(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Alexa fallback without a configured Alexa provider is not counted as reached."""
    home_id, member_id, _ = delivery_fixture
    notification = _notification(home_id, member_id)
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.members SET channels = ARRAY['alexa'] WHERE id = %s", (member_id,)
        )
    with connect(_dsn(), autocommit=True) as connection:
        result = deliver_notification(
            connection, notification, {}, Metrics(), datetime.now(UTC), text_enabled=True
        )
        rows = connection.execute(
            "SELECT channel, status FROM app.deliveries WHERE request_id = %s",
            (notification.request_id,),
        ).fetchall()
    assert (result.status, result.channel) == ("failed", "alexa")
    assert rows == []


def test_quiet_hours_defer_routine_and_emergency_bypasses(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Routine sends defer in the home timezone while an emergency sends now."""
    home_id, member_id, emergency_id = delivery_fixture
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.homes SET timezone = 'America/New_York' WHERE id = %s", (home_id,)
        )
        connection.execute(
            "UPDATE app.members SET quiet_hours = %s WHERE id = %s",
            (Jsonb({"start": "22:00", "end": "07:00"}), member_id),
        )
    now = datetime(2026, 12, 9, 3, tzinfo=UTC)
    providers: dict[Channel, Provider] = {
        "text": Provider(ProviderReceipt("sent", "text")),
        "push": Provider(ProviderReceipt("sent", "push")),
        "email": Provider(ProviderReceipt("sent", "email")),
    }
    metrics = Metrics()
    with connect(_dsn(), autocommit=True) as connection:
        routine = deliver_notification(
            connection,
            _notification(home_id, member_id),
            providers,
            metrics,
            now,
            text_enabled=True,
        )
        emergency = deliver_notification(
            connection,
            _notification(home_id, member_id, kind="emergency", emergency_id=emergency_id),
            providers,
            metrics,
            now,
            text_enabled=True,
        )
    assert routine.status == "deferred"
    assert routine.retry_at == datetime(2026, 12, 9, 12, tzinfo=UTC)
    assert (emergency.status, emergency.channel) == ("sent", "text")
    assert providers["text"].sent == 1


def test_circle_unreached_distinguishes_delivered_from_unreachable(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """Emergency delivery rows distinguish reached-no-claim from no delivery."""
    home_id, member_id, emergency_id = delivery_fixture
    notification = _notification(home_id, member_id, kind="emergency", emergency_id=emergency_id)
    provider = Provider(ProviderReceipt("sent", provider_message_id="push-2"))
    with connect(_dsn(), autocommit=True) as connection:
        deliver_notification(
            connection,
            notification,
            {"text": provider},
            Metrics(),
            datetime.now(UTC),
            text_enabled=True,
        )
        outcome = mark_circle_unreached(connection, emergency_id, datetime.now(UTC))
        status = connection.execute(
            "SELECT status FROM app.emergencies WHERE id = %s", (emergency_id,)
        ).fetchone()
    assert outcome == "reached_no_claim"
    assert status == ("circle_unreached",)


def test_stuck_unknown_delivery_is_failed_without_resend(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """An old sending row with no message ID becomes unknown_outcome."""
    home_id, member_id, _ = delivery_fixture
    notification = _notification(home_id, member_id)
    key = build_dedupe_key(notification.request_id, member_id, "check_in", "text", None)
    now = datetime.now(UTC)
    with connect(_dsn(), autocommit=True) as connection:
        connection.execute(
            """INSERT INTO app.deliveries
               (id, home_id, member_id, kind, request_id, dedupe_key, channel, status,
                created_at, updated_at)
               VALUES (%s, %s, %s, 'check_in', %s, %s, 'text', 'sending', %s, %s)""",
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


def test_pending_sms_attempt_is_status_checked_before_any_reuse(
    delivery_fixture: tuple[UUID, UUID, UUID],
) -> None:
    """An existing text sending record is reconciled, never sent a second time."""
    home_id, member_id, _ = delivery_fixture
    notification = _notification(home_id, member_id)
    key = build_dedupe_key(notification.request_id, member_id, "check_in", "text", None)
    provider = Provider(ProviderReceipt("pending", provider_message_id="sms-1"))
    with connect(_dsn(), autocommit=True) as connection:
        connection.execute(
            """INSERT INTO app.deliveries
               (id, home_id, member_id, kind, request_id, dedupe_key, channel,
                provider_message_id, status)
               VALUES (%s, %s, %s, 'check_in', %s, %s, 'text', 'sms-1', 'sending')""",
            (uuid4(), home_id, member_id, notification.request_id, key),
        )
        result = deliver_notification(
            connection,
            notification,
            {"text": provider, "push": Provider(ProviderReceipt("sent", "push-1"))},
            Metrics(),
            datetime.now(UTC),
            text_enabled=True,
        )
    assert (result.status, result.channel) == ("sending", "text")
    assert provider.status_checks == 1
    assert provider.sent == 0
