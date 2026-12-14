"""Authenticated browser-to-Ring WHEP endpoint behavior."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import NoReturn
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from pydantic import SecretStr
from services.api.routes import live_camera_start
from services.api.routes.live_camera import register_live_camera_start_route
from services.api.settings import Settings
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response as StarletteResponse

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.authz.live_view_tokens import LiveViewClaims, mint_live_view_ticket
from suresight_core.db.live_camera_sessions import LiveCameraTicket
from suresight_core.ring.device_discovery import DiscoveredCamera
from suresight_core.ring.settings import RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)

_LOCATION = (
    "https://api.amazonvision.com/v1/devices/ring-camera/media/streaming/"
    "whep/sessions/session-id?location=exact-query"
)
_OFFER = (
    "v=0\r\n"
    "o=- 1 1 IN IP4 127.0.0.1\r\n"
    "s=-\r\n"
    "t=0 0\r\n"
    "m=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
    "a=recvonly\r\n"
)


async def run_inline[**P, R](func: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run synchronous database fakes inline without worker threads."""
    return func(*args, **kwargs)


def _api(
    user_id: UUID, handler: Callable[[httpx.Request], httpx.Response], signing_key: str
) -> FastAPI:
    """Build a tiny authenticated API surface with a fake Ring transport."""
    settings = Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        live_view_signing_key=SecretStr(signing_key),
    )
    ring_settings = RingSettings.model_construct(
        api_base_url="https://api.amazonvision.com",
        app_name="SureSight",
        app_version="test",
        hardware_id=UUID("00000000-0000-4000-8000-000000000001"),
    )
    app = FastAPI()
    register_live_camera_start_route(app, settings, ring_settings)
    app.state.ring_http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    class AuthMiddleware(BaseHTTPMiddleware):
        """Supply a known verified identity to the request under test."""

        async def dispatch(
            self, request: Request, call_next: RequestResponseEndpoint
        ) -> StarletteResponse:
            request.state.user_id = user_id
            return await call_next(request)

    app.add_middleware(AuthMiddleware)

    return app


def _ticket(user_id: UUID, camera_id: UUID, signing_key: str) -> str:
    token, _ = mint_live_view_ticket(
        signing_key=signing_key.encode("ascii"),
        user_id=user_id,
        member_id=uuid4(),
        home_id=uuid4(),
        camera_id=camera_id,
        role="holder",
        is_person_at_home=False,
        now=int(datetime.now(UTC).timestamp()),
    )
    return token


@pytest.mark.parametrize(("power_source", "expected_cap"), [("battery", 30), ("wired", 60)])
@pytest.mark.asyncio
async def test_start_proxies_video_offer_and_keeps_ring_location_server_side(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
    power_source: str,
    expected_cap: int,
) -> None:
    """Proxy video offers to Ring while keeping its session location server-side."""
    user_id, camera_id, link_id = uuid4(), uuid4(), uuid4()
    ticket = _ticket(user_id, camera_id, suresight_test_keys.text("api-live-camera"))
    stored_locations: list[str] = []
    deleted_locations: list[str] = []

    def ring(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            deleted_locations.append(str(request.url))
            assert request.headers["user-agent"] == "SureSight/test"
            assert request.headers["hardware_id"] == "00000000-0000-4000-8000-000000000001"
            return httpx.Response(204)
        assert request.method == "POST"
        assert "/v1/devices/ring-camera/media/streaming/whep/sessions" in str(request.url)
        assert request.headers["authorization"] == "Bearer ring-secret-test"
        assert request.headers["content-type"] == "application/sdp"
        assert request.headers["accept"] == "application/sdp"
        assert request.headers["user-agent"] == "SureSight/test"
        assert request.headers["hardware_id"] == "00000000-0000-4000-8000-000000000001"
        assert request.content == _OFFER.encode()
        return httpx.Response(
            201,
            headers={"content-type": "application/sdp", "location": _LOCATION},
            content=b"v=0\r\ns=-\r\nt=0 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
        )

    camera = LiveCameraTicket(link_id, "stored-camera-id", power_source, "none")
    discovered = DiscoveredCamera(
        ring_device_id="ring-camera",
        location_id="location",
        name="Camera",
        power_source=power_source,
        is_online=True,
        is_take=False,
    )
    monkeypatch.setattr(live_camera_start, "run_in_threadpool", run_inline)

    def consume_ticket(_: Settings, __: LiveViewClaims, ___: datetime) -> LiveCameraTicket:
        return camera

    def discover_camera(
        _: Settings, __: RingSettings, ___: UUID, device_id: str
    ) -> DiscoveredCamera:
        assert device_id == "stored-camera-id"
        return discovered

    def access_token(_: Settings, __: RingSettings, ___: UUID) -> str:
        return "ring-secret-test"

    def record_session(
        _: Settings,
        __: str,
        ___: UUID,
        ____: UUID,
        location: str,
        _____: datetime,
        ______: datetime,
    ) -> bool:
        stored_locations.append(location)
        return True

    monkeypatch.setattr(live_camera_start, "consume_ticket", consume_ticket)
    monkeypatch.setattr(live_camera_start, "discover_selected_camera", discover_camera)
    monkeypatch.setattr(live_camera_start, "access_token", access_token)
    monkeypatch.setattr(live_camera_start, "record_session", record_session)
    app = _api(user_id, ring, suresight_test_keys.text("api-live-camera"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.post(
            f"/v1/live/{camera_id}/sessions",
            content=_OFFER,
            headers={
                "Content-Type": "application/sdp",
                "X-SureSight-Live-View-Ticket": ticket,
            },
        )
    await app.state.ring_http_client.aclose()
    assert response.status_code == 200
    result = response.json()
    assert UUID(result["session_id"])
    assert result["answer_sdp"].endswith("m=video 9 UDP/TLS/RTP/SAVPF 96\r\n")
    assert result["expires_in_seconds"] == expected_cap
    assert _LOCATION not in response.text
    assert "ring-secret-test" not in response.text
    assert stored_locations == [_LOCATION]
    assert deleted_locations == []


@pytest.mark.asyncio
async def test_start_rejects_audio_before_consuming_ticket_or_contacting_ring(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Reject audio offers before consuming a ticket or contacting Ring."""
    user_id, camera_id = uuid4(), uuid4()
    calls: list[str] = []

    def ring(_: httpx.Request) -> httpx.Response:
        calls.append("ring")
        return httpx.Response(500)

    def consume_ticket(_: Settings, __: LiveViewClaims, ___: datetime) -> None:
        calls.append("consume")

    monkeypatch.setattr(live_camera_start, "consume_ticket", consume_ticket)
    monkeypatch.setattr(live_camera_start, "run_in_threadpool", run_inline)
    app = _api(user_id, ring, suresight_test_keys.text("api-live-camera"))
    audio_offer = _OFFER.replace("m=video", "m=audio")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.post(
            f"/v1/live/{camera_id}/sessions",
            content=audio_offer,
            headers={
                "Content-Type": "application/sdp",
                "X-SureSight-Live-View-Ticket": _ticket(
                    user_id, camera_id, suresight_test_keys.text("api-live-camera")
                ),
            },
        )
    await app.state.ring_http_client.aclose()
    assert response.status_code == 422
    assert calls == []


@pytest.mark.asyncio
async def test_ring_503_is_returned_as_camera_offline(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Assumed: Ring HTTP 503 means the selected camera is offline."""
    user_id, camera_id, link_id = uuid4(), uuid4(), uuid4()

    def ring(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    def consume(_: object, __: object, ___: object) -> LiveCameraTicket:
        return LiveCameraTicket(link_id, "stored-camera-id", "battery", "none")

    def discover(*_args: object) -> DiscoveredCamera:
        return DiscoveredCamera(
            ring_device_id="ring-camera",
            location_id="location",
            name="Camera",
            power_source="battery",
            is_online=True,
            is_take=False,
        )

    def token(*_args: object) -> str:
        return "ring-secret-test"

    def fail(*_args: object) -> None:
        return None

    monkeypatch.setattr(live_camera_start, "run_in_threadpool", run_inline)
    monkeypatch.setattr(live_camera_start, "consume_ticket", consume)
    monkeypatch.setattr(live_camera_start, "discover_selected_camera", discover)
    monkeypatch.setattr(live_camera_start, "access_token", token)
    monkeypatch.setattr(live_camera_start, "fail_ticket", fail)
    app = _api(user_id, ring, suresight_test_keys.text("api-live-camera"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.post(
            f"/v1/live/{camera_id}/sessions",
            content=_OFFER,
            headers={
                "Content-Type": "application/sdp",
                "X-SureSight-Live-View-Ticket": _ticket(
                    user_id, camera_id, suresight_test_keys.text("api-live-camera")
                ),
            },
        )
    await app.state.ring_http_client.aclose()

    assert response.status_code == 503
    assert response.json()["detail"] == "This camera is offline"


@pytest.mark.asyncio
async def test_start_rejects_ticket_bound_to_another_signed_in_user(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Reject a live view ticket issued to another authenticated user."""
    user_id, other_user_id, camera_id = uuid4(), uuid4(), uuid4()

    def ring_must_not_be_contacted(_: httpx.Request) -> NoReturn:
        pytest.fail("Ring must not be contacted")

    app = _api(user_id, ring_must_not_be_contacted, suresight_test_keys.text("api-live-camera"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.post(
            f"/v1/live/{camera_id}/sessions",
            content=_OFFER,
            headers={
                "Content-Type": "application/sdp",
                "X-SureSight-Live-View-Ticket": _ticket(
                    other_user_id, camera_id, suresight_test_keys.text("api-live-camera")
                ),
            },
        )
    await app.state.ring_http_client.aclose()
    assert response.status_code == 403


@pytest.mark.parametrize("encryption_mode", ["take", "e2ee"])
@pytest.mark.asyncio
async def test_start_rejects_locally_encrypted_camera_before_ring_session(
    monkeypatch: pytest.MonkeyPatch,
    encryption_mode: str,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Stage 4 live-camera access rechecks local encryption after ticket minting."""
    user_id, camera_id = uuid4(), uuid4()
    events: list[str] = []

    def ring_must_not_be_contacted(_: httpx.Request) -> NoReturn:
        pytest.fail("Ring must not be contacted for a locally encrypted camera")

    def consume_ticket(_: Settings, __: LiveViewClaims, ___: datetime) -> LiveCameraTicket:
        events.append("consume")
        return LiveCameraTicket(uuid4(), "stored-camera-id", "wired", encryption_mode)

    def fail_ticket(_: Settings, __: str) -> None:
        events.append("fail")

    monkeypatch.setattr(live_camera_start, "consume_ticket", consume_ticket)
    monkeypatch.setattr(live_camera_start, "fail_ticket", fail_ticket)
    monkeypatch.setattr(live_camera_start, "run_in_threadpool", run_inline)
    app = _api(user_id, ring_must_not_be_contacted, suresight_test_keys.text("api-live-camera"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.post(
            f"/v1/live/{camera_id}/sessions",
            content=_OFFER,
            headers={
                "Content-Type": "application/sdp",
                "X-SureSight-Live-View-Ticket": _ticket(
                    user_id, camera_id, suresight_test_keys.text("api-live-camera")
                ),
            },
        )
    await app.state.ring_http_client.aclose()
    assert response.status_code == 503
    assert events == ["consume", "fail"]


@pytest.mark.asyncio
async def test_ring_whep_503_is_reported_as_camera_offline(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Preserve Ring's offline response as a service-unavailable camera state."""
    user_id, camera_id, link_id = uuid4(), uuid4(), uuid4()
    events: list[str] = []

    def ring(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return httpx.Response(503)

    def consume_ticket(_: Settings, __: LiveViewClaims, ___: datetime) -> LiveCameraTicket:
        return LiveCameraTicket(link_id, "stored-camera-id", "battery", "none")

    def discover_camera(
        _: Settings, __: RingSettings, ___: UUID, device_id: str
    ) -> DiscoveredCamera:
        return DiscoveredCamera(
            ring_device_id="ring-camera",
            location_id="location",
            name="Camera",
            power_source="battery",
            is_online=True,
            is_take=False,
        )

    def fail_ticket(_: Settings, __: str) -> None:
        events.append("failed")

    monkeypatch.setattr(live_camera_start, "run_in_threadpool", run_inline)
    monkeypatch.setattr(live_camera_start, "consume_ticket", consume_ticket)
    monkeypatch.setattr(live_camera_start, "discover_selected_camera", discover_camera)

    def token(*_args: object) -> str:
        return "ring-secret-test"

    monkeypatch.setattr(live_camera_start, "access_token", token)
    monkeypatch.setattr(live_camera_start, "fail_ticket", fail_ticket)
    app = _api(user_id, ring, suresight_test_keys.text("api-live-camera"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://suresight"
    ) as client:
        response = await client.post(
            f"/v1/live/{camera_id}/sessions",
            content=_OFFER,
            headers={
                "Content-Type": "application/sdp",
                "X-SureSight-Live-View-Ticket": _ticket(
                    user_id, camera_id, suresight_test_keys.text("api-live-camera")
                ),
            },
        )
    await app.state.ring_http_client.aclose()
    assert response.status_code == 503
    assert response.json()["detail"] == "This camera is offline"
    assert events == ["failed"]
