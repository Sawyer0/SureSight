"""Serialized Ring token refresh and invalid-grant circuit breaking."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from psycopg import Connection

from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring, decrypt_token, encrypt_token
from suresight_core.ring.oauth_client import (
    InvalidGrantError,
    RingTokenClient,
    RingTokenRefreshError,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.token_rows import (
    RingLinkTokens,
    load_locked_ring_link,
)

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


class RingLinkBrokenError(SureSightError):
    """The Ring link is broken or has been revoked."""

    def __init__(self, message: str) -> None:
        super().__init__("RING_LINK_BROKEN", message)


def get_ring_token(
    connection: Connection[tuple[object, ...]],
    link_id: UUID,
    settings: RingSettings,
    request_id: str,
    clock: Clock | None = None,
    observe_refresh_failure: Callable[[], None] | None = None,
    refresh_if_older_than: timedelta | None = None,
    observe_proactive_refresh: Callable[[], None] | None = None,
) -> str:
    """Return a valid access token, serializing refreshes on the ring_links row."""
    if not request_id:
        raise ValueError("A request_id is required for Ring token refresh jobs")
    configured_clock = clock if clock is not None else SystemClock()
    if refresh_if_older_than is not None and refresh_if_older_than <= timedelta(0):
        raise ValueError("refresh_if_older_than must be positive")
    keyring = settings.token_keyring
    token: str | None = None
    invalid_grant = False

    with connection.transaction():
        link = load_locked_ring_link(connection, link_id)
        if link.status != "active":
            raise RingLinkBrokenError("The Ring link is not active")
        now = configured_clock.now()
        proactive_refresh_due = refresh_if_older_than is not None and (
            link.last_refreshed_at is None or link.last_refreshed_at <= now - refresh_if_older_than
        )
        token = None if proactive_refresh_due else _cached_access_token(link, keyring, link_id, now)
        if token is None:
            invalid_grant = _refresh_and_store(
                connection,
                link,
                link_id,
                keyring,
                settings,
                request_id,
                now,
                observe_refresh_failure,
            )
            if not invalid_grant:
                refreshed = load_locked_ring_link(connection, link_id)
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
    if proactive_refresh_due and not invalid_grant and observe_proactive_refresh is not None:
        observe_proactive_refresh()
    return token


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
    observe_refresh_failure: Callable[[], None] | None,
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
        if observe_refresh_failure is not None:
            observe_refresh_failure()
        _record_invalid_grant(connection, link, link_id, request_id, now)
        return True
    except RingTokenRefreshError:
        if observe_refresh_failure is not None:
            observe_refresh_failure()
        raise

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
    enqueue_worker_job(
        connection,
        home_id=link.home_id,
        kind=_LAPSED_JOB_KIND,
        payload={"link_id": str(link_id)},
        run_at=now,
        request_id=request_id,
        idempotency_key=f"ring-link-lapsed:{link_id}",
        ignore_duplicate_idempotency_key=True,
    )
