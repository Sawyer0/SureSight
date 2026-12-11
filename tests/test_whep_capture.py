from __future__ import annotations

import asyncio
from fractions import Fraction
from uuid import UUID

import httpx
import pytest
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import VideoStreamTrack
from av import VideoFrame

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.whep import receive_whep_frames

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)

API_BASE_URL = "https://api.amazonvision.com"
SESSION_URL = (
    f"{API_BASE_URL}/v1/devices/device-id/media/streaming/whep/sessions/session-id?location=zone-a"
)
RING_SETTINGS = RingSettings.model_construct(
    app_name="SureSight",
    app_version="test",
    hardware_id=UUID("00000000-0000-4000-8000-000000000000"),
)


class SyntheticVideoTrack(VideoStreamTrack):
    kind = "video"

    def __init__(self) -> None:
        super().__init__()
        self._pts = 0

    async def recv(self) -> VideoFrame:
        await asyncio.sleep(1 / 30)
        frame = VideoFrame(width=64, height=48, format="yuv420p")
        frame.pts = self._pts
        frame.time_base = Fraction(1, 90_000)
        self._pts += 3_000
        return frame


@pytest.mark.asyncio
async def test_whep_capture_survives_failed_delete_of_exact_location_url(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep captured frames when cleanup of the Ring session fails."""
    server_peer = RTCPeerConnection()
    server_peer.addTrack(SyntheticVideoTrack())
    delete_urls: list[str] = []
    cleanup_statuses: list[int | None] = []

    async def ring_playground(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer test-token"
        assert request.headers["user-agent"] == "SureSight/test"
        assert request.headers["hardware_id"] == "00000000-0000-4000-8000-000000000000"
        if request.method == "POST":
            assert request.url == httpx.URL(
                f"{API_BASE_URL}/v1/devices/device-id/media/streaming/whep/sessions"
            )
            assert request.headers["content-type"] == "application/sdp"
            assert request.headers["accept"] == "application/sdp"
            offer_sdp = request.content.decode("utf-8")
            await server_peer.setRemoteDescription(
                RTCSessionDescription(sdp=offer_sdp, type="offer")
            )
            answer = await server_peer.createAnswer()
            await server_peer.setLocalDescription(answer)
            assert server_peer.localDescription is not None
            return httpx.Response(
                status_code=201,
                headers={"content-type": "application/sdp", "location": SESSION_URL},
                content=server_peer.localDescription.sdp.encode("utf-8"),
            )
        if request.method == "DELETE":
            delete_urls.append(str(request.url))
            await server_peer.close()
            return httpx.Response(status_code=500)
        raise AssertionError(f"Unexpected HTTP method: {request.method}")

    transport = httpx.MockTransport(ring_playground)
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        frames = await receive_whep_frames(
            client,
            api_base_url=API_BASE_URL,
            device_id="device-id",
            access_token="test-token",
            ring_settings=RING_SETTINGS,
            ice_server_url=None,
            timeout_seconds=10,
            on_cleanup_status=cleanup_statuses.append,
        )

    assert frames
    assert all(frame for frame in frames)
    assert delete_urls == [SESSION_URL]
    assert cleanup_statuses == [None]
    assert "Ring WHEP session cleanup failed" in caplog.text


@pytest.mark.asyncio
async def test_whep_does_not_delete_untrusted_location_url() -> None:
    """Never send a delete request to an untrusted Ring session location."""
    delete_urls: list[str] = []

    async def ring_playground(_request: httpx.Request) -> httpx.Response:
        if _request.method == "DELETE":
            delete_urls.append(str(_request.url))
            return httpx.Response(status_code=204)
        return httpx.Response(
            status_code=201,
            headers={
                "content-type": "application/sdp",
                "location": "https://untrusted.example/session?location=zone-a",
            },
            content=b"invalid answer is not applied",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ring_playground)) as client:
        with pytest.raises(SureSightError, match="Location URL is invalid"):
            await receive_whep_frames(
                client,
                api_base_url=API_BASE_URL,
                device_id="device-id",
                access_token="test-token",
                ring_settings=RING_SETTINGS,
                ice_server_url=None,
                timeout_seconds=5,
            )

    assert delete_urls == []


@pytest.mark.asyncio
async def test_whep_cleanup_failure_does_not_mask_capture_error() -> None:
    """Preserve the capture failure when Ring session cleanup also fails."""
    delete_urls: list[str] = []

    async def ring_playground(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            delete_urls.append(str(request.url))
            return httpx.Response(status_code=500)
        return httpx.Response(
            status_code=201,
            headers={"content-type": "text/plain", "location": SESSION_URL},
            content=b"not an SDP answer",
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ring_playground)) as client:
        with pytest.raises(SureSightError, match="WHEP answer was not SDP"):
            await receive_whep_frames(
                client,
                api_base_url=API_BASE_URL,
                device_id="device-id",
                access_token="test-token",
                ring_settings=RING_SETTINGS,
                ice_server_url=None,
                timeout_seconds=5,
            )

    assert delete_urls == [SESSION_URL]
