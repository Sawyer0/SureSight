"""OpenSpec:
specs/alexa-home-sensors-and-voice/spec.md and specs/single-holder-home-account/spec.md.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

from support_keys import SureSightTestKeys
from suresight_core.alexa import smart_home as smart_home_module
from suresight_core.alexa import smart_home_store as smart_home_store_module
from suresight_core.alexa.smart_home import (
    AlexaSmartHomeClient,
    AlexaSmartHomeError,
    LwaInvalidGrantError,
    LwaTokens,
    dispatch_change_report,
    send_change_report_with_refresh,
)
from suresight_core.alexa.smart_home_store import (
    SmartHomeLink,
    VirtualSensor,
    decrypt_lwa_token,
    encrypt_lwa_token,
    list_virtual_sensors,
    load_locked_smart_home_link,
    update_virtual_sensor,
)
from suresight_core.ring.crypto import TokenKeyring


def test_lwa_token_encryption_binds_link_kind_and_key_version(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Stored LWA tokens use link-scoped AES-GCM authenticated data."""
    keyring = TokenKeyring(
        current_version=2,
        keys={
            1: suresight_test_keys.raw("alexa-smart-home-1"),
            2: suresight_test_keys.raw("alexa-smart-home-2"),
        },
    )
    link_id = uuid4()
    version, encrypted = encrypt_lwa_token(keyring, link_id, "access", "lwa-access-value")

    assert version == 2
    assert decrypt_lwa_token(keyring, link_id, "access", version, encrypted) == "lwa-access-value"
    with pytest.raises(ValueError, match="failed authentication"):
        decrypt_lwa_token(keyring, uuid4(), "access", version, encrypted)
    with pytest.raises(ValueError, match="failed authentication"):
        decrypt_lwa_token(keyring, link_id, "refresh", version, encrypted)


def test_virtual_sensor_listing_orders_home_wide_endpoints_first() -> None:
    class EmptyRows:
        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class QueryCapture:
        query = ""

        def execute(self, query: str, params: object) -> EmptyRows:
            del params
            self.query = query
            return EmptyRows()

    connection = QueryCapture()
    assert list_virtual_sensors(cast(Connection[tuple[object, ...]], connection), uuid4()) == ()
    assert "ORDER BY device_id NULLS FIRST, sensor_kind, endpoint_id" in connection.query
    assert "check_in_trigger" not in connection.query


def test_lwa_profile_maps_to_holder_without_presence_gate() -> None:
    home_id = uuid4()

    class HolderConnection:
        query = ""

        def execute(self, query: str, params: object) -> object:
            self.query = query
            assert params == ("verified-lwa-user",)
            return _SingleRow((home_id,))

    connection = HolderConnection()
    assert (
        smart_home_store_module.link_home_for_lwa_user(
            cast(Connection[tuple[object, ...]], connection), "verified-lwa-user"
        )
        == home_id
    )
    assert "role = 'holder'" in connection.query
    assert "is_person_at_home" not in connection.query


class _SingleRow:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row

    def fetchone(self) -> tuple[object, ...]:
        return self.row


def test_lwa_authorization_exchange_and_profile_lookup_are_validated() -> None:
    """The client sends form data and returns only validated LWA response fields."""
    calls: list[tuple[str, str, Mapping[str, str], bytes | None]] = []

    def http_request(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        calls.append((method, url, headers, body))
        if url.endswith("/auth/o2/token"):
            return 200, json.dumps(
                {
                    "access_token": "access-test",
                    "refresh_token": "refresh-test",
                    "expires_in": 3600,
                }
            ).encode()
        return 200, b'{"user_id":"lwa-user-1"}'

    client = AlexaSmartHomeClient("client", "secret", http_request=http_request)
    tokens = client.exchange_authorization_code("auth code")

    assert tokens == LwaTokens("access-test", "refresh-test", 3600)
    assert parse_qs(cast(bytes, calls[0][3]).decode("ascii")) == {
        "grant_type": ["authorization_code"],
        "code": ["auth code"],
        "client_id": ["client"],
        "client_secret": ["secret"],
    }
    assert client.user_profile("profile-access") == "lwa-user-1"
    assert calls[1][2]["Authorization"] == "Bearer profile-access"


def test_lwa_invalid_grant_is_typed_and_does_not_expose_response() -> None:
    """A revoked refresh token yields a safe typed relinking error."""

    def http_request(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        del method, url, headers, body
        return 400, b'{"error":"invalid_grant","error_description":"private"}'

    client = AlexaSmartHomeClient("client", "secret", http_request=http_request)

    with pytest.raises(LwaInvalidGrantError) as caught:
        client.refresh("refresh-value")
    assert "private" not in str(caught.value)
    assert caught.value.code == "ALEXA_SMART_HOME_LINK_BROKEN"
    assert caught.value.retryable is False


def test_change_report_429_retries_are_spaced_and_event_has_contact_state() -> None:
    """Alexa 429 responses retry three times at >=1s; payload contains no extra data."""
    responses = iter([(429, b""), (429, b""), (429, b""), (202, b"")])
    sent: list[tuple[str, str, Mapping[str, str], bytes | None]] = []
    pauses: list[float] = []

    def http_request(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        sent.append((method, url, headers, body))
        return next(responses)

    client = AlexaSmartHomeClient(
        "client",
        "secret",
        http_request=http_request,
        sleeper=pauses.append,
        jitter=lambda: 0,
    )
    sampled_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    status = client.send_change_report(
        "https://api.amazonalexa.com",
        "access-value",
        endpoint_id="suresight-endpoint-1",
        state="NOT_DETECTED",
        now=sampled_at,
    )

    assert status == 202
    assert len(sent) == 4
    assert pauses == [1.0, 1.0, 2.0]
    assert all(item[1] == "https://api.amazonalexa.com/v3/events" for item in sent)
    payload = json.loads(cast(bytes, sent[0][3]))
    event = payload["event"]
    assert event["header"]["name"] == "ChangeReport"
    assert event["endpoint"]["endpointId"] == "suresight-endpoint-1"
    changed = event["payload"]["change"]["properties"]
    assert changed == [
        {
            "namespace": "Alexa.ContactSensor",
            "name": "detectionState",
            "value": "NOT_DETECTED",
            "timeOfSample": "2026-12-01T12:00:00.000Z",
            "uncertaintyInMilliseconds": 0,
        }
    ]
    assert event["context"]["properties"][0]["value"] == {"value": "OK"}


def test_change_report_endpoint_is_validated() -> None:
    """Only the approved Alexa regional endpoint hosts are accepted."""

    def http_request(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        del method, url, headers, body
        return 202, b""

    client = AlexaSmartHomeClient("client", "secret", http_request=http_request)

    with pytest.raises(ValueError, match="approved regional endpoint"):
        client.send_change_report(
            "https://untrusted.invalid",
            "access-value",
            endpoint_id="suresight-endpoint-1",
            state="DETECTED",
        )


class _Result:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row


class _LinkConnection:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row
        self.statement = ""

    def execute(self, statement: str, parameters: object = None) -> _Result:
        del parameters
        self.statement = statement
        return _Result(self.row)


def test_locked_smart_home_link_uses_row_lock_before_decrypting(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Token refresh reads link credentials under SELECT FOR UPDATE."""
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("alexa-smart-home-3")}
    )
    link_id, home_id = uuid4(), uuid4()
    _, access = encrypt_lwa_token(keyring, link_id, "access", "access-value")
    _, refresh = encrypt_lwa_token(keyring, link_id, "refresh", "refresh-value")
    expires = datetime.now(UTC) + timedelta(hours=1)
    connection = _LinkConnection(
        (
            link_id,
            home_id,
            "lwa-user-1",
            access,
            refresh,
            1,
            expires,
            "https://api.amazonalexa.com",
            "active",
        )
    )

    link = load_locked_smart_home_link(
        cast(Connection[tuple[object, ...]], connection), link_id, keyring
    )

    assert "FOR UPDATE" in connection.statement
    assert link.access_token == "access-value"
    assert link.refresh_token == "refresh-value"


def test_sensor_transition_queues_change_report_after_three_second_debounce(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transition inside three seconds queues delivery no earlier than the boundary."""
    changed_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    last_reported_at = changed_at - timedelta(seconds=1)
    home_id = uuid4()
    connection = _SensorConnection(last_reported_at)
    ensured_homes: list[UUID] = []

    def ensure_sensors(
        _connection: Connection[tuple[object, ...]], selected_home: UUID, _now: datetime
    ) -> tuple[VirtualSensor, ...]:
        ensured_homes.append(selected_home)
        return ()

    monkeypatch.setattr(smart_home_store_module, "virtual_sensor_consent_active", _active_consent)
    monkeypatch.setattr(smart_home_store_module, "ensure_virtual_sensors", ensure_sensors)

    changed = update_virtual_sensor(
        cast(Connection[tuple[object, ...]], connection),
        home_id=home_id,
        sensor_kind="camera_needs_light",
        device_id=uuid4(),
        state="NOT_DETECTED",
        now=changed_at,
    )

    assert changed is True
    assert connection.enqueued_run_at == last_reported_at + timedelta(seconds=3)
    assert ensured_homes == [home_id]


def test_change_report_dispatch_observes_three_second_debounce_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending report is deferred until three seconds after the prior report."""
    home_id = uuid4()
    sensor_id = uuid4()
    last_reported_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    now = last_reported_at + timedelta(seconds=2)
    sensor = VirtualSensor(
        uuid4(),
        home_id,
        None,
        "package_waiting",
        "suresight-package-waiting",
        "Package Waiting",
        "DETECTED",
        now,
        last_reported_at,
    )
    connection = _TransactionConnection()
    deferred: list[datetime] = []

    def load_sensor(_connection: Connection[tuple[object, ...]], _sensor_id: UUID) -> VirtualSensor:
        return sensor

    def find_link(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> UUID:
        return uuid4()

    def defer_report(
        _connection: Connection[tuple[object, ...]],
        _sensor: VirtualSensor,
        run_at: datetime,
    ) -> None:
        deferred.append(run_at)

    monkeypatch.setattr(smart_home_module, "sensor_for_change_report", load_sensor)
    monkeypatch.setattr(smart_home_module, "virtual_sensor_consent_active", _active_consent)
    monkeypatch.setattr(smart_home_module, "smart_home_link_id_for_home", find_link)
    monkeypatch.setattr(smart_home_module, "_defer_change_report", defer_report)

    result = dispatch_change_report(
        cast(Connection[tuple[object, ...]], connection),
        sensor_id,
        AlexaSmartHomeClient("client", "secret", http_request=_constant_401),
        TokenKeyring(current_version=1, keys={1: bytes(32)}),
        now,
    )

    assert result == {"status": "deferred_debounce"}
    assert deferred == [last_reported_at + timedelta(seconds=3)]


def test_change_report_dispatch_allows_delivery_at_three_second_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A report can be delivered once the three-second minimum has elapsed."""
    home_id = uuid4()
    sensor_id = uuid4()
    last_reported_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    now = last_reported_at + timedelta(seconds=3)
    sensor = VirtualSensor(
        uuid4(),
        home_id,
        None,
        "package_waiting",
        "suresight-package-waiting",
        "Package Waiting",
        "DETECTED",
        now,
        last_reported_at,
    )
    connection = _TransactionConnection()
    deliveries: list[UUID] = []

    def load_sensor(_connection: Connection[tuple[object, ...]], _sensor_id: UUID) -> VirtualSensor:
        return sensor

    def find_link(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> UUID:
        return uuid4()

    def deliver_report(
        _connection: Connection[tuple[object, ...]],
        selected_sensor: VirtualSensor,
        _link_id: UUID,
        _client: AlexaSmartHomeClient,
        _keyring: TokenKeyring,
        _now: datetime,
    ) -> str:
        deliveries.append(selected_sensor.id)
        return "sent"

    monkeypatch.setattr(smart_home_module, "sensor_for_change_report", load_sensor)
    monkeypatch.setattr(smart_home_module, "virtual_sensor_consent_active", _active_consent)
    monkeypatch.setattr(smart_home_module, "smart_home_link_id_for_home", find_link)
    monkeypatch.setattr(smart_home_module, "_deliver_change_report", deliver_report)

    result = dispatch_change_report(
        cast(Connection[tuple[object, ...]], connection),
        sensor_id,
        AlexaSmartHomeClient("client", "secret", http_request=_constant_401),
        TokenKeyring(current_version=1, keys={1: bytes(32)}),
        now,
    )

    assert result == {"status": "sent"}
    assert deliveries == [sensor.id]


def test_sensor_transition_without_consent_does_not_register_or_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing virtual-sensor consent prevents endpoint registration and state changes."""
    connection = _SensorConnection(datetime(2026, 12, 1, tzinfo=UTC))
    ensure_calls = 0

    def ensure(*_args: object) -> tuple[VirtualSensor, ...]:
        nonlocal ensure_calls
        ensure_calls += 1
        return ()

    monkeypatch.setattr(smart_home_store_module, "virtual_sensor_consent_active", _no_consent)
    monkeypatch.setattr(smart_home_store_module, "ensure_virtual_sensors", ensure)

    changed = update_virtual_sensor(
        cast(Connection[tuple[object, ...]], connection),
        home_id=uuid4(),
        sensor_kind="camera_needs_light",
        device_id=uuid4(),
        state="NOT_DETECTED",
        now=datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert changed is False
    assert ensure_calls == 0
    assert connection.state_update_count == 0
    assert connection.enqueued_run_at is None


def test_sensor_state_updates_without_active_link_but_queues_no_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """State remains current without a link so a later Discover sees it, with no job."""
    connection = _SensorConnection(datetime(2026, 12, 1, tzinfo=UTC), active_link=False)
    home_id = uuid4()
    ensured_homes: list[UUID] = []

    def ensure_sensors(
        _connection: Connection[tuple[object, ...]], selected_home: UUID, _now: datetime
    ) -> tuple[VirtualSensor, ...]:
        ensured_homes.append(selected_home)
        return ()

    monkeypatch.setattr(smart_home_store_module, "virtual_sensor_consent_active", _active_consent)
    monkeypatch.setattr(smart_home_store_module, "ensure_virtual_sensors", ensure_sensors)

    changed = update_virtual_sensor(
        cast(Connection[tuple[object, ...]], connection),
        home_id=home_id,
        sensor_kind="camera_needs_light",
        device_id=uuid4(),
        state="NOT_DETECTED",
        now=datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert changed is True
    assert connection.state_update_count == 1
    assert connection.enqueued_run_at is None
    assert ensured_homes == [home_id]


class _SensorConnection:
    def __init__(self, last_reported_at: datetime, *, active_link: bool = True) -> None:
        self.last_reported_at = last_reported_at
        self.active_link = active_link
        self.enqueued_run_at: datetime | None = None
        self.state_update_count = 0

    def execute(self, statement: str, parameters: object = None) -> _Result:
        if "app.alexa_smart_home_links" in statement:
            return _Result((self.active_link,))
        if "SELECT id, current_state, last_reported_at" in statement:
            return _Result((uuid4(), "DETECTED", self.last_reported_at))
        if "UPDATE app.alexa_virtual_sensors" in statement:
            self.state_update_count += 1
            return _Result(None)
        if "INSERT INTO app.worker_jobs" in statement:
            if isinstance(parameters, tuple):
                self.enqueued_run_at = cast(datetime, parameters[3])
            return _Result((1,))
        return _Result(None)


def _active_consent(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> bool:
    return True


def _no_consent(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> bool:
    return False


def test_change_report_401_refreshes_once_then_retries(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Event Gateway 401 triggers one LWA refresh and one retry with the new token."""
    link_id, home_id, sensor_id = uuid4(), uuid4(), uuid4()
    link = SmartHomeLink(
        link_id,
        home_id,
        "lwa-user-1",
        "old-access",
        "refresh",
        datetime(2027, 1, 1, tzinfo=UTC),
        "https://api.amazonalexa.com",
        "active",
    )
    sensor = VirtualSensor(
        sensor_id,
        home_id,
        None,
        "all_cameras_watching",
        "suresight-all-cameras-watching",
        "All Cameras Watching",
        "NOT_DETECTED",
        datetime(2026, 12, 1, tzinfo=UTC),
        None,
    )
    http_statuses = iter([(401, b""), (202, b"")])
    authorization_headers: list[str] = []

    def http_request(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        del method, url, body
        authorization_headers.append(headers["Authorization"])
        return next(http_statuses)

    client = AlexaSmartHomeClient("client", "secret", http_request=http_request)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("alexa-smart-home-4")}
    )
    refreshed_link = SmartHomeLink(
        link.id,
        link.home_id,
        link.lwa_user_id,
        "new-access",
        "new-refresh",
        link.access_expires_at,
        link.event_gateway_url,
        "active",
    )
    refresh_calls = 0

    def refresh_link(*_args: object) -> SmartHomeLink:
        nonlocal refresh_calls
        refresh_calls += 1
        return refreshed_link

    monkeypatch.setattr(smart_home_module, "_refresh_link", refresh_link)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    status = send_change_report_with_refresh(
        cast(Connection[tuple[object, ...]], object()),
        sensor,
        link,
        client,
        keyring,
        now,
        already_refreshed=False,
    )

    assert status == 202
    assert refresh_calls == 1
    assert authorization_headers == ["Bearer old-access", "Bearer new-access"]

    with pytest.raises(AlexaSmartHomeError, match="rejected a refreshed token"):
        send_change_report_with_refresh(
            cast(Connection[tuple[object, ...]], object()),
            sensor,
            refreshed_link,
            AlexaSmartHomeClient("client", "secret", http_request=_constant_401),
            keyring,
            now,
            already_refreshed=True,
        )
    assert refresh_calls == 1


def test_invalid_grant_commits_broken_link_before_error_reaches_worker(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Invalid grant persists link status in a committed transaction before raising."""
    home_id, sensor_id = uuid4(), uuid4()
    sensor = VirtualSensor(
        uuid4(),
        home_id,
        None,
        "all_cameras_watching",
        "suresight-all-cameras-watching",
        "All Cameras Watching",
        "NOT_DETECTED",
        datetime(2026, 12, 1, tzinfo=UTC),
        None,
    )
    connection = _TransactionConnection()

    def load_sensor(_connection: object, _sensor_id: UUID) -> VirtualSensor:
        return sensor

    def active_consent(_connection: object, _home_id: UUID) -> bool:
        return True

    def home_link(_connection: object, _home_id: UUID) -> UUID:
        return uuid4()

    def current_link(
        fake_connection: object,
        _link_id: UUID,
        _client: object,
        _keyring: TokenKeyring,
        _now: datetime,
    ) -> tuple[SmartHomeLink, bool]:
        cast(_TransactionConnection, fake_connection).broken_link_written = True
        raise LwaInvalidGrantError()

    monkeypatch.setattr(smart_home_module, "sensor_for_change_report", load_sensor)
    monkeypatch.setattr(smart_home_module, "virtual_sensor_consent_active", active_consent)
    monkeypatch.setattr(smart_home_module, "smart_home_link_id_for_home", home_link)
    monkeypatch.setattr(smart_home_module, "_current_link", current_link)

    result = dispatch_change_report(
        cast(Connection[tuple[object, ...]], connection),
        sensor_id,
        AlexaSmartHomeClient("client", "secret", http_request=_constant_401),
        TokenKeyring(current_version=1, keys={1: suresight_test_keys.raw("alexa-smart-home-5")}),
        datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert result == {"status": "skipped_link_broken"}
    assert connection.broken_link_written is True
    assert connection.committed is True
    assert connection.exception_type_inside_transaction is None


def test_removed_smart_home_link_returns_terminal_result(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A removed link completes the report job with a terminal skipped result."""
    home_id = uuid4()
    sensor = VirtualSensor(
        uuid4(),
        home_id,
        None,
        "all_cameras_watching",
        "suresight-all-cameras-watching",
        "All Cameras Watching",
        "NOT_DETECTED",
        datetime(2026, 12, 1, tzinfo=UTC),
        None,
    )
    connection = _TransactionConnection()

    def load_sensor(_connection: Connection[tuple[object, ...]], _sensor_id: UUID) -> VirtualSensor:
        return sensor

    def no_link(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> UUID | None:
        return None

    monkeypatch.setattr(smart_home_module, "sensor_for_change_report", load_sensor)
    monkeypatch.setattr(smart_home_module, "virtual_sensor_consent_active", _active_consent)
    monkeypatch.setattr(smart_home_module, "smart_home_link_id_for_home", no_link)

    result = dispatch_change_report(
        cast(Connection[tuple[object, ...]], connection),
        sensor.id,
        AlexaSmartHomeClient("client", "secret", http_request=_constant_401),
        TokenKeyring(current_version=1, keys={1: suresight_test_keys.raw("alexa-smart-home-6")}),
        datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert result == {"status": "skipped_link_missing"}
    assert connection.committed is True
    assert connection.exception_type_inside_transaction is None


def test_broken_smart_home_link_returns_terminal_result_without_send(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """An already-broken link is terminal and does not call the Event Gateway."""
    home_id, link_id = uuid4(), uuid4()
    sensor = VirtualSensor(
        uuid4(),
        home_id,
        None,
        "all_cameras_watching",
        "suresight-all-cameras-watching",
        "All Cameras Watching",
        "NOT_DETECTED",
        datetime(2026, 12, 1, tzinfo=UTC),
        None,
    )
    broken_link = SmartHomeLink(
        link_id,
        home_id,
        "lwa-user-1",
        "access",
        "refresh",
        datetime(2027, 1, 1, tzinfo=UTC),
        "https://api.amazonalexa.com",
        "broken",
    )
    connection = _TransactionConnection()
    requests: list[str] = []

    def http_request(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        del method, url, headers, body
        requests.append("sent")
        return 202, b""

    def current_link(
        _connection: Connection[tuple[object, ...]],
        _link_id: UUID,
        _client: AlexaSmartHomeClient,
        _keyring: TokenKeyring,
        _now: datetime,
    ) -> tuple[SmartHomeLink, bool]:
        return broken_link, False

    def load_sensor(_connection: Connection[tuple[object, ...]], _sensor_id: UUID) -> VirtualSensor:
        return sensor

    def find_link(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> UUID:
        return link_id

    monkeypatch.setattr(smart_home_module, "sensor_for_change_report", load_sensor)
    monkeypatch.setattr(smart_home_module, "virtual_sensor_consent_active", _active_consent)
    monkeypatch.setattr(smart_home_module, "smart_home_link_id_for_home", find_link)
    monkeypatch.setattr(smart_home_module, "_current_link", current_link)

    result = dispatch_change_report(
        cast(Connection[tuple[object, ...]], connection),
        sensor.id,
        AlexaSmartHomeClient("client", "secret", http_request=http_request),
        TokenKeyring(current_version=1, keys={1: suresight_test_keys.raw("alexa-smart-home-7")}),
        datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert result == {"status": "skipped_link_broken"}
    assert requests == []
    assert connection.committed is True


class _TransactionConnection:
    def __init__(self) -> None:
        self.broken_link_written = False
        self.committed = False
        self.exception_type_inside_transaction: type[BaseException] | None = None

    def transaction(self) -> _TransactionBoundary:
        return _TransactionBoundary(self)


class _TransactionBoundary:
    def __init__(self, connection: _TransactionConnection) -> None:
        self.connection = connection

    def __enter__(self) -> _TransactionBoundary:
        return self

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: object,
    ) -> bool:
        del exception, traceback
        self.connection.exception_type_inside_transaction = exception_type
        self.connection.committed = exception_type is None
        return False


def _constant_401(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> tuple[int, bytes]:
    """Return an unauthorized Event Gateway response for bounded-retry coverage."""
    del method, url, headers, body
    return 401, b""
