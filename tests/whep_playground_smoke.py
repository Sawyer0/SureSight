"""Receive sample Ring Playground frames without inspecting their contents."""

from __future__ import annotations

import asyncio

import httpx
from pydantic import ValidationError

from suresight_core.ring.device_discovery import RingDeviceCollection
from suresight_core.ring.settings import RingSettings
from suresight_core.vision.live_session_transport import ring_whep_headers
from suresight_core.vision.whep import receive_whep_frames
from whep_playground_settings import WhepPlaygroundSettings


def first_ring_device_id(payload: object) -> str:
    """Select the first device ID returned by Ring's authenticated inventory."""
    try:
        inventory = RingDeviceCollection.model_validate(payload)
    except ValidationError:
        raise ValueError("Ring returned an invalid device inventory") from None
    if not inventory.data:
        raise ValueError("Ring returned no devices for the configured access token")
    return inventory.data[0].id


async def main() -> None:
    """Open one bounded WHEP session, count frames, and close its Location URL."""
    try:
        settings = WhepPlaygroundSettings.load()
    except ValidationError as error:
        missing_variables: list[str] = []
        for item in error.errors():
            location = item["loc"]
            if item["type"] == "missing" and location and isinstance(location[0], str):
                missing_variables.append(f"SURESIGHT_WHEP_SMOKE_{location[0].upper()}")
        missing_variables.sort()
        raise SystemExit(
            f"Set required environment variables: {', '.join(missing_variables)}"
        ) from None
    ring_settings = RingSettings.load()
    proxy = (
        ring_settings.static_egress_proxy_url.get_secret_value()
        if ring_settings.static_egress_proxy_url is not None
        else None
    )
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, read=None),
        follow_redirects=False,
        proxy=proxy,
    ) as client:
        inventory_response = await client.get(
            f"{settings.api_base_url.rstrip('/')}/v1/devices",
            headers=ring_whep_headers(ring_settings, settings.access_token.get_secret_value()),
        )
        if inventory_response.status_code != 200:
            raise SystemExit(
                f"Ring device discovery failed with HTTP {inventory_response.status_code}"
            )
        try:
            ring_device_id = first_ring_device_id(inventory_response.json())
        except ValueError as error:
            raise SystemExit(str(error)) from None
        cleanup_statuses: list[int | None] = []
        frames = await receive_whep_frames(
            client,
            api_base_url=settings.api_base_url,
            device_id=ring_device_id,
            access_token=settings.access_token.get_secret_value(),
            ring_settings=ring_settings,
            ice_server_url=settings.ice_server_url,
            timeout_seconds=30,
            on_cleanup_status=cleanup_statuses.append,
        )
    if len(cleanup_statuses) != 1:
        raise SystemExit("Ring WHEP cleanup did not produce a status")
    cleanup_status = cleanup_statuses[0]
    print(f"frames_received={len(frames)} delete_status={cleanup_status}")
    if cleanup_status not in {200, 204, 404}:
        raise SystemExit("Ring WHEP session cleanup failed")


if __name__ == "__main__":
    asyncio.run(main())
