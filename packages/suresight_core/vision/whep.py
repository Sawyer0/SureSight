"""Ring WHEP session negotiation and bounded in-memory video reception."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol, cast
from urllib.parse import quote, urlsplit

import cv2
import httpx
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from numpy import uint8
from numpy.typing import NDArray

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.live_session_transport import RingWhepIdentity, ring_whep_headers

MAX_RECEIVED_FRAMES = 5
FRAME_INTERVAL_TIMEOUT_SECONDS = 2
SESSION_DELETE_TIMEOUT_SECONDS = 5
logger = logging.getLogger(__name__)


class DecodableFrame(Protocol):
    """OpenCV conversion surface provided by a decoded video frame."""

    def to_ndarray(self, format: str) -> NDArray[uint8]: ...


class VideoTrack(Protocol):
    """Minimal receive-only video track interface used by WHEP capture."""

    async def recv(self) -> DecodableFrame: ...


async def receive_whep_frames(
    client: httpx.AsyncClient,
    *,
    api_base_url: str,
    device_id: str,
    access_token: str,
    ring_settings: RingWhepIdentity,
    ice_server_url: str | None,
    timeout_seconds: int,
    on_cleanup_status: Callable[[int | None], None] | None = None,
) -> tuple[bytes, ...]:
    """Negotiate one receive-only video session and return JPEG frames in memory."""
    if not device_id:
        raise ValueError("device_id is required")
    if not access_token:
        raise ValueError("A Ring access token is required")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    endpoint = (
        f"{api_base_url.rstrip('/')}/v1/devices/{quote(device_id, safe='')}"
        "/media/streaming/whep/sessions"
    )
    ice_servers = [] if ice_server_url is None else [RTCIceServer(urls=ice_server_url)]
    peer = RTCPeerConnection(RTCConfiguration(iceServers=ice_servers))
    peer.addTransceiver("video", direction="recvonly")
    session_url: str | None = None
    headers = ring_whep_headers(ring_settings, access_token)
    frames: list[bytes] = []
    try:
        async with asyncio.timeout(timeout_seconds):
            offer = await peer.createOffer()
            await peer.setLocalDescription(offer)
            local_description = peer.localDescription
            if peer.iceGatheringState != "complete":
                raise SureSightError("LIVE_STREAM_FAILED", "WHEP ICE gathering did not complete")

            response = await client.post(
                endpoint,
                headers=ring_whep_headers(
                    ring_settings,
                    access_token,
                    content_type="application/sdp",
                    accept="application/sdp",
                ),
                content=local_description.sdp.encode("utf-8"),
            )
            session_url = _validated_session_location(
                api_base_url, response.headers.get("Location")
            )
            if response.status_code != 201:
                raise SureSightError(
                    "LIVE_STREAM_FAILED",
                    f"Ring WHEP session creation returned HTTP {response.status_code}",
                )
            if session_url is None:
                raise SureSightError("LIVE_STREAM_FAILED", "Ring WHEP response omitted Location")
            _require_sdp_answer(response)
            await peer.setRemoteDescription(
                RTCSessionDescription(sdp=response.content.decode("utf-8"), type="answer")
            )
            frames = await _receive_frames(peer, timeout_seconds)
    except TimeoutError as error:
        raise SureSightError(
            "DEVICE_OFFLINE", "Ring WHEP capture exceeded its time limit"
        ) from error
    except httpx.HTTPError as error:
        raise SureSightError("RING_UNAVAILABLE", "Ring WHEP request failed") from error
    finally:
        try:
            await peer.close()
        finally:
            if session_url is not None:
                status_code = await _safe_delete_session(client, session_url, headers)
                _notify_cleanup_status(on_cleanup_status, status_code)
    return tuple(frames)


def _require_sdp_answer(response: httpx.Response) -> None:
    """Reject a successful WHEP response that does not contain an SDP answer."""
    media_type = response.headers.get("content-type", "").split(";", maxsplit=1)[0]
    if media_type.strip().lower() != "application/sdp":
        raise SureSightError("LIVE_STREAM_FAILED", "Ring WHEP answer was not SDP")


async def _receive_frames(peer: RTCPeerConnection, timeout_seconds: int) -> list[bytes]:
    """Decode up to five received video frames without inspecting their contents."""
    receivers = [
        transceiver.receiver
        for transceiver in peer.getTransceivers()
        if transceiver.kind == "video"
    ]
    if not receivers:
        raise SureSightError("LIVE_STREAM_FAILED", "Ring WHEP answer has no video track")
    track = cast(VideoTrack, receivers[0].track)
    frames: list[bytes] = []
    for frame_index in range(MAX_RECEIVED_FRAMES):
        try:
            video_frame = await asyncio.wait_for(
                track.recv(), _frame_timeout(frame_index, timeout_seconds)
            )
        except TimeoutError as error:
            if frames:
                break
            raise SureSightError(
                "DEVICE_OFFLINE", "Ring WHEP stream produced no video frames"
            ) from error
        except MediaStreamError:
            if frames:
                break
            raise SureSightError(
                "DEVICE_OFFLINE", "Ring WHEP video track ended before delivering frames"
            ) from None
        encoded, image = cv2.imencode(".jpg", video_frame.to_ndarray("bgr24"))
        if not encoded:
            raise SureSightError("CAMERA_CANT_SEE", "Ring WHEP frame could not be encoded")
        frames.append(image.tobytes())
    if not frames:
        raise SureSightError("DEVICE_OFFLINE", "Ring WHEP stream produced no video frames")
    return frames


def _frame_timeout(frame_index: int, timeout_seconds: int) -> int:
    """Use the full capture budget for the first frame and a short inter-frame wait."""
    if frame_index == 0:
        return timeout_seconds
    return min(FRAME_INTERVAL_TIMEOUT_SECONDS, timeout_seconds)


def _validate_session_url(api_base_url: str, session_url: str) -> None:
    """Require Ring's session URL to remain on the configured HTTPS API origin."""
    api = urlsplit(api_base_url)
    session = urlsplit(session_url)
    if (
        session.scheme != "https"
        or session.netloc != api.netloc
        or not session.path.startswith("/v1/devices/")
    ):
        raise SureSightError("LIVE_STREAM_FAILED", "Ring WHEP Location URL is invalid")


def _validated_session_location(api_base_url: str, location: str | None) -> str | None:
    """Keep a returned Location for cleanup only after validating its origin."""
    if location is not None:
        _validate_session_url(api_base_url, location)
    return location


async def _delete_session(
    client: httpx.AsyncClient,
    session_url: str,
    headers: dict[str, str],
) -> int:
    """Delete the exact WHEP Location URL value returned by Ring."""
    try:
        async with asyncio.timeout(SESSION_DELETE_TIMEOUT_SECONDS):
            response = await client.delete(session_url, headers=headers)
    except (httpx.HTTPError, TimeoutError) as error:
        raise SureSightError(
            "LIVE_SESSION_CLOSE_FAILED", "Ring WHEP session close failed"
        ) from error
    if response.status_code not in {200, 204, 404}:
        raise SureSightError(
            "LIVE_SESSION_CLOSE_FAILED",
            f"Ring WHEP session close returned HTTP {response.status_code}",
        )
    return response.status_code


async def _safe_delete_session(
    client: httpx.AsyncClient,
    session_url: str,
    headers: dict[str, str],
) -> int | None:
    """Attempt cleanup without replacing the capture result or primary error."""
    try:
        status_code = await asyncio.shield(_delete_session(client, session_url, headers))
        logger.info("Ring WHEP session cleanup returned HTTP %s", status_code)
        return status_code
    except SureSightError as error:
        logger.warning("Ring WHEP session cleanup failed with %s", error.code)
        return None


def _notify_cleanup_status(
    observer: Callable[[int | None], None] | None,
    status_code: int | None,
) -> None:
    """Report the cleanup outcome without masking stream or cleanup results."""
    if observer is None:
        return
    try:
        observer(status_code)
    except Exception as error:
        logger.warning("Ring WHEP cleanup status observer failed with %s", type(error).__name__)
