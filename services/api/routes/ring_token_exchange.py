"""Ring Appstore authorization-code exchange endpoint."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import Error as PsycopgError
from psycopg import connect
from services.api.routes.ring_clients import ring_client_with_access_token
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.domain.errors import SureSightError
from suresight_core.ring.crypto import encrypt_token
from suresight_core.ring.device_discovery import validate_ring_account
from suresight_core.ring.oauth import (
    delete_expired_unclaimed_ring_tokens,
    ring_account_hash,
)
from suresight_core.ring.oauth_client import (
    InvalidGrantError,
    RefreshedTokens,
    RingTokenClient,
)
from suresight_core.ring.settings import RingSettings

logger = logging.getLogger(__name__)
_UNCLAIMED_TTL = timedelta(minutes=15)


def register_ring_token_exchange_route(
    app: FastAPI, settings: Settings, ring_settings: RingSettings
) -> None:
    """Register the public Ring server-to-server token exchange callback."""
    route = RingTokenExchangeRoute(settings, ring_settings)
    app.add_api_route("/ring/token-exchange", route.exchange, methods=["POST"])


class RingTokenExchangeRoute:
    """Exchange Ring authorization codes and stage encrypted credentials."""

    def __init__(self, settings: Settings, ring_settings: RingSettings) -> None:
        self.settings = settings
        self.ring_settings = ring_settings

    async def exchange(self, request: Request) -> dict[str, str]:
        """Validate Ring identity, then store a bounded unclaimed account row."""
        code = await _authorization_code(
            request, self.ring_settings.oauth_client_id.get_secret_value()
        )
        token_id = uuid4()
        tokens, account_id, access_token = await _exchange_and_verify(
            self.ring_settings, code, token_id
        )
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
                        ring_posted = FALSE,
                        ring_post_lease_id = NULL,
                        ring_post_lease_until = NULL,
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
        except PsycopgError as error:
            logger.exception("ring_unclaimed_token_store_failed")
            raise HTTPException(
                status_code=503, detail="Ring account could not be staged"
            ) from error
        return {"status": "received"}


async def _authorization_code(request: Request, expected_client_id: str) -> str:
    """Decode Ring's form body and verify its configured client identity."""
    try:
        values = parse_qs((await request.body()).decode("ascii"), strict_parsing=True)
        codes = values.get("code", [])
        client_ids = values.get("client_id", [])
        if len(codes) == 1 and codes[0] and client_ids == [expected_client_id]:
            return codes[0]
        raise ValueError("one authorization code and configured client ID are required")
    except (UnicodeDecodeError, ValueError) as error:
        raise HTTPException(status_code=400, detail="Invalid Ring token exchange form") from error


async def _exchange_and_verify(
    ring_settings: RingSettings, code: str, token_id: UUID
) -> tuple[RefreshedTokens, str, str]:
    """Exchange the one-use code and confirm its Ring account identity."""
    try:
        tokens = await run_in_threadpool(
            RingTokenClient(ring_settings).exchange_authorization_code, code
        )
        access_token = tokens.access_token.get_secret_value()
        client = ring_client_with_access_token(ring_settings, access_token, token_id)
        payload = await run_in_threadpool(client.request_json, "GET", "/v1/users/me")
        return tokens, validate_ring_account(payload), access_token
    except InvalidGrantError as error:
        raise HTTPException(status_code=400, detail="Ring authorization code expired") from error
    except SureSightError as error:
        logger.exception("ring_token_exchange_api_failed")
        status_code = 503 if error.code == "RING_UNAVAILABLE" else 502
        raise HTTPException(
            status_code=status_code, detail="Ring account could not be verified"
        ) from error
    except ValueError as error:
        logger.exception("ring_token_exchange_failed")
        raise HTTPException(status_code=502, detail="Ring token exchange failed") from error
