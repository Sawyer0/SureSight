"""Serialized Ring token refresh and invalid-grant circuit breaking."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.ring.client import InvalidGrantError, RingTokenClient
from suresight_core.ring.crypto import TokenKeyring, decrypt_token, encrypt_token
from suresight_core.ring.settings import RingSettings

_REFRESH_THRESHOLD = timedelta(minutes=5)
_LAPSED_JOB_KIND = "ring_link_lapsed"


class Clock(Protocol):
    """Source of UTC time for token expiry calculations."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        ...


class SystemClock:
    """Read UTC wall-clock time."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        return datetime.now(UTC)


class RingLinkNotFoundError(LookupError):
    """No Ring link exists for the requested id."""


class RingLinkBrokenError(RuntimeError):
    """The Ring link is broken or has been revoked."""


@dataclass(frozen=True, slots=True)
class RingLinkTokens:
    """Encrypted token state read while holding the ring_links row lock."""

    status: str
    access_token_enc: bytes | None
    refresh_token_enc: bytes | None
    key_version: int
    access_expires_at: datetime | None
    home_id: UUID


def get_ring_token(
    connection: Connection[tuple[object, ...]],
    link_id: UUID,
    settings: RingSettings,
    request_id: str,
    clock: Clock | None = None,
) -> str:
    """Return a valid access token, serializing refreshes on the ring_links row."""
    if not request_id:
        raise ValueError("A request_id is required for Ring token refresh jobs")
    configured_clock = clock if clock is not None else SystemClock()
    keyring = settings.token_keyring
    token: str | None = None
    invalid_grant = False

    with connection.transaction():
        link = _load_ring_link(connection, link_id)
        if link.status != "active":
            raise RingLinkBrokenError("The Ring link is not active")
        now = configured_clock.now()
        token = _cached_access_token(link, keyring, link_id, now)
        if token is None:
            invalid_grant = _refresh_and_store(
                connection,
                link,
                link_id,
                keyring,
                settings,
                request_id,
                now,
            )
            if not invalid_grant:
                refreshed = _load_ring_link(connection, link_id)
                if refreshed.access_token_enc is None:
                    raise RingLinkBrokenError("The Ring refresh did not store an access token")
                token = decrypt_token(
                    keyring,
                    link_id,
                    "access",
                    refreshed.key_version,
                    refreshed.access_token_enc,
                )

    if invalid_grant:
        raise RingLinkBrokenError("Ring rejected the refresh token; relinking is required")
    if token is None:
        raise RuntimeError("Ring token lookup completed without a usable access token")
    return token


def _load_ring_link(
    connection: Connection[tuple[object, ...]],
    link_id: UUID,
) -> RingLinkTokens:
    """Read the current link fields while acquiring its transaction row lock."""
    row = connection.execute(
        """
        SELECT status, access_token_enc, refresh_token_enc, key_version,
               access_expires_at, home_id
        FROM app.ring_links
        WHERE id = %s
        FOR UPDATE
        """,
        (link_id,),
    ).fetchone()
    if row is None:
        raise RingLinkNotFoundError("The Ring link does not exist")
    return RingLinkTokens(
        status=_require_string(row[0], "status"),
        access_token_enc=_require_optional_bytes(row[1], "access_token_enc"),
        refresh_token_enc=_require_optional_bytes(row[2], "refresh_token_enc"),
        key_version=_require_integer(row[3], "key_version"),
        access_expires_at=_require_optional_datetime(row[4], "access_expires_at"),
        home_id=_require_uuid(row[5], "home_id"),
    )


def _cached_access_token(
    link: RingLinkTokens,
    keyring: TokenKeyring,
    link_id: UUID,
    now: datetime,
) -> str | None:
    """Decrypt the current access token only when it outlives the refresh threshold."""
    if link.access_expires_at is None or link.access_expires_at <= now + _REFRESH_THRESHOLD:
        return None
    if link.access_token_enc is None:
        return None
    return decrypt_token(
        keyring,
        link_id,
        "access",
        link.key_version,
        link.access_token_enc,
    )


def _refresh_and_store(
    connection: Connection[tuple[object, ...]],
    link: RingLinkTokens,
    link_id: UUID,
    keyring: TokenKeyring,
    settings: RingSettings,
    request_id: str,
    now: datetime,
) -> bool:
    """Refresh and persist rotated tokens, or record invalid_grant in this transaction."""
    if link.refresh_token_enc is None:
        raise RingLinkBrokenError("The active Ring link has no refresh token")
    refresh_token = decrypt_token(
        keyring,
        link_id,
        "refresh",
        link.key_version,
        link.refresh_token_enc,
    )
    try:
        tokens = RingTokenClient(settings).refresh(refresh_token)
    except InvalidGrantError:
        _record_invalid_grant(connection, link, link_id, request_id, now)
        return True

    version, access_envelope = encrypt_token(
        keyring, link_id, "access", tokens.access_token.get_secret_value()
    )
    _, refresh_envelope = encrypt_token(
        keyring, link_id, "refresh", tokens.refresh_token.get_secret_value()
    )
    connection.execute(
        """
        UPDATE app.ring_links
        SET access_token_enc = %s,
            refresh_token_enc = %s,
            key_version = %s,
            access_expires_at = %s,
            last_refreshed_at = %s,
            last_error = NULL,
            updated_at = %s
        WHERE id = %s
        """,
        (
            access_envelope,
            refresh_envelope,
            version,
            now + timedelta(seconds=tokens.expires_in),
            now,
            now,
            link_id,
        ),
    )
    return False


def _record_invalid_grant(
    connection: Connection[tuple[object, ...]],
    link: RingLinkTokens,
    link_id: UUID,
    request_id: str,
    now: datetime,
) -> None:
    """Break the link and enqueue one relinking notification job."""
    connection.execute(
        """
        UPDATE app.ring_links
        SET status = 'broken', last_error = 'invalid_grant', updated_at = %s
        WHERE id = %s
        """,
        (now, link_id),
    )
    connection.execute(
        """
        INSERT INTO app.worker_jobs (home_id, kind, payload, run_at, request_id, idempotency_key)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (idempotency_key) DO NOTHING
        """,
        (
            link.home_id,
            _LAPSED_JOB_KIND,
            Jsonb({"link_id": str(link_id)}),
            now,
            request_id,
            f"ring-link-lapsed:{link_id}",
        ),
    )


def _require_string(value: object, field: str) -> str:
    """Require a string value returned by Postgres."""
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_integer(value: object, field: str) -> int:
    """Require an integer value returned by Postgres."""
    if not isinstance(value, int):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_uuid(value: object, field: str) -> UUID:
    """Require a UUID value returned by Postgres."""
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_optional_bytes(value: object, field: str) -> bytes | None:
    """Require an optional byte string returned by Postgres."""
    if value is None:
        return None
    if not isinstance(value, bytes):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_optional_datetime(value: object, field: str) -> datetime | None:
    """Require an optional timestamp returned by Postgres."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value
