"""MCP boundary for applying a persisted and approved change batch."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from psycopg import Connection

from suresight_core.authz.membership import verify_membership
from suresight_core.authz.session_tokens import SessionClaims, SessionIdentityError
from suresight_core.changes.application import AppliedChange, apply_confirmed_changes
from suresight_core.changes.confirmations import lock_pending_confirmation
from suresight_core.changes.contracts import (
    canonical_batch_hash,
    validate_change_batch,
)
from suresight_core.ring.crypto import TokenKeyring


def apply_approved_change_batch(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    confirmation_id: UUID,
    submitted_changes: Sequence[Mapping[str, object]],
    now: datetime,
    *,
    invitation_keyring: TokenKeyring | None = None,
    app_env: str = "production",
    staging_override: bool = False,
) -> tuple[AppliedChange, ...]:
    """Recheck current membership and the submitted batch before applying it."""
    with connection.transaction():
        verify_membership(connection, claims)
        confirmation = lock_pending_confirmation(connection, confirmation_id)
        if (
            claims.home_id != confirmation.home_id
            or claims.member_id != confirmation.actor_member_id
            or claims.user_id != confirmation.actor_user_id
            or claims.role != confirmation.actor_role
            or claims.can_look_in != confirmation.actor_can_look_in
            or claims.is_person_at_home != confirmation.actor_is_person_at_home
        ):
            raise SessionIdentityError("The confirmation does not belong to this verified session")
        validated = validate_change_batch(
            claims.role, submitted_changes, is_person_at_home=claims.is_person_at_home
        )
        if (
            canonical_batch_hash(validated) != confirmation.batch_hash
            or tuple(change.as_json() for change in validated) != confirmation.changes
        ):
            raise SessionIdentityError("The submitted change batch does not match its approval")
        return apply_confirmed_changes(
            connection,
            confirmation,
            now,
            invitation_keyring=invitation_keyring,
            request_id=claims.request_id,
            app_env=app_env,
            staging_override=staging_override,
        )
