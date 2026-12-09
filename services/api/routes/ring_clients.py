"""Ring API clients bound to staged or durably persisted credentials."""

from __future__ import annotations

from uuid import UUID, uuid4

from psycopg import connect
from services.api.settings import Settings

from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token


def ring_client_with_access_token(
    ring_settings: RingSettings, access_token: str, link_id: UUID
) -> RingClient:
    """Bind a short-lived pre-link access token to a Ring API client."""
    return RingClient(ring_settings, link_id, lambda _: access_token)


def ring_client_with_persisted_link(
    settings: Settings, ring_settings: RingSettings, link_id: UUID
) -> RingClient:
    """Resolve persisted credentials through the serialized refresh path per request."""

    def access_token(_: UUID) -> str:
        with connect(
            settings.database_url,
            autocommit=True,
            prepare_threshold=None,
        ) as connection:
            return get_ring_token(connection, link_id, ring_settings, str(uuid4()))

    return RingClient(ring_settings, link_id, access_token)
