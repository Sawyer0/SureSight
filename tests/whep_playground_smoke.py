"""Receive sample Ring Playground frames without inspecting their contents."""

from __future__ import annotations

import asyncio

import httpx
from pydantic import ValidationError

from suresight_core.vision.whep import receive_whep_frames
from whep_playground_settings import WhepPlaygroundSettings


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
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, read=None),
        follow_redirects=False,
    ) as client:
        frames = await receive_whep_frames(
            client,
            api_base_url=settings.api_base_url,
            device_id=settings.device_id,
            access_token=settings.access_token.get_secret_value(),
            ice_server_url=settings.ice_server_url,
            timeout_seconds=30,
        )
    print(f"frames_received={len(frames)}")


if __name__ == "__main__":
    asyncio.run(main())
