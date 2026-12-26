"""Persist locally verified Ring account claims and initial camera mappings."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import DiscoveredCamera
from suresight_core.ring.linking import SyncedCamera, sync_devices
from suresight_core.ring.oauth import UnclaimedRingToken


@dataclass(frozen=True, slots=True)
class RingLinkClaimContext:
    """Validated database values needed before making Ring API calls."""

    token: UnclaimedRingToken
    link_id: UUID
    owner_email: str


@dataclass(frozen=True, slots=True)
class RingLinkClaimPersistence:
    """All verified and pre-fetched data for one atomic local Ring claim."""

    home_id: UUID
    user_id: UUID
    context: RingLinkClaimContext
    location_id: str
    access_envelope: bytes
    refresh_envelope: bytes
    key_version: int
    access_expires_at: datetime
    camera_ids: frozenset[str]
    cameras: tuple[DiscoveredCamera, ...]
    client: RingClient | None
    now: datetime
    nonce: str


def load_ring_link_claim_context(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    user_id: UUID,
    token: UnclaimedRingToken,
) -> RingLinkClaimContext:
    """Validate the staged account and holder identity in a short transaction."""
    with connection.transaction():
        home = connection.execute(
            """
            SELECT users.email FROM app.homes AS homes
            JOIN app.users AS users ON users.id = homes.holder_user_id
            WHERE homes.id = %s AND homes.holder_user_id = %s
            FOR SHARE OF homes, users
            """,
            (home_id, user_id),
        ).fetchone()
        if home is None:
            raise SureSightError("FORBIDDEN_ROLE", "The verified user does not own this home")
        if not isinstance(home[0], str) or not home[0]:
            raise SureSightError("CONFLICT", "The home owner needs a verified email address")
        existing = connection.execute(
            "SELECT id, status, ring_account_id FROM app.ring_links WHERE home_id = %s",
            (home_id,),
        ).fetchone()
        if existing is None:
            link_id = uuid4()
        else:
            existing_id, status, existing_account_id = existing
            if (
                not isinstance(existing_id, UUID)
                or not isinstance(status, str)
                or not isinstance(existing_account_id, str)
            ):
                raise RuntimeError("Postgres returned an invalid Ring link identity")
            if status == "active":
                if existing_account_id != token.ring_account_id:
                    raise SureSightError(
                        "RING_ACCOUNT_MISMATCH",
                        "This home is linked to a different Ring account",
                    )
                raise SureSightError(
                    "RING_LINK_ALREADY_ACTIVE", "This home already has an active Ring link"
                )
            link_id = existing_id
        return RingLinkClaimContext(token=token, link_id=link_id, owner_email=home[0])


def persist_ring_link_claim(
    connection: Connection[tuple[object, ...]],
    claim: RingLinkClaimPersistence,
) -> tuple[tuple[SyncedCamera, ...], int]:
    """Atomically claim tokens, sync cameras, and queue Ring completion."""
    with connection.transaction():
        _verify_owner(connection, claim.home_id, claim.user_id)
        ring_posted = _claim_token(connection, claim.context, claim.location_id, claim.now)
        _ensure_location_available(connection, claim.home_id, claim.location_id)
        _upsert_ring_link(connection, claim)
        synced = sync_devices(
            connection,
            claim.context.link_id,
            claim.client,
            claim.camera_ids,
            claim.now,
            discovered_cameras=claim.cameras,
        )
        job_id = enqueue_worker_job(
            connection,
            kind="ring_integration_completion",
            payload={
                "ring_link_id": str(claim.context.link_id),
                "account_identifier": mask_account_identifier(claim.context.owner_email),
                "nonce": claim.nonce,
                "ring_posted": ring_posted,
            },
            run_at=claim.now,
            home_id=claim.home_id,
            idempotency_key=(
                f"ring-integration-completion:{claim.context.link_id}:{claim.now.isoformat()}"
            ),
            max_attempts=5,
        )
        return synced, job_id


def mask_account_identifier(email: str) -> str:
    """Keep the domain and at most the first local-part character for Ring."""
    local_part, separator, domain = email.partition("@")
    if not separator or not local_part or not domain or "@" in domain:
        raise ValueError("Partner account email is invalid")
    return f"{local_part[0]}***@{domain}"


def _claim_token(
    connection: Connection[tuple[object, ...]],
    context: RingLinkClaimContext,
    location_id: str,
    now: datetime,
) -> bool:
    """Claim exactly one unexpired staged token row inside the outer transaction."""
    row = connection.execute(
        """
        UPDATE app.unclaimed_ring_tokens
        SET claimed_at = %s, ring_location_id = %s
        WHERE id = %s AND claimed_at IS NULL AND expires_at > %s
          AND (ring_post_lease_id IS NULL OR ring_post_lease_until <= %s)
        RETURNING ring_account_id, ring_posted
        """,
        (now, location_id, context.token.id, now, now),
    ).fetchone()
    if row is None or row[0] != context.token.ring_account_id:
        raise SureSightError("CONFLICT", "Ring account was already claimed or expired")
    if not isinstance(row[1], bool):
        raise RuntimeError("Postgres returned invalid Ring integration progress")
    return row[1]


def _ensure_location_available(
    connection: Connection[tuple[object, ...]], home_id: UUID, location_id: str
) -> None:
    """Reject a Ring location already assigned to a different home."""
    row = connection.execute(
        "SELECT home_id FROM app.ring_links WHERE ring_location_id = %s FOR UPDATE",
        (location_id,),
    ).fetchone()
    if row is not None and row[0] != home_id:
        raise SureSightError("CONFLICT", "This Ring location is already linked to another home")


def _upsert_ring_link(
    connection: Connection[tuple[object, ...]],
    claim: RingLinkClaimPersistence,
) -> None:
    """Insert a first link or reactivate the existing inactive home link."""
    existing = connection.execute(
        "SELECT id, status FROM app.ring_links WHERE home_id = %s FOR UPDATE",
        (claim.home_id,),
    ).fetchone()
    if existing is not None:
        existing_id, status = existing
        if existing_id != claim.context.link_id:
            raise SureSightError("CONFLICT", "The Ring link changed during linking")
        if status == "active":
            raise SureSightError(
                "RING_LINK_ALREADY_ACTIVE", "This home already has an active Ring link"
            )
        connection.execute(
            """
            UPDATE app.ring_links
            SET ring_account_id = %s, ring_location_id = %s, status = 'active',
                access_token_enc = %s, refresh_token_enc = %s, key_version = %s,
                access_expires_at = %s, last_refreshed_at = %s, last_error = NULL,
                updated_at = %s
            WHERE id = %s
            """,
            (
                claim.context.token.ring_account_id,
                claim.location_id,
                claim.access_envelope,
                claim.refresh_envelope,
                claim.key_version,
                claim.access_expires_at,
                claim.now,
                claim.now,
                claim.context.link_id,
            ),
        )
        return
    connection.execute(
        """
        INSERT INTO app.ring_links (
            id, home_id, ring_account_id, ring_location_id, status,
            access_token_enc, refresh_token_enc, key_version,
            access_expires_at, last_refreshed_at, created_at, updated_at
        ) VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            claim.context.link_id,
            claim.home_id,
            claim.context.token.ring_account_id,
            claim.location_id,
            claim.access_envelope,
            claim.refresh_envelope,
            claim.key_version,
            claim.access_expires_at,
            claim.now,
            claim.now,
            claim.now,
        ),
    )


def _verify_owner(connection: Connection[tuple[object, ...]], home_id: UUID, user_id: UUID) -> None:
    """Revalidate the holder before mutating a Ring link."""
    row = connection.execute(
        "SELECT 1 FROM app.homes WHERE id = %s AND holder_user_id = %s FOR UPDATE",
        (home_id, user_id),
    ).fetchone()
    if row is None:
        raise SureSightError("FORBIDDEN_ROLE", "The verified user does not own this home")
