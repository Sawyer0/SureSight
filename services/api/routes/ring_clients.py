"""Ring API clients bound to staged or durably persisted credentials."""

from __future__ import annotations

from uuid import UUID

from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings


def ring_client_with_access_token(
    ring_settings: RingSettings, access_token: str, link_id: UUID
) -> RingClient:
    """Bind a short-lived pre-link access token to a Ring API client."""
    return RingClient(ring_settings, link_id, lambda _: access_token)
