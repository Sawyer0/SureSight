"""Nonce matching and expiry operations for unclaimed Ring accounts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg import Connection

RING_NONCE_PATTERN = r"^[A-Za-z0-9_-]{43}$"
_NONCE_PATTERN = re.compile(RING_NONCE_PATTERN)
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class UnclaimedRingToken:
    """One eligible unclaimed token row and its encryption metadata."""

    id: UUID
    ring_account_id: str
    ring_location_id: str | None
    access_token_enc: bytes
    refresh_token_enc: bytes
    key_version: int
    access_expires_at: datetime
    ring_posted: bool


def ring_account_hash(ring_account_id: str) -> str:
    """Return a stable SHA-256 index for one Ring account identifier."""
    if not ring_account_id:
        raise ValueError("A Ring account ID is required")
    return hashlib.sha256(ring_account_id.encode()).hexdigest()


def expected_ring_nonce(time_ms: int, ring_account_id: str, signing_key: str) -> str:
    """Compute Ring's unpadded URL-safe Base64 nonce for a timestamp and account."""
    if time_ms < 0 or not ring_account_id or not signing_key:
        raise ValueError("Ring nonce input is incomplete")
    message = f"{time_ms}:{ring_account_id}".encode()
    digest = hmac.new(signing_key.encode(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def find_unclaimed_ring_token(
    connection: Connection[tuple[object, ...]],
    time_ms: int,
    nonce: str,
    signing_key: str,
    now: datetime,
) -> UnclaimedRingToken | None:
    """Constant-time match a fresh Ring nonce against all unexpired account rows."""
    if not _NONCE_PATTERN.fullmatch(nonce):
        return None
    rows = connection.execute(
        """
        SELECT id, ring_account_id, ring_location_id, access_token_enc,
               refresh_token_enc, key_version, access_expires_at, ring_posted
        FROM app.unclaimed_ring_tokens
        WHERE claimed_at IS NULL AND expires_at > %s
        ORDER BY id
        """,
        (now,),
    ).fetchall()
    match: UnclaimedRingToken | None = None
    multiple_matches = False
    for row in rows:
        candidate = _token_row(row)
        candidate_nonce = expected_ring_nonce(time_ms, candidate.ring_account_id, signing_key)
        if hmac.compare_digest(candidate_nonce, nonce):
            if match is not None:
                multiple_matches = True
            match = candidate
    return None if multiple_matches else match


def is_claimed_ring_nonce_for_home(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    time_ms: int,
    nonce: str,
    signing_key: str,
) -> bool:
    """Return True when nonce matches a claimed Ring token for the home's active link."""
    if not _NONCE_PATTERN.fullmatch(nonce):
        return False
    rows = connection.execute(
        """
        SELECT DISTINCT token.ring_account_id
        FROM app.unclaimed_ring_tokens AS token
        JOIN app.ring_links AS link ON link.ring_account_id = token.ring_account_id
        WHERE link.home_id = %s AND link.status = 'active' AND token.claimed_at IS NOT NULL
        """,
        (home_id,),
    ).fetchall()
    matched = False
    for row in rows:
        account_id = row[0]
        if not isinstance(account_id, str) or not account_id:
            continue
        candidate_nonce = expected_ring_nonce(time_ms, account_id, signing_key)
        if hmac.compare_digest(candidate_nonce, nonce):
            matched = True
    return matched


def delete_expired_unclaimed_ring_tokens(
    connection: Connection[tuple[object, ...]],
    now: datetime,
) -> int:
    """Delete unclaimed Ring tokens at or past their explicit expiration time."""
    rows = connection.execute(
        """
        DELETE FROM app.unclaimed_ring_tokens
        WHERE claimed_at IS NULL AND expires_at <= %s
        RETURNING ring_posted
        """,
        (now,),
    ).fetchall()
    abandoned = sum(row[0] is True for row in rows)
    if abandoned:
        logger.warning(
            "ring_app_integration_abandoned",
            extra={"posted_nonce_count": abandoned},
        )
    return len(rows)


def _token_row(row: tuple[object, ...]) -> UnclaimedRingToken:
    """Validate values returned from PostgreSQL without exposing ciphertext."""
    token_id, account_id, location_id, access_enc, refresh_enc, version, expiry, ring_posted = row
    if not isinstance(token_id, UUID):
        raise RuntimeError("Postgres returned an invalid unclaimed Ring token ID")
    if not isinstance(account_id, str) or not account_id:
        raise RuntimeError("Postgres returned an invalid Ring account ID")
    if location_id is not None and not isinstance(location_id, str):
        raise RuntimeError("Postgres returned an invalid Ring location ID")
    if not isinstance(access_enc, bytes) or not isinstance(refresh_enc, bytes):
        raise RuntimeError("Postgres returned invalid encrypted Ring tokens")
    if not isinstance(version, int) or not isinstance(expiry, datetime):
        raise RuntimeError("Postgres returned invalid Ring token metadata")
    if not isinstance(ring_posted, bool):
        raise RuntimeError("Postgres returned invalid Ring integration progress")
    return UnclaimedRingToken(
        id=token_id,
        ring_account_id=account_id,
        ring_location_id=location_id,
        access_token_enc=access_enc,
        refresh_token_enc=refresh_enc,
        key_version=version,
        access_expires_at=expiry,
        ring_posted=ring_posted,
    )
