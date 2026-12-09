"""Authenticated Ring account-link route and registration."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from psycopg.errors import UniqueViolation
from services.api.authentication import trusted_user_id
from services.api.routes.ring_clients import (
    ring_client_with_access_token,
)
from services.api.routes.ring_oauth_contract import (
    LinkRequest,
    link_response,
    ring_link_http_error,
    validate_link_request,
)
from services.api.routes.ring_token_exchange import register_ring_token_exchange_route
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.crypto import decrypt_token, encrypt_token
from suresight_core.ring.device_discovery import discover_cameras
from suresight_core.ring.integration_completion import (
    process_ring_integration_completion,
)
from suresight_core.ring.link_claims import (
    RingLinkClaimContext,
    RingLinkClaimPersistence,
    load_ring_link_claim_context,
    persist_ring_link_claim,
)
from suresight_core.ring.linking import SyncedCamera
from suresight_core.ring.oauth import find_unclaimed_ring_token
from suresight_core.ring.settings import RingSettings

logger = logging.getLogger(__name__)


def register_ring_oauth_routes(
    app: FastAPI,
    settings: Settings,
    ring_settings: RingSettings,
) -> None:
    """Register Ring's server-to-server exchange and signed-in claim routes."""
    register_ring_token_exchange_route(app, settings, ring_settings)
    route = RingOAuthRoutes(settings, ring_settings)
    app.add_api_route("/link", route.claim_ring_link, methods=["POST"])


class RingOAuthRoutes:
    """Hold validated settings for the authenticated Ring link route."""

    def __init__(self, settings: Settings, ring_settings: RingSettings) -> None:
        self.settings = settings
        self.ring_settings = ring_settings

    async def claim_ring_link(self, body: LinkRequest, request: Request) -> dict[str, object]:
        """Validate the caller, discover cameras, atomically persist, then complete Ring."""
        user_id = trusted_user_id(request)
        now = datetime.now(UTC)
        validate_link_request(body, now)
        try:
            context = _load_claim_context(self.settings, self.ring_settings, body, user_id, now)
            camera_ids = frozenset(body.camera_device_ids)
            staged_access = decrypt_token(
                self.ring_settings.token_keyring,
                context.token.id,
                "access",
                context.token.key_version,
                context.token.access_token_enc,
            )
            staged_refresh = decrypt_token(
                self.ring_settings.token_keyring,
                context.token.id,
                "refresh",
                context.token.key_version,
                context.token.refresh_token_enc,
            )
            discovery_client = ring_client_with_access_token(
                self.ring_settings, staged_access, context.link_id
            )
            cameras = await run_in_threadpool(discover_cameras, discovery_client, camera_ids)
            key_version, access_envelope, refresh_envelope = _encrypted_link_values(
                self.ring_settings, context.link_id, staged_access, staged_refresh
            )
            claim = RingLinkClaimPersistence(
                home_id=body.home_id,
                user_id=user_id,
                context=context,
                location_id=cameras[0].location_id,
                access_envelope=access_envelope,
                refresh_envelope=refresh_envelope,
                key_version=key_version,
                access_expires_at=context.token.access_expires_at,
                camera_ids=camera_ids,
                cameras=cameras,
                client=None,
                now=now,
            )
            await run_in_threadpool(
                _verify_ring_integration,
                discovery_client,
                context.owner_email,
                body.nonce,
            )
            synced, completion_job_id = _persist_claim(self.settings, claim)
            integration_status = await run_in_threadpool(
                process_ring_integration_completion,
                self.settings.database_url,
                self.ring_settings,
                str(uuid4()),
                now,
                job_id=completion_job_id,
            )
            if integration_status is None:
                raise RuntimeError("Ring integration completion job was not claimable")
        except HTTPException:
            raise
        except SureSightError as error:
            logger.exception("ring_link_claim_rejected")
            raise ring_link_http_error(error) from error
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
        return link_response(context.link_id, synced, integration_status)


def _load_claim_context(
    settings: Settings,
    ring_settings: RingSettings,
    body: LinkRequest,
    user_id: UUID,
    now: datetime,
) -> RingLinkClaimContext:
    """Read the staged token and home metadata, then close the DB connection."""
    with connect(
        settings.database_url,
        autocommit=True,
        prepare_threshold=None,
    ) as connection:
        token = find_unclaimed_ring_token(
            connection,
            body.time,
            body.nonce,
            ring_settings.appstore_hmac_key.get_secret_value(),
            now,
        )
        if token is None:
            raise HTTPException(status_code=400, detail="Ring link nonce is invalid")
        return load_ring_link_claim_context(connection, body.home_id, user_id, token)


def _encrypted_link_values(
    ring_settings: RingSettings,
    link_id: UUID,
    access_value: str,
    refresh_value: str,
) -> tuple[int, bytes, bytes]:
    """Encrypt staged tokens with the stable link ID as authenticated context."""
    key_version, access_envelope = encrypt_token(
        ring_settings.token_keyring, link_id, "access", access_value
    )
    _, refresh_envelope = encrypt_token(
        ring_settings.token_keyring, link_id, "refresh", refresh_value
    )
    return key_version, access_envelope, refresh_envelope


def _persist_claim(
    settings: Settings,
    claim: RingLinkClaimPersistence,
) -> tuple[tuple[SyncedCamera, ...], int]:
    """Persist the token claim, devices, and durable Ring completion job."""
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        return persist_ring_link_claim(connection, claim)


def _verify_ring_integration(client: RingClient, account_identifier: str, nonce: str) -> None:
    """Validate Ring's time-limited nonce before committing the local link."""
    client.request_json(
        "POST",
        "/v1/accounts/me/app-integrations",
        payload={"account_identifier": account_identifier, "nonce": nonce},
    )
