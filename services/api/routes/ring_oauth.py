"""Ring Appstore token exchange and authenticated account-link routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import cast
from urllib.parse import parse_qs
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.ring.client import (
    InvalidGrantError,
    RingClient,
    RingTokenClient,
    RingTokenRefreshError,
)
from suresight_core.ring.crypto import decrypt_token, encrypt_token
from suresight_core.ring.linking import SyncedCamera, sync_devices
from suresight_core.ring.oauth import (
    delete_expired_unclaimed_ring_tokens,
    find_unclaimed_ring_token,
    ring_account_hash,
)
from suresight_core.ring.settings import RingSettings

logger = logging.getLogger(__name__)
_UNCLAIMED_TTL = timedelta(minutes=15)
_NONCE_WINDOW_MS = 600_000


class LinkRequest(BaseModel):
    """User-confirmed target home and explicitly mapped Ring camera IDs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    time: int = Field(ge=0)
    nonce: str
    home_id: UUID
    camera_device_ids: list[str] = Field(min_length=1)


def register_ring_oauth_routes(
    app: FastAPI,
    settings: Settings,
    ring_settings: RingSettings,
) -> None:
    """Register Ring's server-to-server exchange and signed-in claim routes."""
    routes = RingOAuthRoutes(settings, ring_settings)
    app.add_api_route("/ring/token-exchange", routes.token_exchange, methods=["POST"])
    app.add_api_route("/link", routes.claim_ring_link, methods=["POST"])


class RingOAuthRoutes:
    """Hold validated settings for the Ring OAuth HTTP boundary."""

    def __init__(self, settings: Settings, ring_settings: RingSettings) -> None:
        self.settings = settings
        self.ring_settings = ring_settings

    async def token_exchange(self, request: Request) -> dict[str, str]:
        token_id = uuid4()
        raw_form = await request.body()
        try:
            values = parse_qs(raw_form.decode("ascii"), strict_parsing=True)
            code_values = values.get("code", [])
            code = code_values[0] if len(code_values) == 1 else ""
            if len(code_values) != 1:
                raise ValueError("one authorization code is required")
        except (UnicodeDecodeError, ValueError) as error:
            raise HTTPException(
                status_code=400, detail="Invalid Ring token exchange form"
            ) from error

        try:
            tokens = await run_in_threadpool(
                RingTokenClient(self.ring_settings).exchange_authorization_code, code
            )
            access_token = tokens.access_token.get_secret_value()
            ring_client = _ring_client(self.ring_settings, access_token, token_id)
            account_id = _ring_account_id(
                await run_in_threadpool(ring_client.request_json, "GET", "/v1/users/me")
            )
        except InvalidGrantError as error:
            raise HTTPException(
                status_code=400, detail="Ring authorization code expired"
            ) from error
        except (RingTokenRefreshError, ValueError) as error:
            logger.exception("ring_token_exchange_failed")
            raise HTTPException(status_code=502, detail="Ring token exchange failed") from error

        now = datetime.now(UTC)
        key_version, access_envelope = encrypt_token(
            self.ring_settings.token_keyring, token_id, "access", access_token
        )
        _, refresh_envelope = encrypt_token(
            self.ring_settings.token_keyring,
            token_id,
            "refresh",
            tokens.refresh_token.get_secret_value(),
        )
        try:
            with (
                connect(
                    self.settings.database_url,
                    autocommit=True,
                    prepare_threshold=None,
                ) as connection,
                connection.transaction(),
            ):
                delete_expired_unclaimed_ring_tokens(connection, now)
                connection.execute(
                    """
                        INSERT INTO app.unclaimed_ring_tokens (
                            id, nonce_hash, ring_account_id, access_token_enc,
                            refresh_token_enc, key_version, access_expires_at, expires_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (nonce_hash) DO UPDATE SET
                            id = EXCLUDED.id,
                            ring_account_id = EXCLUDED.ring_account_id,
                            ring_location_id = NULL,
                            access_token_enc = EXCLUDED.access_token_enc,
                            refresh_token_enc = EXCLUDED.refresh_token_enc,
                            key_version = EXCLUDED.key_version,
                            access_expires_at = EXCLUDED.access_expires_at,
                            expires_at = EXCLUDED.expires_at,
                            claimed_at = NULL,
                            created_at = %s
                        """,
                    (
                        token_id,
                        ring_account_hash(account_id),
                        account_id,
                        access_envelope,
                        refresh_envelope,
                        key_version,
                        now + timedelta(seconds=tokens.expires_in),
                        now + _UNCLAIMED_TTL,
                        now,
                    ),
                )
        except Exception as error:
            logger.exception("ring_unclaimed_token_store_failed")
            raise HTTPException(
                status_code=503, detail="Ring account could not be staged"
            ) from error
        return {"status": "received"}

    async def claim_ring_link(self, body: LinkRequest, request: Request) -> dict[str, object]:
        user_id = _trusted_user_id(request)
        now = datetime.now(UTC)
        if abs(int(now.timestamp() * 1000) - body.time) > _NONCE_WINDOW_MS:
            raise HTTPException(status_code=400, detail="Ring link nonce has expired")
        if len(set(body.camera_device_ids)) != len(body.camera_device_ids):
            raise HTTPException(status_code=422, detail="Camera device IDs must be unique")

        try:
            with connect(
                self.settings.database_url,
                autocommit=True,
                prepare_threshold=None,
            ) as connection:
                token = find_unclaimed_ring_token(
                    connection,
                    body.time,
                    body.nonce,
                    self.ring_settings.appstore_hmac_key.get_secret_value(),
                    now,
                )
                if token is None:
                    raise HTTPException(status_code=400, detail="Ring link nonce is invalid")
                _verify_home_owner(connection, body.home_id, user_id)
                existing_home_link = connection.execute(
                    "SELECT id FROM app.ring_links WHERE home_id = %s",
                    (body.home_id,),
                ).fetchone()
                if existing_home_link is not None:
                    raise HTTPException(status_code=409, detail="This home already has a Ring link")

                link_id = uuid4()
                keyring = self.ring_settings.token_keyring
                access_token = decrypt_token(
                    keyring, token.id, "access", token.key_version, token.access_token_enc
                )
                refresh_token = decrypt_token(
                    keyring, token.id, "refresh", token.key_version, token.refresh_token_enc
                )
                client = _ring_client(self.ring_settings, access_token, link_id)
                location_id = await run_in_threadpool(
                    _selected_camera_location,
                    client,
                    frozenset(body.camera_device_ids),
                )
                email = _home_owner_email(connection, body.home_id, user_id)
                await run_in_threadpool(
                    _complete_ring_integration,
                    client,
                    account_identifier=email,
                    nonce=body.nonce,
                )
                _, access_envelope = encrypt_token(keyring, link_id, "access", access_token)
                key_version, refresh_envelope = encrypt_token(
                    keyring, link_id, "refresh", refresh_token
                )
                with connection.transaction():
                    claimed = connection.execute(
                        """
                        UPDATE app.unclaimed_ring_tokens
                        SET claimed_at = %s, ring_location_id = %s
                        WHERE id = %s AND claimed_at IS NULL AND expires_at > %s
                        """,
                        (now, location_id, token.id, now),
                    )
                    if claimed.rowcount != 1:
                        raise HTTPException(
                            status_code=409, detail="Ring account was already claimed"
                        )
                    connection.execute(
                        """
                        INSERT INTO app.ring_links (
                            id, home_id, ring_account_id, ring_location_id, status,
                            access_token_enc, refresh_token_enc, key_version,
                            access_expires_at, last_refreshed_at, created_at, updated_at
                        ) VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            link_id,
                            body.home_id,
                            token.ring_account_id,
                            location_id,
                            access_envelope,
                            refresh_envelope,
                            key_version,
                            token.access_expires_at,
                            now,
                            now,
                            now,
                        ),
                    )
                synced = await run_in_threadpool(
                    _sync_selected_cameras,
                    self.settings,
                    self.ring_settings,
                    link_id,
                    access_token,
                    frozenset(body.camera_device_ids),
                    now,
                )
        except HTTPException:
            raise
        except Exception as error:
            logger.exception("ring_link_claim_failed")
            raise HTTPException(status_code=502, detail="Ring account linking failed") from error
        return {
            "status": "active",
            "link_id": str(link_id),
            "camera_ids": [str(camera.id) for camera in synced],
        }


def _ring_client(settings: RingSettings, access_token: str, link_id: UUID) -> RingClient:
    """Bind one access token to the Ring API client for this bounded request."""
    return RingClient(settings, link_id, lambda _: access_token)


def _ring_account_id(payload: object) -> str:
    """Read the opaque Ring account ID from the documented JSON:API resource."""
    if not isinstance(payload, dict):
        raise ValueError("Ring user response must be an object")
    data = cast(dict[str, object], payload).get("data")
    if not isinstance(data, dict):
        raise ValueError("Ring user response is missing data")
    attributes = cast(dict[str, object], data).get("attributes")
    data_fields = cast(dict[str, object], data)
    account_id = data_fields.get("id")
    if isinstance(attributes, dict):
        account_id = cast(dict[str, object], attributes).get("account_id", account_id)
    if not isinstance(account_id, str) or not account_id:
        raise ValueError("Ring user response is missing the account ID")
    return account_id


def _selected_camera_location(client: RingClient, selected_ids: frozenset[str]) -> str:
    """Require selected devices to share one explicit JSON:API location."""
    payload = client.request_json("GET", "/v1/devices")
    if not isinstance(payload, dict):
        raise ValueError("Ring returned an invalid device inventory")
    inventory = cast(dict[str, object], payload)
    data = inventory.get("data")
    if not isinstance(data, list):
        raise ValueError("Ring returned an invalid device inventory")
    locations: set[str] = set()
    available: set[str] = set()
    for raw_device in cast(list[object], data):
        if not isinstance(raw_device, dict):
            raise ValueError("Ring returned an invalid device resource")
        device = cast(dict[str, object], raw_device)
        device_id = device.get("id")
        if not isinstance(device_id, str):
            raise ValueError("Ring returned a device without an ID")
        if device_id not in selected_ids:
            continue
        available.add(device_id)
        relationships = device.get("relationships")
        location_id = _relationship_id(relationships, "location")
        if location_id is None:
            raise ValueError("A selected Ring camera has no location relationship")
        locations.add(location_id)
    if len(available) != len(selected_ids) or not available.issubset(selected_ids):
        raise ValueError("A selected Ring camera is not available")
    if len(locations) != 1:
        raise ValueError("Selected Ring cameras must belong to one location")
    return locations.pop()


def _relationship_id(value: object, name: str) -> str | None:
    """Read a JSON:API relationship's resource ID without assuming other fields."""
    if not isinstance(value, dict):
        return None
    relationship = cast(dict[str, object], value).get(name)
    if not isinstance(relationship, dict):
        return None
    data = cast(dict[str, object], relationship).get("data")
    if not isinstance(data, dict):
        return None
    resource_id = cast(dict[str, object], data).get("id")
    return resource_id if isinstance(resource_id, str) and resource_id else None


def _complete_ring_integration(client: RingClient, account_identifier: str, nonce: str) -> None:
    """Verify the one-way Ring nonce and finalize the integration for the signed-in user."""
    client.request_json(
        "POST",
        "/v1/accounts/me/app-integrations",
        payload={"account_identifier": account_identifier, "nonce": nonce},
    )
    client.request_json(
        "PATCH",
        "/v1/accounts/me/app-integrations",
        payload={"account_identifier": account_identifier, "status": "completed"},
    )


def _sync_selected_cameras(
    settings: Settings,
    ring_settings: RingSettings,
    link_id: UUID,
    access_token: str,
    camera_ids: frozenset[str],
    now: datetime,
) -> tuple[SyncedCamera, ...]:
    """Run initial camera sync after the active Ring link is durable."""
    client = _ring_client(ring_settings, access_token, link_id)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return sync_devices(connection, link_id, client, camera_ids, now)


def _verify_home_owner(
    connection: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> None:
    """Require the trusted caller to own the selected home."""
    row = connection.execute(
        "SELECT 1 FROM app.homes WHERE id = %s AND holder_user_id = %s FOR SHARE",
        (home_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=403, detail="The verified user does not own this home")


def _home_owner_email(
    connection: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID
) -> str:
    """Load the partner account identifier from the verified home owner record."""
    row = connection.execute(
        """
        SELECT users.email FROM app.homes AS homes
        JOIN app.users AS users ON users.id = homes.holder_user_id
        WHERE homes.id = %s AND users.id = %s
        """,
        (home_id, user_id),
    ).fetchone()
    if row is None or not isinstance(row[0], str) or not row[0]:
        raise HTTPException(status_code=409, detail="The home owner needs a verified email address")
    return row[0]


def _trusted_user_id(request: Request) -> UUID:
    """Read the verified user identity attached by the authentication boundary."""
    value = getattr(request.state, "user_id", None)
    try:
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            return UUID(value)
    except ValueError:
        pass
    raise HTTPException(status_code=401, detail="A verified user session is required")
