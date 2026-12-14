"""Account-holder camera dashboard and explicit live-ticket contracts."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from typing import cast
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import SecretStr
from services.api.routes.camera_dashboard import (
    camera_accept_view_endpoint,
    camera_dashboard_endpoint,
    camera_live_ticket_endpoint,
    camera_snapshot_endpoint,
)
from services.api.settings import Settings

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.authz.live_view_tokens import verify_live_view_ticket
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.capture_contracts import FrameSource
from suresight_core.vision.lens_check import LensOutcome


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
        self.updated_baseline: object | None = None

    def __enter__(self) -> FakeConnection:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def transaction(self) -> AbstractContextManager[None]:
        return nullcontext()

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
        if "SELECT member.role, home.subscription_status" in query:
            return Result(("holder", "active", True, True))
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
    return Settings.model_construct(
        _fields_set={"database_url", "app_alembic_head", *values},
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        **values,
    )


def test_dashboard_returns_fresh_signed_delivered_snapshot_and_current_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec pivot-ring-alexa-camera-health: view changes require confirmation."""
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
                0,
                False,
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
                0,
                False,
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
                0,
                False,
            ),
        ],
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    signer = FakeSigner()
    handler = camera_dashboard_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        Mock(return_value=signer),
    )

    result = handler(home_id, _request(user_id))

    assert result["cameras"][0] == {
        "deviceId": str(device_id),
        "name": "Front door",
        "status": "online",
        "online": True,
        "powerSource": "battery",
        "snapshotUrl": "https://camera-media.s3.us-east-1.amazonaws.com/snapshot?short-lived",
        "snapshotCapturedAt": cast(datetime, connection.rows[0][6]).isoformat(),
        "viewChanged": False,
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
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    handler = camera_dashboard_endpoint(_settings())

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), _request(uuid4()))

    assert error.value.status_code == 403


def test_dashboard_marks_camera_with_latest_moved_observation_for_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec pivot-ring-alexa-camera-health: view changes require confirmation."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = FakeConnection(
        home_id,
        member_id,
        [(device_id, "Front door", True, "battery", None, None, None, "CAMERA_MOVED", 1, False)],
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    result = camera_dashboard_endpoint(_settings())(home_id, _request(user_id))

    assert result["cameras"][0]["status"] == "online"
    assert result["cameras"][0]["viewChanged"] is False


def test_dashboard_confirms_moved_view_after_two_bad_observations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec pivot-ring-alexa-camera-health: view changes require confirmation."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = FakeConnection(
        home_id,
        member_id,
        [(device_id, "Front door", True, "battery", None, None, None, "CAMERA_MOVED", 2, False)],
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )

    result = camera_dashboard_endpoint(_settings())(home_id, _request(user_id))

    assert result["cameras"][0]["status"] == "needs_attention"
    assert result["cameras"][0]["viewChanged"] is True


def test_dashboard_shows_confirmed_darkness_as_needs_light(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec pivot-ring-alexa-camera-health: confirmed darkness is in current camera health."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = FakeConnection(
        home_id,
        member_id,
        [(device_id, "Front door", True, "battery", None, None, None, "clear", 0, True)],
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )

    result = camera_dashboard_endpoint(_settings())(home_id, _request(user_id))

    assert result["cameras"][0]["status"] == "needs_light"
    assert any("condition_alert_incidents" in query for query in connection.statements)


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
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    key = "K" * 32
    signer = FakeSigner()
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.boto3.client", Mock(return_value=signer)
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
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    handler = camera_live_ticket_endpoint(_settings(live_view_signing_key=SecretStr("K" * 32)))

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 503


class SnapshotSource:
    def __init__(self, result: tuple[bytes | None, int | None] | SureSightError) -> None:
        self.result = result

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        return None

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


def _snapshot_connection(
    home_id: UUID,
    member_id: UUID,
    *,
    camera: bool = True,
    needs_light: bool = False,
) -> FakeConnection:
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
            return Result(
                (
                    "Front door",
                    True,
                    "battery",
                    "ring-device-1",
                    "none",
                    uuid4(),
                    "clear",
                    0,
                    needs_light,
                )
            )
        if "SELECT member.role, home.subscription_status" in query:
            return Result(("holder", "active", True, True))
        if "UPDATE app.devices AS device" in query:
            return Result((uuid4(),))
        return Result()

    connection.execute = execute  # type: ignore[method-assign]
    return connection


@pytest.mark.parametrize("needs_light", [False, True])
@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_snapshot_refresh_delivers_unmodified_ring_bytes_and_actual_capture_time(
    monkeypatch: pytest.MonkeyPatch, needs_light: bool
) -> None:
    """Ring latest-image GET bytes and response capture time are delivered as-is."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _snapshot_connection(home_id, member_id, needs_light=needs_light)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        Mock(return_value="holder-ring-token"),
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.boto3.client", Mock(return_value=object())
    )
    ring_bytes = b"original Ring-stamped JPEG bytes"
    timestamp_ms = 1_797_192_000_000
    source = SnapshotSource((ring_bytes, timestamp_ms))
    store = SnapshotStore()
    created: list[tuple[RingSettings, UUID, str]] = []

    def source_factory(settings: RingSettings, link_id: UUID, token: str) -> FrameSource:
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
    assert (
        result["snapshotCapturedAt"] == datetime.fromtimestamp(timestamp_ms / 1000, UTC).isoformat()
    )
    assert result["status"] == ("needs_light" if needs_light else "online")
    assert result["viewChanged"] is False
    assert store.frames == [ring_bytes]
    assert created and created[0][2] == "holder-ring-token"
    assert any("ring_device_coverage" in query for query in connection.statements)


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_snapshot_refresh_denial_does_not_call_ring_or_s3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uncovered Ring cameras must fail before media or cloud storage access."""
    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _snapshot_connection(home_id, member_id, camera=False)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        Mock(side_effect=AssertionError("Ring token requested for an uncovered camera")),
    )
    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=Mock(
            side_effect=AssertionError("Ring source called for uncovered camera")
        ),
        media_store_factory=Mock(
            side_effect=AssertionError("S3 store called for uncovered camera")
        ),
    )

    with pytest.raises(HTTPException) as error:
        handler(home_id, device_id, _request(user_id))

    assert error.value.status_code == 404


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
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        Mock(side_effect=AssertionError("Ring token requested without holder authorization")),
    )
    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=Mock(
            side_effect=AssertionError("Ring source used without holder auth")
        ),
        media_store_factory=Mock(side_effect=AssertionError("S3 store used without holder auth")),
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
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token", Mock(return_value="token")
    )
    handler = camera_snapshot_endpoint(
        _settings(media_s3_bucket="camera-media", aws_region="us-east-1"),
        RingSettings.model_construct(),
        frame_source_factory=Mock(return_value=SnapshotSource(SureSightError(code, "upstream"))),
        media_store_factory=Mock(side_effect=AssertionError("No frame should be persisted")),
    )

    with pytest.raises(HTTPException) as error:
        handler(home_id, device_id, _request(user_id))

    assert error.value.status_code == status_code


def _new_view_connection(
    home_id: UUID,
    member_id: UUID,
    *,
    outcome: str = "CAMERA_MOVED",
    lens_strikes: int = 2,
) -> FakeConnection:
    connection = FakeConnection(home_id, member_id, [])

    def execute(query: str, params: object = None) -> Result:
        connection.statements.append(query)
        if "SELECT member.id FROM app.homes" in query:
            return Result((member_id,))
        if "SELECT is_person_at_home FROM app.members" in query:
            return Result((False,))
        if "SELECT device.is_online, device.power_source" in query:
            return Result(
                (True, "battery", "ring-device-1", "none", uuid4(), outcome, lens_strikes)
            )
        if "SELECT member.role, home.subscription_status" in query:
            return Result(("holder", "active", True, True))
        if "UPDATE app.devices AS device" in query:
            if not isinstance(params, tuple):
                raise AssertionError("baseline update arguments must be a tuple")
            connection.updated_baseline = params[0]
            return Result((uuid4(),))
        if "INSERT INTO app.camera_health_observations" in query:
            return Result((uuid4(),))
        if "UPDATE app.devices SET lens_strikes = 0" in query:
            return Result((0,))
        return Result()

    connection.execute = execute  # type: ignore[method-assign]
    return connection


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_accept_view_requires_explicit_holder_action_and_delivers_unstored_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """View changes require confirmation; camera checks protect captured frames.

    OpenSpec: pivot-ring-alexa-camera-health/specs/camera-health-monitoring/spec.md.
    """
    import base64
    from types import SimpleNamespace

    home_id, member_id, user_id, device_id = (uuid4() for _ in range(4))
    connection = _new_view_connection(home_id, member_id)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token", Mock(return_value="ring-token")
    )
    raw_frame = b"original Ring frame"
    masked_frame = b"masked in-memory analysis copy"
    masked: list[bytes] = []

    def mask_frame(frame: bytes) -> bytes:
        masked.append(frame)
        return masked_frame

    def analyze_frame(frame: bytes) -> SimpleNamespace:
        masked.append(frame)
        return SimpleNamespace(
            outcome=LensOutcome.CLEAR,
            baseline_signature=bytes([9]) * (64 * 64),
        )

    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.mask_ring_watermark_corners",
        mask_frame,
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.check_frame",
        analyze_frame,
    )
    frame_time = datetime.now(UTC)
    source = SnapshotSource((raw_frame, int(frame_time.timestamp() * 1000)))
    handler = camera_accept_view_endpoint(
        _settings(app_env="test"),
        RingSettings.model_construct(),
        frame_source_factory=Mock(return_value=source),
    )

    response = handler(home_id, device_id, _request(user_id))

    assert response.status_code == 200
    assert response.media_type == "image/jpeg"
    assert response.headers["cache-control"] == "no-store"
    assert response.body == raw_frame
    assert response.headers["x-suresight-captured-at"]
    assert masked == [raw_frame, masked_frame]
    assert connection.updated_baseline is not None
    stored = connection.updated_baseline.obj  # type: ignore[attr-defined]
    assert stored == {
        "encoding": "base64-gray-signature-v1",
        "value": base64.b64encode(bytes([9]) * (64 * 64)).decode("ascii"),
    }
    assert any(
        "INSERT INTO app.camera_health_observations" in query for query in connection.statements
    )
    assert not any("last_delivered_snapshot" in query for query in connection.statements)
    assert not any(
        "media" in query.lower() or "s3" in query.lower() for query in connection.statements
    )


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_accept_view_denies_non_holder_before_ring_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-holder cannot start a capture or update the camera baseline."""
    connection = _new_view_connection(uuid4(), uuid4())

    def denied(query: str, params: object = None) -> Result:
        connection.statements.append(query)
        return Result(None)

    connection.execute = denied  # type: ignore[method-assign]
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        Mock(side_effect=AssertionError("Ring credentials must not load for a non-holder")),
    )
    handler = camera_accept_view_endpoint(
        _settings(),
        RingSettings.model_construct(),
        frame_source_factory=Mock(
            side_effect=AssertionError("Ring capture must not run for a non-holder")
        ),
    )

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 403
    assert connection.updated_baseline is None


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_accept_view_is_only_available_for_a_reported_moved_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The explicit acceptance action is rejected when no moved view is current."""
    connection = _new_view_connection(uuid4(), uuid4(), outcome="clear")
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        Mock(side_effect=AssertionError("Ring credentials must not load without a moved view")),
    )
    handler = camera_accept_view_endpoint(
        _settings(),
        RingSettings.model_construct(),
        frame_source_factory=Mock(
            side_effect=AssertionError("Ring capture must not run without a moved view")
        ),
    )

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 409
    assert connection.updated_baseline is None


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_accept_view_waits_for_confirming_bad_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec pivot-ring-alexa-camera-health: holder confirms a changed view after check two."""
    connection = _new_view_connection(uuid4(), uuid4(), lens_strikes=1)
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token",
        Mock(side_effect=AssertionError("Ring credentials must not load before confirmation")),
    )
    handler = camera_accept_view_endpoint(
        _settings(),
        RingSettings.model_construct(),
        frame_source_factory=Mock(side_effect=AssertionError("Capture must wait for confirmation")),
    )

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 409
    assert connection.updated_baseline is None


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_accept_view_rejects_unclear_frame_without_updating_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unclear current view cannot replace the camera baseline."""
    from types import SimpleNamespace

    connection = _new_view_connection(uuid4(), uuid4())
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token", Mock(return_value="ring-token")
    )

    def preserve_frame(frame: bytes) -> bytes:
        return frame

    def unclear_frame(_frame: bytes) -> SimpleNamespace:
        return SimpleNamespace(
            outcome=LensOutcome.CAMERA_CANT_SEE,
            baseline_signature=bytes([9]) * (64 * 64),
        )

    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.mask_ring_watermark_corners", preserve_frame
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.check_frame",
        unclear_frame,
    )
    frame_time = datetime.now(UTC)
    source = SnapshotSource((b"dark frame", int(frame_time.timestamp() * 1000)))
    handler = camera_accept_view_endpoint(
        _settings(app_env="test"),
        RingSettings.model_construct(),
        frame_source_factory=Mock(return_value=source),
    )

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 409
    assert connection.updated_baseline is None


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_accept_view_rejects_stale_frame_without_updating_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A frame outside the current five-minute window cannot replace the baseline."""
    connection = _new_view_connection(uuid4(), uuid4())
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.connect", Mock(return_value=connection)
    )
    monkeypatch.setattr(
        "services.api.routes.camera_dashboard.get_ring_token", Mock(return_value="ring-token")
    )
    old_timestamp = int((datetime.now(UTC) - timedelta(minutes=6)).timestamp() * 1000)
    source = SnapshotSource((b"stale frame", old_timestamp))
    handler = camera_accept_view_endpoint(
        _settings(app_env="test"),
        RingSettings.model_construct(),
        frame_source_factory=Mock(return_value=source),
    )

    with pytest.raises(HTTPException) as error:
        handler(uuid4(), uuid4(), _request(uuid4()))

    assert error.value.status_code == 503
    assert connection.updated_baseline is None
