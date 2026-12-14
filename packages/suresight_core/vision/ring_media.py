"""Ring AVA media download and streaming adapter."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime
from typing import Protocol, cast
from urllib.parse import quote

import httpx

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingMediaResponse
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.capture_contracts import LiveStreamUrlProvider
from suresight_core.vision.ffmpeg_capture import FfmpegLiveCapture
from suresight_core.vision.whep import receive_whep_frames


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
        ring_settings: RingSettings,
    ) -> None:
        self._ring_client = ring_client
        self._live_urls = live_urls
        self._http_client = http_client
        self._api_base_url = api_base_url
        self._ice_server_url = ice_server_url
        self._ring_settings = ring_settings

    async def latest_in_range(self, device_id: str, start: datetime, end: datetime) -> bytes | None:
        image, _ = await self.latest_in_range_with_timestamp(device_id, start, end)
        return image

    async def latest_in_range_with_timestamp(
        self, device_id: str, start: datetime, end: datetime
    ) -> tuple[bytes | None, int | None]:
        """Read the newest image and Ring's exact capture timestamp when supplied."""
        payload = {
            "type": "latest_in_range",
            "start_timestamp": int(start.timestamp() * 1000),
            "end_timestamp": int(end.timestamp() * 1000),
            "image_options": {"format": "jpeg", "resolution": {"width": 1920, "height": 1080}},
        }
        response = await self._download_image_with_timestamp(device_id, payload)
        return response.body, response.captured_at_ms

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
        image, _ = await self.at_timestamp_with_timestamp(device_id, timestamp_ms)
        return image

    async def at_timestamp_with_timestamp(
        self, device_id: str, timestamp_ms: int
    ) -> tuple[bytes | None, int | None]:
        """Fetch one image and keep the actual capture timestamp from Ring's headers."""
        response = await self._download_image_with_timestamp(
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
        return response.body, response.captured_at_ms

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
                ring_settings=self._ring_settings,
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

    async def _download_image_with_timestamp(
        self, device_id: str, payload: Mapping[str, object]
    ) -> RingMediaResponse:
        client = self._json_client()
        return await asyncio.to_thread(
            client.request_media_response,
            "POST",
            f"/v1/devices/{quote(device_id, safe='')}/media/image/download",
            payload=payload,
        )

    def _json_client(self) -> _RingJsonClient:
        return self._ring_client


class _RingJsonClient(Protocol):
    def request_json(self, method: str, path: str, *, payload: object | None = None) -> object: ...

    def request_media(self, method: str, path: str, *, payload: object) -> bytes: ...

    def request_media_response(
        self, method: str, path: str, *, payload: object
    ) -> RingMediaResponse: ...

    def authorization_token(self) -> str: ...


def _download_media(client: _RingJsonClient, path: str, payload: Mapping[str, object]) -> bytes:
    """Issue Ring's authenticated media request and follow its 303 redirect."""
    return client.request_media("POST", path, payload=payload)
