"""Camera MCP tool acceptance against the migrated Postgres schema."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import cv2
import httpx
import numpy as np
import pytest
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent
from psycopg import Connection, connect
from psycopg.conninfo import make_conninfo
from services.mcp.camera_check_tool import create_camera_check_tool
from services.mcp.camera_tool_runtime import CameraToolRuntime
from services.mcp.database import ToolDatabasePools
from services.mcp.media_get_tool import create_media_get_tool

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.authz.live_camera_access import live_camera_access_error
from suresight_core.authz.live_view_tokens import verify_live_view_ticket
from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.channels.delivery_types import Notification, ProviderReceipt
from suresight_core.db.live_camera_sessions import (
    active_live_camera_session,
    consume_live_camera_ticket,
    due_live_camera_sessions,
    live_camera_session_state,
    mark_live_camera_session_closed,
    record_live_camera_close_failure,
    record_live_camera_session,
)
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.live_session_transport import delete_ring_live_session
from suresight_core.vision.media_store import MediaStore
from suresight_core.vision.settings import VisionSettings


class FakeContext:
    def __init__(self, state: Mapping[str, object]) -> None:
        self.state = state

    async def get_state(self, key: str) -> object:
        return self.state.get(key)


@dataclass(frozen=True)
class CameraToolFixture:
    home_id: UUID
    member_id: UUID
    camera_ref: str
    database_url: str
    pools: ToolDatabasePools
    context: FakeContext
    claims: SessionClaims
    runtime: CameraToolRuntime
    s3: FakeS3
    notification_provider: FakeNotificationProvider
    frame_source: FakeFrameSource


class FakeFrameSource:
    def __init__(self, frame: bytes) -> None:
        self.frame = frame
        self.before_timestamp_result: Callable[[], None] | None = None

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes:
        assert device_id.startswith("ring-") and start < end
        return self.frame

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        return ()

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes:
        assert device_id.startswith("ring-") and timestamp_ms > 0
        if self.before_timestamp_result is not None:
            self.before_timestamp_result()
        return self.frame

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> None:
        return None

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        raise AssertionError("the recorded image fast path should be used")


class FakeS3:
    def __init__(self) -> None:
        self.objects: list[dict[str, object]] = []

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        self.objects.append(kwargs)
        return {}

    def generate_presigned_url(
        self,
        ClientMethod: str,
        *,
        Params: Mapping[str, str],
        ExpiresIn: int,
    ) -> str:
        assert ClientMethod == "get_object" and ExpiresIn == 600
        return f"https://suresight-media.s3.us-east-1.amazonaws.com/{Params['Key']}"


class FakeNotificationProvider:
    def __init__(self) -> None:
        self.notifications: list[Notification] = []

    def send(
        self,
        notification: Notification,
        connection: Connection[tuple[object, ...]],
    ) -> ProviderReceipt:
        self.notifications.append(notification)
        return ProviderReceipt("sent", "provider-message")

    def status(self, provider_message_id: str) -> ProviderReceipt:
        return ProviderReceipt("sent", provider_message_id)


@pytest.fixture
def camera_tool_fixture(
    camera_consented_home: tuple[UUID, UUID, UUID],
    suresight_test_keys: SureSightTestKeys,
) -> Iterator[CameraToolFixture]:
    home_id, _holder_user_id, resident_user_id = camera_consented_home
    database_url = DatabaseSettings.load().database_url
    device_id, ring_link_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    camera_ref = f"cam-{device_id.hex[:8]}"
    with connect(database_url, autocommit=True) as connection:
        resident = connection.execute(
            "SELECT id FROM app.members WHERE home_id = %s AND is_person_at_home IS TRUE",
            (home_id,),
        ).fetchone()
        assert resident is not None and isinstance(resident[0], UUID)
        member_id = resident[0]
        connection.execute(
            """INSERT INTO app.home_consents
               (home_id, member_id, purpose, accepted_at, channel, consent_text_version,
                actor_role, actor_is_person_at_home)
               VALUES (%s, %s, 'look_in', %s, 'app', 'camera-test-v1',
                       'circle_member', TRUE)""",
            (home_id, member_id, now),
        )
        connection.execute(
            "UPDATE app.homes SET media_photos_enabled = TRUE WHERE id = %s", (home_id,)
        )
        connection.execute(
            """INSERT INTO app.ring_links
               (id, home_id, ring_account_id, ring_location_id, status)
               VALUES (%s, %s, %s, %s, 'active')""",
            (
                ring_link_id,
                home_id,
                f"test-account-{ring_link_id}",
                f"test-location-{ring_link_id}",
            ),
        )
        connection.execute(
            """INSERT INTO app.devices
               (id, home_id, ring_device_id, short_ref, name, is_online)
               VALUES (%s, %s, %s, %s, 'MCP camera test', TRUE)""",
            (device_id, home_id, f"ring-{device_id}", camera_ref),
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
                f"test-location-{ring_link_id}",
                now,
                now,
            ),
        )

    read_dsn = make_conninfo(database_url, user="suresight_ro")
    write_dsn = make_conninfo(database_url, user="suresight_rw")
    pools = ToolDatabasePools(read_dsn, write_dsn)
    read_pool = pools.readonly
    current = int(now.timestamp())
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=current,
        exp=current + 120,
        user_id=resident_user_id,
        member_id=member_id,
        home_id=home_id,
        role="circle_member",
        is_person_at_home=True,
        can_look_in=False,
        channel="app",
        request_id=new_ulid(),
    )
    image = np.indices((160, 160)).sum(axis=0).astype(np.uint8) * 3
    ok, encoded = cv2.imencode(".jpg", cv2.cvtColor(image, cv2.COLOR_GRAY2BGR))
    assert ok
    source = FakeFrameSource(encoded.tobytes())
    s3 = FakeS3()
    notification_provider = FakeNotificationProvider()

    def frame_source_factory(
        pools: ToolDatabasePools,
        ring_link_id: UUID,
        request_id: str,
    ) -> FakeFrameSource:
        assert isinstance(ring_link_id, UUID) and request_id
        return source

    def media_store_factory(settings: VisionSettings) -> MediaStore:
        assert settings.media_retention_days == 30
        return MediaStore(s3, "test-camera-deliveries")

    runtime = CameraToolRuntime(
        vision_settings=VisionSettings(),
        ring_settings=None,
        app_origin="http://localhost:3000",
        live_view_signing_key=suresight_test_keys.raw("mcp-camera-live-view"),
        notification_providers={"push": notification_provider},
        frame_source_factory=frame_source_factory,
        media_store_factory=media_store_factory,
    )
    context = FakeContext(
        {
            "suresight_session_claims": claims,
            "suresight_database_pool": read_pool,
            "suresight_database_pools": pools,
        }
    )
    yield CameraToolFixture(
        home_id,
        member_id,
        camera_ref,
        database_url,
        pools,
        context,
        claims,
        runtime,
        s3,
        notification_provider,
        source,
    )
    pools.close()
    with connect(database_url, autocommit=True) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))


@pytest.mark.asyncio
async def test_camera_check_and_media_get_deliver_only_after_postgres_gates(
    camera_tool_fixture: CameraToolFixture,
) -> None:
    fixture = camera_tool_fixture
    home_id, member_id = fixture.home_id, fixture.member_id
    camera_ref, database_url = fixture.camera_ref, fixture.database_url
    context, runtime, s3 = fixture.context, fixture.runtime, fixture.s3
    notification_provider = fixture.notification_provider
    camera_check = cast(Callable[..., Awaitable[object]], create_camera_check_tool(runtime))
    media_get = cast(Callable[..., Awaitable[object]], create_media_get_tool(runtime))
    checked = await camera_check(device=camera_ref, context=context)
    recorded = await media_get(
        kind="snapshot",
        device=camera_ref,
        context=context,
        at="2026-01-01T00:00:00Z",
    )
    assert isinstance(checked, dict) and checked["status"] == "LIVE_VIEW_AVAILABLE"
    assert "live_view_url" in checked
    assert isinstance(checked["live_view_url"], str)
    live_url = checked["live_view_url"]
    snapshot_media_value = cast(Mapping[str, object], checked)["media_url"]
    assert isinstance(snapshot_media_value, str)
    snapshot_media = snapshot_media_value
    assert "snapshot" not in parse_qs(urlsplit(live_url).query)
    ticket = urlsplit(live_url).path.rsplit("/", maxsplit=1)[-1]
    assert runtime.live_view_signing_key is not None
    ticket_claims = verify_live_view_ticket(ticket, runtime.live_view_signing_key)
    assert ticket_claims.snapshot_url == snapshot_media
    assert ticket_claims.member_id == member_id
    assert ticket_claims.home_id == home_id
    assert ticket_claims.role == "circle_member"
    assert ticket_claims.is_person_at_home is True
    assert (
        notification_provider.notifications[0].body == "A home member started live camera viewing."
    )
    assert isinstance(recorded, dict) and recorded["status"] == "DELIVERED"
    assert len(s3.objects) == 2
    assert all(item["ContentType"] == "image/jpeg" for item in s3.objects)
    with connect(database_url, autocommit=True) as connection:
        connection.execute(
            "UPDATE app.devices SET encryption_mode = 'e2ee' WHERE home_id = %s", (home_id,)
        )
    encrypted_check = await camera_check(device=camera_ref, context=context)
    encrypted_media = await media_get(kind="snapshot", device=camera_ref, context=context)
    assert isinstance(encrypted_check, dict) and encrypted_check["status"] == "E2EE_METADATA_ONLY"
    assert isinstance(encrypted_media, dict) and encrypted_media["status"] == "E2EE_METADATA_ONLY"
    assert len(s3.objects) == 2
    with connect(database_url) as connection:
        connection.execute(
            "UPDATE app.devices SET encryption_mode = 'none' WHERE home_id = %s", (home_id,)
        )
        connection.execute(
            "UPDATE app.homes SET media_photos_enabled = FALSE WHERE id = %s", (home_id,)
        )
        connection.execute(
            "INSERT INTO app.emergencies (id, home_id, short_ref, reason) "
            "VALUES (%s, %s, %s, 'camera_dark_no_answer')",
            (uuid4(), home_id, f"emergency-{uuid4()}"),
        )
    emergency_media = await media_get(kind="snapshot", device=camera_ref, context=context)
    assert getattr(emergency_media, "is_error", False)
    with connect(database_url) as connection:
        counter = connection.execute(
            """SELECT count FROM app.usage_counters
               WHERE home_id = %s AND member_id = %s AND kind = 'camera_check'""",
            (home_id, member_id),
        ).fetchone()
    assert counter == (1,)
    manager_claims = fixture.claims.model_copy(
        update={"role": "manager", "can_look_in": False, "is_person_at_home": False}
    )
    denied_context = FakeContext({**context.state, "suresight_session_claims": manager_claims})
    denied_check = await camera_check(device=camera_ref, context=denied_context)

    system_claims = manager_claims.model_copy(update={"role": "system_agent"})
    media_context = FakeContext({**context.state, "suresight_session_claims": system_claims})
    denied_media = await media_get(kind="snapshot", device=camera_ref, context=media_context)
    assert getattr(denied_check, "is_error", False)
    assert getattr(denied_media, "is_error", False)
    assert len(s3.objects) == 2


@pytest.mark.parametrize("coverage_state", ["lapsed", "expired"])
@pytest.mark.asyncio
async def test_camera_actions_deny_lapsed_or_expired_ring_coverage(
    camera_tool_fixture: CameraToolFixture,
    coverage_state: str,
) -> None:
    fixture = camera_tool_fixture
    with connect(fixture.database_url, autocommit=True) as connection:
        if coverage_state == "lapsed":
            connection.execute(
                "UPDATE app.ring_device_coverage SET coverage_status = 'lapsed' WHERE home_id = %s",
                (fixture.home_id,),
            )
        else:
            connection.execute(
                "UPDATE app.ring_device_coverage SET refreshed_at = %s - INTERVAL '25 hours' "
                "WHERE home_id = %s",
                (datetime.now(UTC), fixture.home_id),
            )

    camera_check = cast(Callable[..., Awaitable[object]], create_camera_check_tool(fixture.runtime))
    media_get = cast(Callable[..., Awaitable[object]], create_media_get_tool(fixture.runtime))
    checked = await camera_check(device=fixture.camera_ref, context=fixture.context)
    snapshot = await media_get(
        kind="snapshot",
        device=fixture.camera_ref,
        context=fixture.context,
        at="2026-01-01T00:00:00Z",
    )

    assert getattr(checked, "is_error", False)
    assert getattr(snapshot, "is_error", False)
    assert fixture.s3.objects == []


@pytest.mark.parametrize(
    ("revoke_access", "expected_code"),
    [(False, "MEDIA_NOT_ALLOWED"), (True, "NOT_ALLOWED")],
)
@pytest.mark.asyncio
async def test_media_get_rechecks_access_and_sharing_after_retrieval(
    camera_tool_fixture: CameraToolFixture,
    revoke_access: bool,
    expected_code: str,
) -> None:
    fixture = camera_tool_fixture
    frame_source = fixture.frame_source
    frame_source.before_timestamp_result = lambda: _change_media_authorization(
        fixture.database_url, fixture.home_id, fixture.member_id, revoke_access=revoke_access
    )
    media_get = cast(Callable[..., Awaitable[object]], create_media_get_tool(fixture.runtime))

    result = await media_get(
        kind="snapshot",
        device=fixture.camera_ref,
        context=fixture.context,
        at="2026-01-01T00:00:00Z",
    )

    assert isinstance(result, ToolResult) and result.is_error
    assert expected_code in str(result.content)
    assert fixture.s3.objects == []


def _change_media_authorization(
    database_url: str, home_id: UUID, member_id: UUID, *, revoke_access: bool
) -> None:
    with connect(database_url, autocommit=True) as connection:
        if revoke_access:
            connection.execute(
                "UPDATE app.members SET is_person_at_home = FALSE WHERE id = %s", (member_id,)
            )
        else:
            connection.execute(
                "UPDATE app.homes SET media_photos_enabled = FALSE WHERE id = %s", (home_id,)
            )


@pytest.mark.asyncio
async def test_camera_check_does_not_consume_quota_for_metadata_or_broken_link(
    camera_tool_fixture: CameraToolFixture,
) -> None:
    fixture = camera_tool_fixture
    camera_check = cast(Callable[..., Awaitable[object]], create_camera_check_tool(fixture.runtime))
    with connect(fixture.database_url, autocommit=True) as connection:
        connection.execute(
            "UPDATE app.devices SET encryption_mode = 'take' WHERE home_id = %s",
            (fixture.home_id,),
        )

    take_result = await camera_check(device=fixture.camera_ref, context=fixture.context)
    assert isinstance(take_result, dict) and take_result["status"] == "TAKE_METADATA_ONLY"

    with connect(fixture.database_url, autocommit=True) as connection:
        connection.execute(
            "UPDATE app.devices SET encryption_mode = 'none', is_online = FALSE WHERE home_id = %s",
            (fixture.home_id,),
        )
    offline_result = await camera_check(device=fixture.camera_ref, context=fixture.context)
    assert isinstance(offline_result, dict) and offline_result["status"] == "DEVICE_OFFLINE"

    with connect(fixture.database_url, autocommit=True) as connection:
        connection.execute(
            "UPDATE app.devices SET is_online = TRUE WHERE home_id = %s", (fixture.home_id,)
        )
        connection.execute("DELETE FROM app.ring_links WHERE home_id = %s", (fixture.home_id,))
    link_result = await camera_check(device=fixture.camera_ref, context=fixture.context)
    assert isinstance(link_result, ToolResult) and link_result.is_error
    assert any(
        isinstance(item, TextContent) and item.text.startswith("RING_LINK_BROKEN:")
        for item in link_result.content
    )


@pytest.mark.asyncio
async def test_camera_check_keeps_snapshot_when_live_view_link_cannot_be_signed(
    camera_tool_fixture: CameraToolFixture,
) -> None:
    fixture = camera_tool_fixture
    runtime = replace(fixture.runtime, live_view_signing_key=None)
    camera_check = cast(Callable[..., Awaitable[object]], create_camera_check_tool(runtime))

    result = await camera_check(device=fixture.camera_ref, context=fixture.context)

    assert isinstance(result, dict) and result["status"] == "LIVE_VIEW_UNAVAILABLE"
    assert "media_url" in result
    assert isinstance(result["media_url"], str)
    assert "live_view_url" not in result
    with connect(fixture.database_url, autocommit=True) as connection:
        assert connection.execute(
            """SELECT count FROM app.usage_counters
               WHERE home_id = %s AND member_id = %s AND kind = 'camera_check'""",
            (fixture.home_id, fixture.member_id),
        ).fetchone() == (1,)


@pytest.mark.asyncio
@ring_behavior_suite(RingVerificationTag.ASSUMED)
async def test_live_camera_session_survives_restart_and_deletes_exact_location(
    camera_tool_fixture: CameraToolFixture,
) -> None:
    """Assumed: a persisted Ring WHEP session is deleted through its exact location URL."""
    fixture = camera_tool_fixture
    camera_check = cast(Callable[..., Awaitable[object]], create_camera_check_tool(fixture.runtime))
    result = await camera_check(device=fixture.camera_ref, context=fixture.context)
    assert isinstance(result, dict) and isinstance(result["live_view_url"], str)
    ticket = urlsplit(result["live_view_url"]).path.rsplit("/", maxsplit=1)[-1]
    signing_key = fixture.runtime.live_view_signing_key
    assert signing_key is not None
    claims = verify_live_view_ticket(ticket, signing_key)
    session_id = uuid4()
    opened_at = datetime.now(UTC)
    location_url = (
        "https://api.amazonvision.com/v1/devices/ring-camera/media/streaming/whep/sessions/"
        "session-1?location=us-east-1"
    )

    with connect(fixture.database_url, autocommit=True) as connection:
        stale_claims = claims.model_copy(update={"is_person_at_home": False})
        assert consume_live_camera_ticket(connection, stale_claims, opened_at) is None
        ring_ticket = consume_live_camera_ticket(connection, claims, opened_at)
        assert ring_ticket is not None and ring_ticket.ring_device_id.startswith("ring-")
        assert consume_live_camera_ticket(connection, claims, opened_at) is None
        assert record_live_camera_session(
            connection,
            claims.jti,
            session_id,
            ring_ticket.ring_link_id,
            location_url,
            opened_at,
            opened_at + timedelta(seconds=30),
        )
        active = active_live_camera_session(connection, session_id, claims.user_id)
        assert active is not None and active.ring_location_url == location_url
        assert live_camera_session_state(connection, session_id, claims.user_id) == (
            "active",
            active,
        )
        assert live_camera_session_state(connection, session_id, uuid4()) is None
    with connect(fixture.database_url, autocommit=True) as connection:
        recovered = due_live_camera_sessions(connection, opened_at + timedelta(seconds=31))
        assert recovered == (active,)

    deleted_urls: list[str] = []
    ring_settings = RingSettings.model_construct(
        app_name="SureSight",
        app_version="test",
        hardware_id=UUID("00000000-0000-4000-8000-000000000001"),
    )

    def ring_delete(request: httpx.Request) -> httpx.Response:
        deleted_urls.append(str(request.url))
        assert request.headers["authorization"] == "Bearer ring-token-test"
        assert request.headers["user-agent"] == "SureSight/test"
        assert request.headers["hardware_id"] == "00000000-0000-4000-8000-000000000001"
        return httpx.Response(503 if len(deleted_urls) == 1 else 204)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(ring_delete), follow_redirects=False
    ) as client:
        with pytest.raises(SureSightError, match="HTTP 503"):
            await delete_ring_live_session(
                client,
                active.ring_location_url,
                "ring-token-test",
                timeout_seconds=2,
                ring_settings=ring_settings,
            )
        failed_at = opened_at + timedelta(seconds=31)
        with connect(fixture.database_url, autocommit=True) as connection:
            assert record_live_camera_close_failure(connection, session_id, failed_at)
            assert due_live_camera_sessions(connection, failed_at) == ()
            recovered = due_live_camera_sessions(connection, failed_at + timedelta(seconds=2))
            assert recovered == (active,)
        await delete_ring_live_session(
            client,
            active.ring_location_url,
            "ring-token-test",
            timeout_seconds=2,
            ring_settings=ring_settings,
        )
    assert deleted_urls == [location_url, location_url]
    with connect(fixture.database_url, autocommit=True) as connection:
        assert mark_live_camera_session_closed(connection, session_id, datetime.now(UTC))
        assert active_live_camera_session(connection, session_id, claims.user_id) is None
        assert live_camera_session_state(connection, session_id, claims.user_id) == (
            "closed",
            None,
        )


def test_live_camera_access_rechecks_current_consent_and_pause(
    camera_tool_fixture: CameraToolFixture,
) -> None:
    fixture = camera_tool_fixture
    claims = fixture.claims
    assert claims.user_id is not None and claims.member_id is not None
    with connect(fixture.database_url, autocommit=True) as connection:
        assert (
            live_camera_access_error(
                connection,
                claims.user_id,
                claims.member_id,
                fixture.home_id,
                claims.role,
                claims.is_person_at_home,
                app_env="test",
                staging_override=False,
            )
            is None
        )
        connection.execute(
            "UPDATE app.homes SET subscription_status = 'canceled' WHERE id = %s",
            (fixture.home_id,),
        )
        assert (
            live_camera_access_error(
                connection,
                claims.user_id,
                claims.member_id,
                fixture.home_id,
                claims.role,
                claims.is_person_at_home,
                app_env="test",
                staging_override=False,
            )
            == "SUBSCRIPTION_INACTIVE"
        )
        connection.execute(
            "UPDATE app.homes SET subscription_status = 'active' WHERE id = %s",
            (fixture.home_id,),
        )
        connection.execute(
            "UPDATE app.homes SET look_in_paused = TRUE WHERE id = %s", (fixture.home_id,)
        )
        assert (
            live_camera_access_error(
                connection,
                claims.user_id,
                claims.member_id,
                fixture.home_id,
                claims.role,
                claims.is_person_at_home,
                app_env="test",
                staging_override=False,
            )
            == "LOOK_IN_PAUSED"
        )
        connection.execute(
            "UPDATE app.homes SET look_in_paused = FALSE WHERE id = %s", (fixture.home_id,)
        )
        connection.execute(
            "UPDATE app.home_consents SET revoked_at = now() WHERE home_id = %s",
            (fixture.home_id,),
        )
        assert (
            live_camera_access_error(
                connection,
                claims.user_id,
                claims.member_id,
                fixture.home_id,
                claims.role,
                claims.is_person_at_home,
                app_env="test",
                staging_override=False,
            )
            == "CONSENT_REQUIRED"
        )


@pytest.mark.asyncio
async def test_live_camera_ticket_returns_current_encryption_mode(
    camera_tool_fixture: CameraToolFixture,
) -> None:
    """Stage 4 live-camera access reads current device encryption at ticket use."""
    fixture = camera_tool_fixture
    camera_check = cast(Callable[..., Awaitable[object]], create_camera_check_tool(fixture.runtime))
    result = await camera_check(device=fixture.camera_ref, context=fixture.context)
    assert isinstance(result, dict) and isinstance(result["live_view_url"], str)
    signing_key = fixture.runtime.live_view_signing_key
    assert signing_key is not None
    ticket = urlsplit(result["live_view_url"]).path.rsplit("/", maxsplit=1)[-1]
    claims = verify_live_view_ticket(ticket, signing_key)
    with connect(fixture.database_url, autocommit=True) as connection:
        connection.execute(
            "UPDATE app.devices SET encryption_mode = 'e2ee' WHERE home_id = %s",
            (fixture.home_id,),
        )
        camera = consume_live_camera_ticket(connection, claims, datetime.now(UTC))
        assert camera is not None
        assert camera.encryption_mode == "e2ee"
