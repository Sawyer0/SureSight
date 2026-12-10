"""Perform Ring WHEP session cleanup without altering the returned URL."""

from __future__ import annotations

import httpx

from suresight_core.domain.errors import SureSightError


async def delete_ring_live_session(
    client: httpx.AsyncClient,
    location_url: str,
    access_token: str,
    timeout_seconds: float,
) -> None:
    """DELETE the exact Ring Location URL and accept an already-closed session."""
    try:
        response = await client.delete(
            location_url,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout_seconds,
        )
    except httpx.HTTPError as error:
        raise SureSightError("LIVE_SESSION_CLOSE_FAILED", "Ring session close failed") from error
    if response.status_code not in {200, 204, 404}:
        raise SureSightError(
            "LIVE_SESSION_CLOSE_FAILED",
            f"Ring session close returned HTTP {response.status_code}",
        )
