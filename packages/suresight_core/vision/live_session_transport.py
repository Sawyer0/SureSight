"""Perform Ring WHEP session cleanup without altering the returned URL."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

import httpx

from suresight_core.domain.errors import SureSightError


class RingWhepIdentity(Protocol):
    """Ring identity fields used by WHEP requests."""

    app_name: str
    app_version: str
    hardware_id: UUID


def ring_whep_headers(
    ring_settings: RingWhepIdentity,
    access_token: str,
    *,
    content_type: str | None = None,
    accept: str = "application/json",
) -> dict[str, str]:
    """Build authenticated Ring identity headers for WHEP requests."""
    headers = {
        "Authorization": f"Bearer {access_token}",
        "User-Agent": f"{ring_settings.app_name}/{ring_settings.app_version}",
        "Hardware_Id": str(ring_settings.hardware_id),
        "Accept": accept,
    }
    if content_type is not None:
        headers["Content-Type"] = content_type
    return headers


async def delete_ring_live_session(
    client: httpx.AsyncClient,
    location_url: str,
    access_token: str,
    timeout_seconds: float,
    ring_settings: RingWhepIdentity,
) -> None:
    """DELETE the exact Ring Location URL and accept an already-closed session."""
    try:
        response = await client.delete(
            location_url,
            headers=ring_whep_headers(ring_settings, access_token),
            timeout=timeout_seconds,
        )
    except httpx.HTTPError as error:
        raise SureSightError("LIVE_SESSION_CLOSE_FAILED", "Ring session close failed") from error
    if response.status_code not in {200, 204, 404}:
        raise SureSightError(
            "LIVE_SESSION_CLOSE_FAILED",
            f"Ring session close returned HTTP {response.status_code}",
        )
