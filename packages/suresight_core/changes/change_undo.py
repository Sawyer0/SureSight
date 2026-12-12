"""Change undo for atomic confirmed change application."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.changes.application_errors import AppliedChange, ChangeApplicationError
from suresight_core.changes.change_values import (
    change_params,
    change_type,
    mapping_value,
    require_utc,
    string_value,
    uuid_value,
)
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.changes.undo_targets import restore_snapshot
from suresight_core.db.refs import allocate_short_ref


def undo_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    change_id: UUID,
    now: datetime,
) -> AppliedChange:
    """Restore a supported change from its before snapshot and append a reversal."""
    require_utc(now)
    with connection.transaction():
        raw_changes = _lock_undo_confirmation(connection, confirmation)
        existing = _existing_undo_change(connection, confirmation, change_id)
        if existing is not None:
            return existing
        return _restore_approved_change(
            connection,
            confirmation,
            raw_changes,
            change_id,
            now,
        )


def _lock_undo_confirmation(
    connection: Connection[tuple[object, ...]], confirmation: PendingConfirmation
) -> list[object]:
    """Lock and validate the approved undo confirmation before target access."""
    pending = connection.execute(
        """
        SELECT home_id, status, batch_hash, changes
        FROM app.pending_confirmations WHERE id = %s FOR UPDATE
        """,
        (confirmation.id,),
    ).fetchone()
    if pending is None or pending[0] != confirmation.home_id:
        raise ChangeApplicationError("NOT_FOUND", "The confirmation was not found in this home")
    if string_value(pending[1]) not in {"approved", "applied"}:
        raise ChangeApplicationError("CONFLICT", "The confirmation is not approved")
    if pending[2] != confirmation.batch_hash or not isinstance(pending[3], list):
        raise ChangeApplicationError("CONFLICT", "The stored confirmation batch is invalid")
    raw_changes = cast(list[object], pending[3])
    stored_changes = tuple(mapping_value(change) for change in raw_changes)
    stored_validated = tuple(
        ValidatedChange(change_type(change), dict(change_params(change)))
        for change in stored_changes
    )
    if (
        stored_changes != confirmation.changes
        or canonical_batch_hash(stored_validated) != confirmation.batch_hash
    ):
        raise ChangeApplicationError("CONFLICT", "The confirmation batch does not match its hash")
    approved_refs = {
        change_params(mapping_value(change)).get("change_id")
        for change in raw_changes
        if change_type(mapping_value(change)) == "undo"
    }
    if not approved_refs:
        raise ChangeApplicationError("CONFLICT", "The approved batch does not name a change")
    return raw_changes


def _existing_undo_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    change_id: UUID,
) -> AppliedChange | None:
    """Return an existing reversal when it targets the requested source row."""
    existing = connection.execute(
        """
        SELECT id, short_ref, reverses_change_id
        FROM app.change_log
        WHERE confirmation_id = %s AND change_type = 'undo'
        FOR UPDATE
        """,
        (confirmation.id,),
    ).fetchone()
    if existing is None:
        return None
    if existing[2] != change_id:
        raise ChangeApplicationError("CONFLICT", "The confirmation reverses a different change")
    return AppliedChange(uuid_value(existing[0]), string_value(existing[1]), "undo")


def _restore_approved_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    raw_changes: list[object],
    change_id: UUID,
    now: datetime,
) -> AppliedChange:
    """Validate source eligibility, restore its snapshots, and append one reversal row."""
    source = _load_undo_source(connection, confirmation.home_id, raw_changes, change_id)
    reversed_targets = _restore_undo_targets(
        connection, confirmation.home_id, source["detail"], now
    )
    reversal_id = uuid4()
    short_ref = allocate_short_ref(connection, confirmation.home_id, "change")
    connection.execute(
        """
        INSERT INTO app.change_log (
            id, home_id, short_ref, confirmation_id, actor_member_id,
            actor_role, actor_is_person_at_home, change_type, detail, reverses_change_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'undo', %s, %s)
        """,
        (
            reversal_id,
            confirmation.home_id,
            short_ref,
            confirmation.id,
            confirmation.actor_member_id,
            confirmation.actor_role,
            confirmation.actor_is_person_at_home,
            Jsonb(
                {
                    "targets": reversed_targets,
                    "reversible": False,
                    "reverses_change_id": str(change_id),
                }
            ),
            change_id,
        ),
    )
    return AppliedChange(reversal_id, short_ref, "undo")


def _load_undo_source(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    raw_changes: list[object],
    change_id: UUID,
) -> dict[str, object]:
    """Load and validate the source row named by the approved human reference."""
    source = connection.execute(
        """
        SELECT change.home_id, change.change_type, change.detail, change.short_ref,
               EXISTS (
                   SELECT 1 FROM app.change_log reversal
                   WHERE reversal.reverses_change_id = change.id
               )
        FROM app.change_log AS change
        WHERE change.id = %s
        FOR UPDATE
        """,
        (change_id,),
    ).fetchone()
    if source is None or source[0] != home_id:
        raise ChangeApplicationError("NOT_FOUND", "The change is not in this home")
    source_ref = string_value(source[3])
    approved_refs = {
        change_params(mapping_value(change)).get("change_id")
        for change in raw_changes
        if change_type(mapping_value(change)) == "undo"
    }
    if source_ref not in approved_refs:
        raise ChangeApplicationError("CONFLICT", "The approved batch does not name this change")
    if string_value(source[1]) in {"undo", "export_data", "delete_all_data"}:
        raise ChangeApplicationError("NOT_REVERSIBLE", "This change cannot be undone")
    if source[4] is True:
        raise ChangeApplicationError("CONFLICT", "This change has already been undone")
    detail = mapping_value(source[2])
    if detail.get("reversible") is not True:
        raise ChangeApplicationError("NOT_REVERSIBLE", "This change cannot be undone")
    return {"detail": detail, "change_type": string_value(source[1]), "short_ref": source_ref}


def _restore_undo_targets(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    detail_value: object,
    now: datetime,
) -> list[dict[str, object]]:
    """Restore all recorded targets in reverse mutation order."""
    targets = mapping_value(detail_value).get("targets")
    if not isinstance(targets, list) or not targets:
        raise ChangeApplicationError("CONFLICT", "The change has no reversible target snapshot")
    return [
        restore_snapshot(connection, home_id, mapping_value(target), now)
        for target in reversed(cast(list[object], targets))
    ]
