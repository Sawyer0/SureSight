"""Account-holder camera dashboard and explicit live-ticket contracts."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import SecretStr
from services.api.routes.camera_dashboard import (
    camera_dashboard_endpoint,
    camera_live_ticket_endpoint,
    camera_snapshot_endpoint,
)
from services.api.settings import Settings

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.authz.live_view_tokens import verify_live_view_ticket
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.settings import RingSettings


class Result:
    def __init__(
        self, row: tuple[object, ...] | None = None, rows: list[tuple[object, ...]] | None = None
    ) -> None:
        self.row = row
        self.rows = rows or []

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class FakeConnection:
    def __init__(self, home_id: UUID, member_id: UUID, rows: list[tuple[object, ...]]) -> None:
        self.home_id = home_id
        self.member_id = member_id
        self.rows = rows
        self.statements: list[str] = []
        self.live_camera: tuple[object, ...] = ("Front door", True, None, None, None)

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, query: str, params: object = None) -> Result:
        self.statements.append(query)
        if "SELECT member.id FROM app.homes" in query:
            return Result((self.member_id,))
        if "SELECT device.id, device.name" in query:
            return Result(rows=self.rows)
        if "SELECT is_person_at_home FROM app.members" in query:
            return Result((False,))
        if "SELECT device.name, device.is_online" in query:
            return Result(self.live_camera)
        if "SELECT member.role, member.can_look_in" in query:
            return Result(("holder", False, False, "active", True, True))
        return Result()


class FakeSigner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, str], int]] = []

    def generate_presigned_url(
        self,
        ClientMethod: str,
        *,
        Params: Mapping[str, str],
        ExpiresIn: int,
    ) -> str:
        self.calls.append((ClientMethod, Params, ExpiresIn))
        return "https://camera-media.s3.us-east-1.amazonaws.com/snapshot?short-lived"


def _request(user_id: UUID) -> Request:
    return Request({"type": "http", "state": {"user_id": user_id}})


def _settings(**values: object) -> Settings:
    return Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        **values,
    )


def test_dashboard_returns_fresh_signed_delivered_snapshot_and_current_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = FakeConnection(
        home_id,
        member_id,
        [
            (
                device_id,
                "Front door",
                True,
                "battery",
                f"homes/{home_id}/camera-deliveries/latest.jpg",
                datetime.now(UTC) - timedelta(minutes=2),
                datetime.now(UTC) - timedelta(minutes=3),
                "clear",
            ),
            (
                uuid4(),
                "Back door",
                True,
                "wired",
                None,
                None,
                None,
                None,
            ),
            (
                uuid4(),
                "Side door",
                True,
                "wired",
                f"homes/{home_id}/camera-deliveries/unknown-time.jpg",
                datetime.now(UTC) - timedelta(minutes=1),
                None,
                None,
            ),
        ],
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    signer = FakeSigner()
    handler = camera_dashboard_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        lambda region: signer,
    )

    result = handler(home_id, _request(user_id))

    assert result["cameras"][0] == {
        "deviceId": str(device_id),
        "name": "Front door",
        "status": "online",
        "online": True,
        "powerSource": "battery",
        "snapshotUrl": "https://camera-media.s3.us-east-1.amazonaws.com/snapshot?short-lived",
        "snapshotCapturedAt": connection.rows[0][6].isoformat(),
    }
    assert result["cameras"][1]["snapshotUrl"] is None
    assert result["cameras"][2]["snapshotUrl"] == (
        "https://camera-media.s3.us-east-1.amazonaws.com/snapshot?short-lived"
    )
    assert result["cameras"][2]["snapshotCapturedAt"] is None
    assert signer.calls == [
        (
            "get_object",
            {"Bucket": "camera-media", "Key": connection.rows[0][4]},
            600,
        ),
        (
            "get_object",
            {"Bucket": "camera-media", "Key": connection.rows[2][4]},
            600,
        ),
    ]
    assert "ring_device_coverage" in connection.statements[-1]


def test_dashboard_rejects_non_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = FakeConnection(uuid4(), uuid4(), [])

    def denied_execute(query: str, params: object = None) -> Result:
        return Result(None)

    connection.execute = denied_execute  # type: ignore[method-assign]
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    handler = camera_dashboard_endpoint(_settings())

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), _request(uuid4()))

    assert error.value.status_code == 403


def test_live_ticket_is_holder_bound_and_requires_current_coverage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = FakeConnection(home_id, member_id, [])
    connection.live_camera = (
        "Front door",
        True,
        f"homes/{home_id}/camera-deliveries/latest.jpg",
        datetime.now(UTC) - timedelta(minutes=1),
        None,
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    key = "K" * 32
    signer = FakeSigner()
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.boto3.client", lambda *args, **kwargs: signer
    )
    handler = camera_live_ticket_endpoint(
        _settings(
            live_view_signing_key=SecretStr(key),
            app_env="test",
            media_s3_bucket="camera-media",
            aws_region="us-east-1",
        )
    )

    result = handler(home_id, device_id, _request(user_id))
    claims = verify_live_view_ticket(result["ticket"], key.encode())

    assert claims.user_id == user_id
    assert claims.member_id == member_id
    assert claims.home_id == home_id
    assert claims.camera_id == device_id
    assert claims.role == "holder"
    assert claims.snapshot_url == (
        "https://camera-media.s3.us-east-1.amazonaws.com/snapshot?short-lived"
    )
    assert any("ring_device_coverage" in query for query in connection.statements)
    assert any("INSERT INTO app.live_camera_sessions" in query for query in connection.statements)


def test_live_ticket_reports_offline_camera_as_http_503(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = FakeConnection(uuid4(), uuid4(), [])

    def offline_execute(query: str, params: object = None) -> Result:
        connection.statements.append(query)
        if "SELECT member.id FROM app.homes" in query:
            return Result((connection.member_id,))
        if "SELECT is_person_at_home FROM app.members" in query:
            return Result((False,))
        if "SELECT device.name, device.is_online" in query:
            return Result(("Front door", False, None, None, None))
        return Result()

    connection.execute = offline_execute  # type: ignore[method-assign]
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    handler = camera_live_ticket_endpoint(_settings(live_view_signing_key=SecretStr("K" * 32)))

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 503


class SnapshotSource:
    def __init__(self, result: tuple[bytes | None, int | None] | SureSightError) -> None:
        self.result = result

    async def latest_in_range_with_timestamp(
        self, device_id: str, start: datetime, end: datetime
    ) -> tuple[bytes | None, int | None]:
        if isinstance(self.result, SureSightError):
            raise self.result
        return self.result

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        return ()

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None:
        return None

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None:
        return None

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        return ()


class SnapshotStore:
    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def store_for_delivery(self, home_id: UUID, frame: bytes) -> object:
        from types import SimpleNamespace

        self.frames.append(frame)
        return SimpleNamespace(
            object_key=f"homes/{home_id}/camera-deliveries/latest.jpg",
            url="https://camera-media.s3.us-east-1.amazonaws.com/latest?short-lived",
        )


def _snapshot_connection(home_id: UUID, member_id: UUID, *, camera: bool = True) -> FakeConnection:
    connection = FakeConnection(home_id, member_id, [])

    def execute(query: str, params: object = None) -> Result:
        connection.statements.append(query)
        if "SELECT member.id FROM app.homes" in query:
            return Result((member_id,))
        if "SELECT is_person_at_home FROM app.members" in query:
            return Result((False,))
        if "SELECT device.name, device.is_online, device.power_source" in query:
            if not camera:
                return Result(None)
            return Result(("Front door", True, "battery", "ring-device-1", "none", uuid4()))
        if "SELECT member.role, member.can_look_in" in query:
            return Result(("holder", False, False, "active", True, True))
        if "UPDATE app.devices AS device" in query:
            return Result((uuid4(),))
        return Result()

    connection.execute = execute  # type: ignore[method-assign]
    return connection


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_snapshot_refresh_delivers_unmodified_ring_bytes_and_actual_capture_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ring latest-image GET bytes and response capture time are delivered as-is."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _snapshot_connection(home_id, member_id)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token", lambda *args: "holder-ring-token"
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.boto3.client", lambda *args, **kwargs: object()
    )
    ring_bytes = b"original Ring-stamped JPEG bytes"
    timestamp_ms = 1_797_192_000_000
    source = SnapshotSource((ring_bytes, timestamp_ms))
    store = SnapshotStore()
    created: list[tuple[RingSettings, UUID, str]] = []

    def source_factory(settings: RingSettings, link_id: UUID, token: str) -> SnapshotSource:
        created.append((settings, link_id, token))
        return source

    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=source_factory,
        media_store_factory=lambda client: store,  # type: ignore[arg-type]
    )

    result = handler(home_id, device_id, _request(user_id))

    assert result["snapshotUrl"] == (
        "https://camera-media.s3.us-east-1.amazonaws.com/latest?short-lived"
    )
    assert result["snapshotCapturedAt"] == datetime.fromtimestamp(
        timestamp_ms / 1000, UTC
    ).isoformat()
    assert store.frames == [ring_bytes]
    assert created and created[0][2] == "holder-ring-token"
    assert any("ring_device_coverage" in query for query in connection.statements)


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_snapshot_refresh_denial_does_not_call_ring_or_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uncovered Ring cameras must fail before media or cloud storage access."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _snapshot_connection(home_id, member_id, camera=False)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    ring_calls: list[str] = []
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        lambda *args: ring_calls.append("called") or "token",
    )
    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=lambda *args: pytest.fail("Ring source called for uncovered camera"),
        media_store_factory=lambda client: pytest.fail("S3 store called for uncovered camera"),
    )

    with pytest.raises(HTTPException) as error:
        handler(home_id, device_id, _request(user_id))

    assert error.value.status_code == 404
    assert ring_calls == []


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_snapshot_refresh_rejects_non_holder_before_ring_or_s3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the verified account holder may request a delivered Ring snapshot."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _snapshot_connection(home_id, member_id)

    def denied_execute(query: str, params: object = None) -> Result:
        connection.statements.append(query)
        return Result(None)

    connection.execute = denied_execute  # type: ignore[method-assign]
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        lambda *args: pytest.fail("Ring token requested without holder authorization"),
    )
    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=lambda *args: pytest.fail("Ring source used without holder auth"),
        media_store_factory=lambda client: pytest.fail("S3 store used without holder auth"),
    )

    with pytest.raises(HTTPException) as error:
        handler(home_id, device_id, _request(user_id))

    assert error.value.status_code == 403


@pytest.mark.parametrize(
    ("code", "status_code"),
    [("DEVICE_OFFLINE", 503), ("LIVE_TRANSPORT_UNVERIFIED", 409), ("RING_UNAVAILABLE", 502)],
)
@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_snapshot_refresh_differentiates_offline_from_unavailable_media(
    monkeypatch: pytest.MonkeyPatch, code: str, status_code: int
) -> None:
    """Ring offline state is distinct from unavailable snapshot media or service."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _snapshot_connection(home_id, member_id)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", lambda *args, **kwargs: connection
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token", lambda *args: "token"
    )
    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=lambda *args: SnapshotSource(SureSightError(code, "upstream")),
        media_store_factory=lambda client: pytest.fail("No frame should be persisted"),
    )

    with pytest.raises(HTTPException) as error:
        handler(home_id, device_id, _request(user_id))

    assert error.value.status_code == status_code
