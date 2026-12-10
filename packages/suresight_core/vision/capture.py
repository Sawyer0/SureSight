"""Bounded Ring camera capture with a read-only media fast path."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol, cast
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict

from suresight_core.domain.errors import SureSightError
from suresight_core.vision.whep import receive_whep_frames

BATTERY_CAPTURE_TIMEOUT_SECONDS = 30
WIRED_CAPTURE_TIMEOUT_SECONDS = 60
MAX_CONCURRENT_CAPTURES = 3
MAX_IMAGE_RANGE = timedelta(hours=24)
FFMPEG_BINARY = "ffmpeg"
_CAPTURE_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_CAPTURES)


class CapturePower(StrEnum):
    """Power classes used to bound live stream capture duration."""

    BATTERY = "battery"
    WIRED = "wired"


class FrameSource(Protocol):
    """Injectable boundary for Ring media and a fixture source in tests."""

    async def latest_in_range(
        self, device_id: str, start: datetime, end: datetime
    ) -> bytes | None: ...

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]: ...

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None: ...

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None: ...

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]: ...


class LiveStreamUrlProvider(Protocol):
    """Provide a pre-authorized live stream URL from the Ring live-session flow."""

    def url_for(self, device_id: str, protocol: str) -> str: ...


class CaptureRequest(BaseModel):
    """Validated request window and stream metadata for one camera look."""

    model_config = ConfigDict(frozen=True, strict=True)

    device_id: str
    since: datetime
    power: CapturePower
    stream_protocol: str | None
    recorded_at_ms: int | None = None
    live_transport_verified: bool = False


@dataclass(frozen=True)
class CapturedFrames:
    """Frame bytes held only in process memory, with source provenance."""

    frames: tuple[bytes, ...]
    source: str
    timestamp_ms: int | None = None


async def capture_frames(source: FrameSource, request: CaptureRequest) -> CapturedFrames:
    """Try recent Ring media before a bounded live stream capture.

    The source is injected so tests can use local frame bytes. RTSPS and WHEP
    transport behavior remains ``assumed`` until verified against the Ring kit.
    """
    _validate_request(request)
    async with _CAPTURE_SEMAPHORE:
        current_time = datetime.now(UTC)
        start = max(request.since.astimezone(UTC), current_time - MAX_IMAGE_RANGE)
        latest = await _try_latest_image(source, request.device_id, start, current_time)
        if latest is not None:
            return CapturedFrames((latest,), "latest_in_range")
        event_frame = await _try_event_image(source, request.device_id, start)
        if event_frame is not None:
            image, timestamp_ms = event_frame
            return CapturedFrames((image,), "event_history", timestamp_ms)
        recorded_frames = await _try_recorded_video(source, request)
        if recorded_frames is not None:
            return recorded_frames

        if not request.live_transport_verified:
            transport_name = (
                request.stream_protocol.upper()
                if request.stream_protocol is not None
                else "Live camera transport"
            )
            raise SureSightError(
                "LIVE_TRANSPORT_UNVERIFIED",
                f"{transport_name} capture is assumed and requires Ring kit verification",
            )
        if request.stream_protocol is None:
            raise SureSightError(
                "LIVE_TRANSPORT_UNVERIFIED",
                "Live camera capture requires an explicitly configured stream protocol",
            )
        timeout = (
            BATTERY_CAPTURE_TIMEOUT_SECONDS
            if request.power is CapturePower.BATTERY
            else WIRED_CAPTURE_TIMEOUT_SECONDS
        )
        try:
            frames = await asyncio.wait_for(
                source.live_frames(
                    request.device_id,
                    protocol=request.stream_protocol,
                    timeout_seconds=timeout,
                ),
                timeout=timeout,
            )
        except TimeoutError as error:
            raise SureSightError(
                "DEVICE_OFFLINE", "Camera capture exceeded its time limit"
            ) from error
        if not frames:
            raise SureSightError("DEVICE_OFFLINE", "Camera did not provide any frames")
        return CapturedFrames(frames, "live_stream")


async def _try_latest_image(
    source: FrameSource, device_id: str, start: datetime, end: datetime
) -> bytes | None:
    """Read the latest image, treating only documented absence/consent errors as misses."""
    try:
        return await source.latest_in_range(device_id, start, end)
    except SureSightError as error:
        if error.code in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
            return None
        raise


async def _try_event_image(
    source: FrameSource, device_id: str, start: datetime
) -> tuple[bytes, int] | None:
    """Use the newest authorized event timestamp to find a decodeable frame."""
    try:
        event_times = await source.event_history(device_id, start)
    except SureSightError as error:
        if error.code == "TIME_RANGE_NOT_AUTHORIZED":
            return None
        raise
    for timestamp_ms in sorted(event_times, reverse=True):
        try:
            image = await source.at_timestamp(device_id, timestamp_ms)
        except SureSightError as error:
            if error.code not in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
                raise
            continue
        if image is not None:
            return image, timestamp_ms
    return None


async def _try_recorded_video(
    source: FrameSource, request: CaptureRequest
) -> CapturedFrames | None:
    """Extract bounded keyframes from a requested recorded MP4 when available."""
    if request.recorded_at_ms is None:
        return None
    try:
        video = await source.recorded_mp4(request.device_id, request.recorded_at_ms)
    except SureSightError as error:
        if error.code in {"MEDIA_NOT_FOUND", "TIME_RANGE_NOT_AUTHORIZED"}:
            return None
        raise
    if video is None:
        return None
    frames = await _extract_video_frames(video)
    if not frames:
        return None
    return CapturedFrames(frames, "recorded_mp4", request.recorded_at_ms)


def _validate_request(request: CaptureRequest) -> None:
    """Reject unsafe time windows and unverified transport names explicitly."""
    if not request.device_id:
        raise ValueError("device_id is required")
    if request.since.tzinfo is None or request.since.utcoffset() is None:
        raise ValueError("since must be timezone-aware")
    if request.stream_protocol is not None and request.stream_protocol.lower() not in {
        "rtsps",
        "whep",
    }:
        raise ValueError("stream_protocol must be RTSPS or WHEP")
    if request.since > datetime.now(UTC) + timedelta(seconds=5):
        raise ValueError("since cannot be in the future")


async def _extract_video_frames(video: bytes) -> tuple[bytes, ...]:
    """Extract a small set of JPEG keyframes without writing media to disk."""
    process = await asyncio.create_subprocess_exec(
        FFMPEG_BINARY,
        "-v",
        "error",
        "-i",
        "pipe:0",
        "-vf",
        "fps=1/2,scale=1280:-1",
        "-frames:v",
        "5",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _stderr = await asyncio.wait_for(
            process.communicate(video), timeout=WIRED_CAPTURE_TIMEOUT_SECONDS
        )
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise SureSightError(
            "DEVICE_OFFLINE", "Recorded video decoding exceeded its time limit"
        ) from error
    if process.returncode != 0:
        # ffmpeg stderr can include source details; do not expose or persist it.
        raise SureSightError("CAMERA_CANT_SEE", "Recorded video could not be decoded")
    return _split_jpeg_stream(stdout)


def _split_jpeg_stream(stream: bytes) -> tuple[bytes, ...]:
    """Split concatenated MJPEG output into complete JPEG frames."""
    frames: list[bytes] = []
    start = 0
    while True:
        image_start = stream.find(b"\xff\xd8", start)
        if image_start < 0:
            break
        image_end = stream.find(b"\xff\xd9", image_start + 2)
        if image_end < 0:
            break
        frames.append(stream[image_start : image_end + 2])
        start = image_end + 2
    return tuple(frames)


class RingMediaSource:
    """Ring AVA media transport adapter using the existing token provider.

    Image/event requests use RingClient and its authenticated APIs. Live URLs
    come from an injected session provider; RTSPS/WHEP capture remains assumed
    until verified against the Ring kit.
    """

    def __init__(
        self,
        ring_client: _RingJsonClient,
        live_urls: LiveStreamUrlProvider,
        *,
        http_client: httpx.AsyncClient | None,
        api_base_url: str,
        ice_server_url: str | None,
    ) -> None:
        self._ring_client = ring_client
        self._live_urls = live_urls
        self._http_client = http_client
        self._api_base_url = api_base_url
        self._ice_server_url = ice_server_url

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        payload = {
            "type": "latest_in_range",
            "start_timestamp": int(start.timestamp() * 1000),
            "end_timestamp": int(end.timestamp() * 1000),
            "image_options": {"format": "jpeg", "resolution": {"width": 1920, "height": 1080}},
        }
        return await self._download_image(device_id, payload)

    async def event_history(self, device_id: str, start: datetime) -> tuple[int, ...]:
        client = self._json_client()
        escaped_id = quote(device_id, safe="")
        result = await asyncio.to_thread(
            client.request_json,
            "GET",
            f"/v1/history/devices/{escaped_id}/events?event_types=motion,on_demand,ding",
        )
        try:
            if not isinstance(result, Mapping):
                raise ValueError
            response_fields = cast(Mapping[str, object], result)
            record_value = response_fields["data"]
            if not isinstance(record_value, list):
                raise ValueError
            records = cast(list[object], record_value)
            timestamps: list[int] = []
            for record in records:
                if not isinstance(record, Mapping):
                    continue
                record_fields = cast(Mapping[str, object], record)
                attrs_value = record_fields.get("attributes")
                if not isinstance(attrs_value, Mapping):
                    continue
                attrs = cast(Mapping[str, object], attrs_value)
                stamp = attrs.get("start")
                if isinstance(stamp, int) and stamp >= int(start.timestamp() * 1000):
                    timestamps.append(stamp)
            return tuple(timestamps)
        except (KeyError, TypeError, ValueError) as error:
            raise SureSightError(
                "RING_INVALID_RESPONSE", "Ring event history is invalid"
            ) from error

    async def at_timestamp(self, device_id: str, timestamp_ms: int) -> bytes | None:
        return await self._download_image(
            device_id,
            {
                "type": "at_timestamp",
                "timestamp": timestamp_ms,
                "image_options": {
                    "format": "jpeg",
                    "resolution": {"width": 1920, "height": 1080},
                },
            },
        )

    async def recorded_mp4(self, device_id: str, timestamp_ms: int) -> bytes | None:
        return await self.recorded_clip(device_id, timestamp_ms, duration_seconds=5)

    async def recorded_clip(
        self, device_id: str, timestamp_ms: int, *, duration_seconds: int
    ) -> bytes | None:
        """Download an existing Ring MP4 without storing or triggering recording."""
        if not 1 <= duration_seconds <= 60:
            raise ValueError("duration_seconds must be between 1 and 60")
        client = self._json_client()
        payload = {
            "timestamp": timestamp_ms,
            "duration": duration_seconds * 1000,
            "video_options": {
                "codec": "avc",
                "frame_rate": 5,
                "resolution": {"width": 1080, "height": 720},
            },
            "audio_options": {"audio_enabled": False},
        }
        return await asyncio.to_thread(
            _download_media,
            client,
            f"/v1/devices/{quote(device_id, safe='')}/media/video/download",
            payload,
        )

    async def live_frames(
        self, device_id: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        if protocol.lower() == "whep":
            if self._http_client is None:
                raise SureSightError("NOT_CONFIGURED", "WHEP HTTP client is not configured")
            return await receive_whep_frames(
                self._http_client,
                api_base_url=self._api_base_url,
                device_id=device_id,
                access_token=self._ring_client.authorization_token(),
                ice_server_url=self._ice_server_url,
                timeout_seconds=timeout_seconds,
            )
        url = self._live_urls.url_for(device_id, protocol)
        return await FfmpegLiveCapture().capture(
            url,
            protocol=protocol,
            timeout_seconds=timeout_seconds,
        )

    async def _download_image(self, device_id: str, payload: Mapping[str, object]) -> bytes | None:
        client = self._json_client()
        return await asyncio.to_thread(
            _download_media,
            client,
            f"/v1/devices/{quote(device_id, safe='')}/media/image/download",
            payload,
        )

    def _json_client(self) -> _RingJsonClient:
        return self._ring_client


class _RingJsonClient(Protocol):
    def request_json(self, method: str, path: str, *, payload: object | None = None) -> object: ...

    def request_media(self, method: str, path: str, *, payload: object) -> bytes: ...

    def authorization_token(self) -> str: ...


def _download_media(client: _RingJsonClient, path: str, payload: Mapping[str, object]) -> bytes:
    """Issue Ring's authenticated media request and follow its 303 redirect."""
    return client.request_media("POST", path, payload=payload)


class FfmpegLiveCapture:
    """Capture frames from an explicitly supplied RTSPS stream URL.

    RTSPS transport remains assumed until verified on Ring evaluation hardware.
    URLs are supplied by the live-session layer and never included in errors or
    logs.
    """

    async def capture(
        self, stream_url: str, *, protocol: str, timeout_seconds: int
    ) -> tuple[bytes, ...]:
        """Decode up to five JPEG frames in memory under the caller's timeout."""
        if not stream_url:
            raise ValueError("A live stream URL is required")
        normalized_protocol = protocol.lower()
        if normalized_protocol != "rtsps":
            raise ValueError("FfmpegLiveCapture supports RTSPS only")
        command = [FFMPEG_BINARY, "-v", "error"]
        command.extend(["-rtsp_transport", "tcp"])
        command.extend(
            [
                "-i",
                stream_url,
                "-vf",
                "fps=1,scale=1280:-1",
                "-frames:v",
                "5",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ]
        )
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, _stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_seconds)
        except TimeoutError as error:
            process.kill()
            await process.wait()
            raise SureSightError(
                "DEVICE_OFFLINE", "Live camera capture exceeded its time limit"
            ) from error
        if process.returncode != 0:
            raise SureSightError("DEVICE_OFFLINE", "Live camera stream could not be decoded")
        frames = _split_jpeg_stream(stdout)
        if not frames:
            raise SureSightError("DEVICE_OFFLINE", "Live camera stream produced no frames")
        return frames
