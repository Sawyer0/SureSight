# pyright: reportPrivateUsage=false
"""Focused deterministic tests for camera access and media boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp import camera_check_tool
from services.mcp.camera_tool_access import (
    camera_access_error,
    consume_camera_check,
    media_delivery_access_error,
    media_get_access_error,
    notify_person_at_home,
)
from services.mcp.camera_tool_queries import CameraRecord
from services.mcp.media_get_tool import parse_media_timestamp

from suresight_core.authz.session_tokens import MemberAccessRole, SessionClaims
from suresight_core.jobs.ids import new_ulid
from suresight_core.vision.media_store import MediaStore
from suresight_core.vision.settings import VisionSettings


class FakeCursor:
    """Minimal database response used to assert deterministic consent gates."""

    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row
        self.sql = ""

    def execute(self, sql: str, _params: tuple[object, ...]) -> FakeCursor:
        self.sql = sql
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


class FakeS3:
    """Record uploads and return a deterministic delivery URL."""

    def __init__(self) -> None:
        self.put: dict[str, object] | None = None

    def put_object(self, **kwargs: object) -> dict[str, object]:
        self.put = kwargs
        return {}

    def generate_presigned_url(
        self,
        ClientMethod: str,
        *,
        Params: Mapping[str, str],
        ExpiresIn: int,
    ) -> str:
        assert ClientMethod == "get_object"
        return f"https://media.invalid/{Params['Key']}?ttl={ExpiresIn}"


def _claims(
    role: MemberAccessRole = "holder",
    can_look_in: bool = False,
    is_person_at_home: bool = False,
) -> SessionClaims:
    now = int(datetime.now(UTC).timestamp())
    return SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=now,
        exp=now + 120,
        user_id=uuid4(),
        member_id=uuid4(),
        home_id=uuid4(),
        role=role,
        is_person_at_home=is_person_at_home,
        can_look_in=can_look_in,
        channel="app",
    )


@pytest.mark.parametrize(
    "state", [(True, "active", True), (False, "active", True), (False, "active", False)]
)
def test_camera_access_applies_pause_and_consent(state: tuple[bool, str, bool]) -> None:
    connection = FakeCursor(state)
    result = camera_access_error(cast(Connection[tuple[object, ...]], connection), _claims())

    if state[0]:
        assert result == "LOOK_IN_PAUSED: the person at home paused camera access"
    elif not state[2]:
        assert result == "CONSENT_REQUIRED: the person at home must enable look-in"
    else:
        assert result is None
    assert "home.look_in_paused" in connection.sql


def test_stage4_task_1_2_camera_access_blocks_unpaid_home() -> None:
    """Stage 4 task 1.2: lapsed entitlement blocks live camera Bedrock work."""
    connection = FakeCursor((False, "lapsed", True))

    result = camera_access_error(cast(Connection[tuple[object, ...]], connection), _claims())

    assert result == "SUBSCRIPTION_INACTIVE: paid camera features require an active subscription"


def test_holder_camera_notice_does_not_depend_on_presence_flag() -> None:
    connection = FakeCursor(None)
    result = notify_person_at_home(
        cast(Connection[tuple[object, ...]], connection),
        _claims("holder", is_person_at_home=False),
        "unused-request-id",
        {},
        cast(Any, object()),
        datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert result == "not_required"
    assert connection.sql == ""


@pytest.mark.parametrize("role", ["manager", "circle_member"])
@pytest.mark.parametrize(
    "can_look_in,is_person_at_home", [(False, False), (True, False), (False, True)]
)
def test_camera_access_rejects_legacy_roles_before_query(
    role: MemberAccessRole, can_look_in: bool, is_person_at_home: bool
) -> None:
    connection = FakeCursor(None)
    result = camera_access_error(
        cast(Connection[tuple[object, ...]], connection),
        _claims(role, can_look_in, is_person_at_home),
    )
    assert result == "NOT_ALLOWED: only the account holder can use camera tools"
    assert connection.sql == ""


@pytest.mark.parametrize(
    ("role", "is_person_at_home", "can_look_in", "allowed"),
    [
        ("holder", False, False, True),
        ("holder", True, False, True),
        ("manager", False, False, False),
        ("manager", False, True, False),
        ("manager", True, False, False),
        ("circle_member", False, False, False),
        ("circle_member", False, True, False),
        ("circle_member", True, False, False),
    ],
)
def test_media_get_access_matches_registered_read_roles(
    role: MemberAccessRole,
    is_person_at_home: bool,
    can_look_in: bool,
    allowed: bool,
) -> None:
    result = media_get_access_error(_claims(role, can_look_in, is_person_at_home=is_person_at_home))
    if allowed:
        assert result is None
    else:
        assert result == "NOT_ALLOWED: only the account holder can request recorded camera media"


def test_media_get_rejects_system_agent() -> None:
    claims = _claims()
    system_claims = claims.model_copy(
        update={"role": "system_agent", "user_id": None, "member_id": None, "home_id": None}
    )

    assert media_get_access_error(system_claims) == (
        "NOT_ALLOWED: only the account holder can request recorded camera media"
    )


@pytest.mark.parametrize("role", ["manager", "circle_member"])
def test_media_delivery_rejects_legacy_roles_before_query(role: MemberAccessRole) -> None:
    claims = _claims(role, can_look_in=True)
    assert (
        media_delivery_access_error(
            cast(ConnectionPool[Connection[tuple[object, ...]]], None), claims, kind="snapshot"
        )
        == "NOT_ALLOWED: only the account holder can request recorded camera media"
    )


@pytest.mark.parametrize(("row", "allowed"), [((3,), True), (None, False)])
def test_camera_check_usage_counter_allows_only_returned_reservations(
    row: tuple[object, ...] | None, allowed: bool
) -> None:
    connection = FakeCursor(row)

    result = consume_camera_check(
        cast(Connection[tuple[object, ...]], connection),
        _claims(),
        datetime(2026, 1, 2, 3, 4, tzinfo=UTC),
    )

    assert result is allowed
    assert "app.usage_counters" in connection.sql
    assert "count < 3" in connection.sql


def test_media_store_only_delivers_allowlisted_media_type() -> None:
    client = FakeS3()
    store = MediaStore(client, "camera-deliveries")

    delivered = store.store_clip_for_delivery(uuid4(), b"clip")

    assert client.put is not None
    assert client.put["ContentType"] == "video/mp4"
    assert str(client.put["Key"]).endswith(".mp4")
    assert delivered.url.endswith("ttl=600")
    with pytest.raises(ValueError, match="content type and extension"):
        store.store_media_for_delivery(uuid4(), b"clip", content_type="image/jpeg", extension="mp4")


def test_media_timestamp_requires_timezone_and_rejects_future() -> None:
    assert parse_media_timestamp("2026-01-01T00:00:00Z", "at") == datetime(2026, 1, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="include a timezone"):
        parse_media_timestamp("2026-01-01T00:00:00", "at")
    future = (datetime.now(UTC).replace(year=datetime.now(UTC).year + 1)).isoformat()
    with pytest.raises(ValueError, match="cannot be in the future"):
        parse_media_timestamp(future, "at")


@pytest.mark.asyncio
async def test_camera_check_all_results_keep_camera_and_check_time_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 3.3: all-camera checks return independent camera/time records."""
    home_id = uuid4()
    now = datetime(2026, 12, 12, 10, 30, tzinfo=UTC)
    cameras = [
        CameraRecord(
            home_id,
            uuid4(),
            "cam-1",
            "Front door",
            "ring-1",
            "wired",
            "none",
            True,
            None,
            None,
        ),
        CameraRecord(
            home_id,
            uuid4(),
            "cam-2",
            "Back door",
            "ring-2",
            "wired",
            "none",
            True,
            None,
            None,
        ),
    ]

    async def check_one(*args: object) -> dict[str, object]:
        camera = cast(CameraRecord, args[1])
        return {"status": "CLEAR", "summary": f"Result for {camera.short_ref}"}

    def fake_vision(_settings: VisionSettings) -> object:
        return object()

    monkeypatch.setattr(camera_check_tool, "BedrockVision", fake_vision)
    monkeypatch.setattr(camera_check_tool, "_check_camera", check_one)
    results = await camera_check_tool._check_cameras(
        cast(Any, SimpleNamespace(vision_settings=object())),
        cameras,
        cast(Any, object()),
        None,
        now,
        "request-id",
        cast(Any, object()),
    )

    assert [result["device"] for result in results] == ["cam-1", "cam-2"]
    assert [result["name"] for result in results] == ["Front door", "Back door"]
    assert [result["checked_at"] for result in results] == [now.isoformat(), now.isoformat()]
    assert [result["summary"] for result in results] == [
        "Result for cam-1",
        "Result for cam-2",
    ]


@pytest.mark.parametrize(
    "question",
    [
        "Who is this person?",
        "Identify the visitor.",
        "What is their routine?",
        "Is the home occupied?",
        "Is this an intruder?",
        "Is there a security threat?",
        "Is this an emergency; call 911.",
    ],
)
def test_camera_check_rejects_nonidentifying_and_security_claims(question: str) -> None:
    """OpenSpec task 3.3: camera prompts reject identity, occupancy, and threat claims."""
    assert camera_check_tool._UNSAFE_QUESTION.search(question) is not None


def test_camera_check_keeps_visible_scene_question_available() -> None:
    """OpenSpec task 3.3: visible-scene questions remain available within the bounds."""
    assert camera_check_tool._UNSAFE_QUESTION.search("Is a bicycle visible by the door?") is None
