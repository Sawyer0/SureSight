"""Ring Appstore token exchange and authenticated account-link routes."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, ConfigDict, Field
from services.api.authentication import trusted_user_id
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import (
    InvalidGrantError,
    RingClient,
    RingTokenClient,
    RingTokenRefreshError,
)
from suresight_core.ring.crypto import decrypt_token, encrypt_token
from suresight_core.ring.device_discovery import (
    DiscoveredCamera,
    discover_cameras,
    validate_ring_account,
)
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
        """Exchange Ring's authorization code and durably stage its credentials."""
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
            account_id = validate_ring_account(
                await run_in_threadpool(ring_client.request_json, "GET", "/v1/users/me")
            )
        except InvalidGrantError as error:
            raise HTTPException(
                status_code=400, detail="Ring authorization code expired"
            ) from error
        except SureSightError as error:
            logger.exception("ring_token_exchange_api_failed")
            raise HTTPException(
                status_code=503 if error.code == "RING_UNAVAILABLE" else 502,
                detail="Ring account could not be verified",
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
                            id, account_id_hash, ring_account_id, access_token_enc,
                            refresh_token_enc, key_version, access_expires_at, expires_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (account_id_hash) DO UPDATE SET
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
        """Claim the staged Ring account for a verified holder and map cameras."""
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        _validate_link_request(body, now)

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
                discovered_cameras = await run_in_threadpool(
                    discover_cameras,
                    client,
                    frozenset(body.camera_device_ids),
                )
                location_id = discovered_cameras[0].location_id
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
                    discovered_cameras,
                    now,
                )
        except HTTPException:
            raise
        except SureSightError as error:
            logger.exception("ring_link_claim_rejected")
            raise _ring_link_http_error(error) from error
        except ValueError as error:
            raise HTTPException(status_code=422, detail="Ring link selection is invalid") from error
        except UniqueViolation as error:
            raise HTTPException(
                status_code=409,
                detail="This Ring location is already linked to another home",
            ) from error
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


def _validate_link_request(body: LinkRequest, now: datetime) -> None:
    """Reject expired nonce timestamps and duplicate explicit camera mappings."""
    if abs(int(now.timestamp() * 1000) - body.time) > _NONCE_WINDOW_MS:
        raise HTTPException(status_code=400, detail="Ring link nonce has expired")
    if len(set(body.camera_device_ids)) != len(body.camera_device_ids):
        raise HTTPException(status_code=422, detail="Camera device IDs must be unique")


def _ring_link_http_error(error: SureSightError) -> HTTPException:
    """Map stable Ring domain codes to explicit HTTP response classes."""
    if error.code in {"CONFLICT", "RING_LINK_BROKEN"}:
        status_code = 409
    elif error.code in {"VALIDATION", "RING_DEVICE_NOT_AVAILABLE"}:
        status_code = 422
    elif error.code == "FORBIDDEN_ROLE":
        status_code = 403
    elif error.code == "RING_UNAVAILABLE":
        status_code = 503
    else:
        status_code = 502
    return HTTPException(status_code=status_code, detail=str(error))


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
    discovered_cameras: tuple[DiscoveredCamera, ...],
    now: datetime,
) -> tuple[SyncedCamera, ...]:
    """Run initial camera sync with the already loaded Ring device state."""
    client = _ring_client(ring_settings, access_token, link_id)
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return sync_devices(
            connection,
            link_id,
            client,
            camera_ids,
            now,
            discovered_cameras=discovered_cameras,
        )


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
