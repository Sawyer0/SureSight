"""Invitation changes for atomic confirmed change application."""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_audit import (
    redact_invitation_envelope,
    row_to_mapping,
    snapshot_row,
)
from suresight_core.changes.change_values import require_utc
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.db.refs import allocate_short_ref
from suresight_core.db.usage_counters import consume_daily_usage
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring, encrypt_invitation_token


def clear_invitation_delivery_secret(
    connection: Connection[tuple[object, ...]], invitation_id: UUID, now: datetime
) -> bool:
    """Clear one delivered invitation envelope; return false when already clear."""
    require_utc(now)
    row = connection.execute(
        """
        UPDATE app.member_invitations
        SET token_enc = NULL, updated_at = %s
        WHERE id = %s AND token_enc IS NOT NULL
        RETURNING id
        """,
        (now, invitation_id),
    ).fetchone()
    if row is not None:
        return True
    exists = connection.execute(
        "SELECT 1 FROM app.member_invitations WHERE id = %s",
        (invitation_id,),
    ).fetchone()
    if exists is None:
        raise ChangeApplicationError("NOT_FOUND", "The invitation does not exist")
    return False


def create_invitation(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    role: str,
    is_person_at_home: bool,
    now: datetime,
    keyring: TokenKeyring | None,
    request_id: str | None = None,
) -> list[dict[str, object]]:
    if keyring is None:
        raise ChangeApplicationError(
            "CONFIGURATION", "Invitation delivery requires the configured token keyring"
        )
    home_row = connection.execute(
        "SELECT timezone FROM app.homes WHERE id = %s",
        (confirmation.home_id,),
    ).fetchone()
    if home_row is None or not isinstance(home_row[0], str):
        raise ChangeApplicationError("NOT_FOUND", "The home does not exist")
    consume_daily_usage(
        connection,
        confirmation.home_id,
        confirmation.actor_member_id,
        "invite_link",
        now,
        home_row[0],
    )
    member_id = uuid4()
    member_short_ref = allocate_short_ref(connection, confirmation.home_id, "member")
    member_row = connection.execute(
        """
        INSERT INTO app.members (
            id, home_id, short_ref, display_name, role, is_person_at_home, invite_status, gets,
            escalation_rank, can_look_in
        ) VALUES (%s, %s, %s, %s, %s, %s, 'pending', %s, %s, %s)
        RETURNING to_jsonb(members)
        """,
        (
            member_id,
            confirmation.home_id,
            member_short_ref,
            params["name"],
            role,
            is_person_at_home,
            cast(list[str], params.get("gets", ["emergencies"])),
            params.get("escalation_rank"),
            params.get("can_look_in", False),
        ),
    ).fetchone()
    if member_row is None:
        raise RuntimeError("Postgres did not return the invited member")

    invitation_id = uuid4()
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
    key_version, encrypted_token = encrypt_invitation_token(keyring, invitation_id, raw_token)
    contact = params.get("phone") or params.get("email")
    invitation_row = connection.execute(
        """
        INSERT INTO app.member_invitations (
            id, home_id, member_id, contact, token_hash, token_key_version, token_enc, expires_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING to_jsonb(member_invitations)
        """,
        (
            invitation_id,
            confirmation.home_id,
            member_id,
            contact,
            token_hash,
            key_version,
            encrypted_token,
            now + timedelta(days=7),
        ),
    ).fetchone()
    if invitation_row is None:
        raise RuntimeError("Postgres did not return the member invitation")
    enqueue_worker_job(
        connection,
        kind="member_invitation",
        home_id=confirmation.home_id,
        idempotency_key=f"member-invitation:{invitation_id}",
        payload={"invitation_id": str(invitation_id)},
        run_at=now,
        request_id=request_id if request_id is not None else new_ulid(),
    )
    return [
        snapshot_row("members", member_id, None, row_to_mapping(member_row[0])),
        snapshot_row(
            "member_invitations",
            invitation_id,
            None,
            redact_invitation_envelope(row_to_mapping(invitation_row[0])),
        ),
    ]
