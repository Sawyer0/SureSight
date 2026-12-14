"""Ring device synchronization tests against a mock API and real Postgres."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID, uuid4

import pytest
from psycopg import connect
from pydantic import SecretStr

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.linking import sync_devices
from suresight_core.ring.settings import RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)

_CAMERA_ID = "ava1.ring.device.camera-opaque"
_SENSOR_ID = "ava1.ring.device.sensor-opaque"


@dataclass(frozen=True)
class RingLinkFixture:
    """Database identifiers for a real-Postgres Ring device sync test."""

    dsn: str
    home_id: UUID
    link_id: UUID


class RingDeviceState:
    """Track device-specific requests made to the local Ring API fixture."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self.omit_encryption_configuration = False


@pytest.fixture
def ring_device_api() -> Iterator[tuple[str, RingDeviceState]]:
    """Serve Ring JSON:API device, status, and configuration resources."""
    state = RingDeviceState()

    class RingDeviceHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state.paths.append(self.path)
            if self.path == "/v1/devices?include=capabilities,status":
                payload: object = {
                    "data": [
                        {
                            "type": "devices",
                            "id": _CAMERA_ID,
                            "attributes": {"name": "Front Door"},
                            "relationships": {
                                "location": {"data": {"id": "ring-location-test"}},
                                "capabilities": {
                                    "data": {
                                        "type": "device-capabilities",
                                        "id": "camera-capabilities",
                                    }
                                },
                            },
                        },
                        {
                            "type": "devices",
                            "id": _SENSOR_ID,
                            "attributes": {"name": "Entry Contact"},
                            "relationships": {
                                "location": {"data": {"id": "ring-location-test"}},
                                "capabilities": {
                                    "data": {
                                        "type": "device-capabilities",
                                        "id": "sensor-capabilities",
                                    }
                                },
                            },
                        },
                    ],
                    "included": [
                        {
                            "type": "device-capabilities",
                            "id": "camera-capabilities",
                            "attributes": {"video": {"max_resolution": 1080, "codecs": ["H264"]}},
                        },
                        {
                            "type": "device-capabilities",
                            "id": "sensor-capabilities",
                            "attributes": {"motion_detection": {"supported": True}},
                        },
                    ],
                }
            elif self.path == f"/v1/devices/{_CAMERA_ID}/status":
                payload = {
                    "data": {
                        "type": "device-status",
                        "attributes": {"online": True},
                    }
                }
            elif self.path == f"/v1/devices/{_CAMERA_ID}/configurations":
                attributes = (
                    {}
                    if state.omit_encryption_configuration
                    else {"e2e_encryption": {"enabled": True}}
                )
                payload = {"data": {"type": "device-configurations", "attributes": attributes}}
            else:
                payload = {"error": "Unexpected Ring endpoint"}
                self.send_response(404)
                self.send_header("Content-Length", str(len(json.dumps(payload))))
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
                return
            response = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args: object) -> None:
            """Avoid logging test request metadata."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), RingDeviceHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", state
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.fixture
def active_ring_link() -> Iterator[RingLinkFixture]:
    """Create an isolated home and active Ring link in the configured test database."""
    dsn = DatabaseSettings.load().database_url
    user_id = uuid4()
    home_id = uuid4()
    link_id, member_id = uuid4(), uuid4()
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s)",
            (user_id, "Ring linking test"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Ring linking test home"),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status
               ) VALUES (%s, %s, %s, %s, 'Ring holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id, f"m-{member_id}"),
        )
        connection.execute(
            """
            INSERT INTO app.ring_links (
                id, home_id, ring_account_id, ring_location_id, status
            ) VALUES (%s, %s, %s, %s, 'active')
            """,
            (link_id, home_id, f"account-{link_id}", f"location-{link_id}"),
        )
    yield RingLinkFixture(dsn=dsn, home_id=home_id, link_id=link_id)
    with connect(dsn) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _ring_client(
    suresight_test_keys: SureSightTestKeys, endpoint: str, link_id: UUID
) -> RingClient:
    """Create a local Ring client whose token provider verifies its link argument."""
    settings = RingSettings(
        oauth_client_id=SecretStr("test-client"),
        oauth_client_secret=SecretStr("test-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
        api_base_url=endpoint,
    )
    return RingClient(
        settings,
        link_id,
        lambda requested_link: "test-access" if requested_link == link_id else "",
        sleep=lambda delay: None,
        jitter=lambda lower, upper: lower,
    )


def test_sync_devices_persists_only_explicitly_mapped_cameras(
    suresight_test_keys: SureSightTestKeys,
    active_ring_link: RingLinkFixture,
    ring_device_api: tuple[str, RingDeviceState],
) -> None:
    """Selected cameras sync with stable refs while unmapped sensors stay out."""
    dsn = active_ring_link.dsn
    home_id = active_ring_link.home_id
    link_id = active_ring_link.link_id
    endpoint, state = ring_device_api
    now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    with connect(dsn) as connection:
        cameras = sync_devices(
            connection,
            link_id,
            _ring_client(suresight_test_keys, endpoint, link_id),
            frozenset({_CAMERA_ID}),
            now,
        )
        row = connection.execute(
            """
            SELECT id, short_ref, name, power_source, encryption_mode, is_online, last_seen_at
            FROM app.devices WHERE home_id = %s AND ring_device_id = %s
            """,
            (home_id, _CAMERA_ID),
        ).fetchone()
        sensor_count = connection.execute(
            "SELECT count(*) FROM app.devices WHERE home_id = %s AND ring_device_id = %s",
            (home_id, _SENSOR_ID),
        ).fetchone()

    assert len(cameras) == 1
    assert row is not None
    assert row[1:] == ("cam-1", "Front Door", "battery", "take", True, now)
    assert sensor_count == (0,)
    assert state.paths == [
        "/v1/devices?include=capabilities,status",
        f"/v1/devices/{_CAMERA_ID}/status",
        f"/v1/devices/{_CAMERA_ID}/configurations",
    ]


def test_sync_devices_rejects_unavailable_mapping_before_database_write(
    suresight_test_keys: SureSightTestKeys,
    active_ring_link: RingLinkFixture,
    ring_device_api: tuple[str, RingDeviceState],
) -> None:
    """A stale explicit camera selection fails closed without making detail calls."""
    dsn = active_ring_link.dsn
    home_id = active_ring_link.home_id
    link_id = active_ring_link.link_id
    endpoint, state = ring_device_api

    with connect(dsn) as connection, pytest.raises(SureSightError) as raised:
        sync_devices(
            connection,
            link_id,
            _ring_client(suresight_test_keys, endpoint, link_id),
            frozenset({"removed-camera"}),
            datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        )

    assert raised.value.code == "RING_DEVICE_NOT_AVAILABLE"
    assert state.paths == ["/v1/devices?include=capabilities,status"]
    with connect(dsn) as connection:
        count = connection.execute(
            "SELECT count(*) FROM app.devices WHERE home_id = %s",
            (home_id,),
        ).fetchone()
    assert count == (0,)


def test_sync_devices_defaults_missing_encryption_configuration_to_disabled(
    suresight_test_keys: SureSightTestKeys,
    active_ring_link: RingLinkFixture,
    ring_device_api: tuple[str, RingDeviceState],
) -> None:
    """A configuration without e2e_encryption syncs as a non-TAKE camera."""
    endpoint, state = ring_device_api
    state.omit_encryption_configuration = True

    with connect(active_ring_link.dsn) as connection:
        sync_devices(
            connection,
            active_ring_link.link_id,
            _ring_client(suresight_test_keys, endpoint, active_ring_link.link_id),
            frozenset({_CAMERA_ID}),
            datetime(2026, 12, 9, 12, 0, tzinfo=UTC),
        )
        row = connection.execute(
            "SELECT encryption_mode FROM app.devices WHERE home_id = %s AND ring_device_id = %s",
            (active_ring_link.home_id, _CAMERA_ID),
        ).fetchone()

    assert row == ("none",)
