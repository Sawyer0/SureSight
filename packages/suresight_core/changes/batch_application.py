"""Batch application for atomic confirmed change application."""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.billing.subscriptions import entitlement_allows_paid_features
from suresight_core.changes.application_errors import AppliedChange, ChangeApplicationError
from suresight_core.changes.change_audit import audit_change_rows
from suresight_core.changes.change_dispatch import apply_change
from suresight_core.changes.change_references import resolve_change_ref
from suresight_core.changes.change_undo import undo_change
from suresight_core.changes.change_values import (
    change_params,
    change_type,
    mapping_value,
    require_utc,
    string_param,
    string_value,
)
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.db.refs import allocate_short_ref
from suresight_core.jobs.ids import require_ulid
from suresight_core.ring.crypto import TokenKeyring


def apply_confirmed_changes(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    now: datetime,
    *,
    invitation_keyring: TokenKeyring | None = None,
    request_id: str | None = None,
    app_env: str = "production",
    staging_override: bool = False,
) -> tuple[AppliedChange, ...]:
    """Apply an approved confirmation once, with its audit rows in one transaction."""
    require_utc(now)
    if request_id is not None:
        request_id = require_ulid(request_id)
    with connection.transaction():
        pending_status = _lock_and_validate_approved_batch(connection, confirmation)
        existing = _existing_applied_batch(connection, confirmation, pending_status, now)
        if existing is not None:
            return existing
        _require_distinct_camera_settings_approval(connection, confirmation)
        _require_paid_entitlement_for_enabled_features(
            connection, confirmation, app_env=app_env, staging_override=staging_override
        )
        applied = _apply_batch_targets(
            connection,
            confirmation,
            now,
            invitation_keyring,
            request_id,
        )
        _mark_confirmation_applied(connection, confirmation, now)
        return applied


def _lock_and_validate_approved_batch(
    connection: Connection[tuple[object, ...]], confirmation: PendingConfirmation
) -> str:
    """Lock persisted approval state and verify its canonical change batch."""
    pending = connection.execute(
        """
        SELECT home_id, status, batch_hash, changes
        FROM app.pending_confirmations WHERE id = %s FOR UPDATE
        """,
        (confirmation.id,),
    ).fetchone()
    if pending is None or pending[0] != confirmation.home_id:
        raise ChangeApplicationError("NOT_FOUND", "The confirmation was not found in this home")
    pending_status = string_value(pending[1])
    if pending_status not in {"approved", "applied"}:
        raise ChangeApplicationError("CONFLICT", "The confirmation is not approved")
    if pending[2] != confirmation.batch_hash:
        raise ChangeApplicationError("CONFLICT", "The confirmation batch hash changed")
    raw_changes = pending[3]
    if not isinstance(raw_changes, list):
        raise ChangeApplicationError("CONFLICT", "The stored confirmation batch is invalid")
    stored_changes = tuple(mapping_value(change) for change in cast(list[object], raw_changes))
    stored_validated = tuple(
        ValidatedChange(change_type(change), dict(change_params(change)))
        for change in stored_changes
    )
    if (
        stored_changes != confirmation.changes
        or canonical_batch_hash(stored_validated) != confirmation.batch_hash
    ):
        raise ChangeApplicationError("CONFLICT", "The confirmation batch does not match its hash")
    return pending_status


def _require_paid_entitlement_for_enabled_features(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    *,
    app_env: str,
    staging_override: bool,
) -> None:
    """Prevent enabling paid camera automation after a home loses its entitlement."""
    needs_entitlement = False
    for change in confirmation.changes:
        kind = change_type(change)
        params = change_params(change)
        if kind == "set_watch":
            needs_entitlement = True
            break
        if kind == "undo" and _undo_reenables_paid_automation(
            connection, confirmation.home_id, string_param(params, "change_id")
        ):
            needs_entitlement = True
            break
        if kind == "set_camera_virtual_sensors" and (
            params.get("package_watch_enabled") is True or params.get("is_solar") is True
        ):
            needs_entitlement = True
            break
        if kind == "set_camera_event_checks" and (
            params.get("human_event_check_enabled") is True
            or params.get("vehicle_event_check_enabled") is True
        ):
            needs_entitlement = True
            break
        if (
            kind in {"set_camera_checks", "set_nightly_sweep", "set_storm_check"}
            and params.get("enabled") is True
        ):
            needs_entitlement = True
            break
    if not needs_entitlement:
        return
    row = connection.execute(
        "SELECT subscription_status FROM app.homes WHERE id = %s FOR SHARE",
        (confirmation.home_id,),
    ).fetchone()
    if row is None or not isinstance(row[0], str):
        raise ChangeApplicationError("NOT_FOUND", "The home subscription state was not found")
    if not entitlement_allows_paid_features(
        row[0], app_env=app_env, staging_override=staging_override
    ):
        raise ChangeApplicationError(
            "SUBSCRIPTION_INACTIVE", "Paid camera features require an active subscription"
        )


def _require_distinct_camera_settings_approval(
    connection: Connection[tuple[object, ...]], confirmation: PendingConfirmation
) -> None:
    """Recheck the independent actor required for access and resident changes."""
    access_change_types = {
        "invite_person_at_home",
        "invite_member",
        "set_manager",
        "set_person_at_home",
        "set_look_in_access",
        "set_camera_virtual_sensors",
        "set_camera_event_checks",
    }
    needs_independent_approval = any(
        change.get("type") in access_change_types | {"set_media_sharing"}
        for change in confirmation.changes
    )
    if not needs_independent_approval:
        return
    approver_ids = set(confirmation.required_approver_ids)
    approved_external_ids = set(confirmation.approved_by_ids) - {confirmation.actor_member_id}
    if not approver_ids or not (approver_ids - {confirmation.actor_member_id}).intersection(
        approved_external_ids
    ):
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "This change requires approval from a different member"
        )
    rows = connection.execute(
        """SELECT id, user_id, role, is_person_at_home FROM app.members
           WHERE home_id = %s AND id = ANY(%s) AND invite_status = 'accepted'
           FOR SHARE""",
        (confirmation.home_id, list(approver_ids)),
    ).fetchall()
    is_media_change = any(
        change.get("type") == "set_media_sharing" for change in confirmation.changes
    )
    is_access_change = any(
        change.get("type") in access_change_types for change in confirmation.changes
    )
    external_approvers = [row for row in rows if row[0] != confirmation.actor_member_id]
    invalid_approver = any(
        row[1] == confirmation.actor_user_id
        or (is_access_change and row[2] not in {"holder", "manager"})
        or (is_media_change and row[3] is not True)
        for row in external_approvers
    )
    if {row[0] for row in rows} != approver_ids or not external_approvers or invalid_approver:
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "This change requires a different active eligible approver"
        )


def _undo_reenables_paid_automation(
    connection: Connection[tuple[object, ...]], home_id: UUID, change_ref: str
) -> bool:
    """Identify reversals whose before-snapshot turns camera automation back on."""
    row = connection.execute(
        "SELECT change_type, detail FROM app.change_log "
        "WHERE home_id = %s AND short_ref = %s FOR SHARE",
        (home_id, change_ref),
    ).fetchone()
    if row is None or not isinstance(row[0], str):
        raise ChangeApplicationError("NOT_FOUND", "The change selected for undo was not found")
    enabled_fields = {
        "set_camera_checks": ("checks_enabled",),
        "set_camera_virtual_sensors": ("package_watch_enabled", "is_solar"),
        "set_camera_event_checks": (
            "human_event_check_enabled",
            "vehicle_event_check_enabled",
        ),
        "set_nightly_sweep": ("nightly_sweep_enabled",),
        "set_storm_check": ("storm_check_enabled",),
    }.get(row[0])
    if enabled_fields is None:
        return False
    detail = mapping_value(row[1])
    targets = detail.get("targets")
    if not isinstance(targets, list):
        raise ChangeApplicationError("CONFLICT", "The selected change snapshot is invalid")
    for target_value in cast(list[object], targets):
        target = mapping_value(target_value)
        before_value = target.get("before")
        if before_value is None:
            continue
        before = mapping_value(before_value)
        if any(before.get(field) is True for field in enabled_fields):
            return True
    return False


def _existing_applied_batch(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    pending_status: str,
    now: datetime,
) -> tuple[AppliedChange, ...] | None:
    """Return an existing complete audit batch or reject partial/missing state."""
    existing = audit_change_rows(connection, confirmation.id)
    if existing:
        expected_types = {change_type(change) for change in confirmation.changes}
        if {item.change_type for item in existing} != expected_types:
            raise ChangeApplicationError("CONFLICT", "The confirmation has a partial audit batch")
        if pending_status == "approved":
            _mark_confirmation_applied(connection, confirmation, now)
        return existing
    if pending_status == "applied":
        raise ChangeApplicationError("CONFLICT", "An applied confirmation has no audit rows")
    return None


def _apply_batch_targets(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    now: datetime,
    invitation_keyring: TokenKeyring | None,
    request_id: str | None,
) -> tuple[AppliedChange, ...]:
    """Apply each confirmed type and append its immutable audit snapshot."""
    applied: list[AppliedChange] = []
    for change in confirmation.changes:
        kind = change_type(change)
        params = change_params(change)
        if kind == "undo":
            source_id = resolve_change_ref(
                connection, confirmation.home_id, string_param(params, "change_id")
            )
            applied.append(undo_change(connection, confirmation, source_id, now))
            continue
        snapshots, reversible = apply_change(
            connection,
            confirmation=confirmation,
            kind=kind,
            params=params,
            now=now,
            invitation_keyring=invitation_keyring,
            request_id=request_id,
        )
        applied.append(_insert_change_log(connection, confirmation, kind, snapshots, reversible))
    return tuple(applied)


def _insert_change_log(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    kind: str,
    snapshots: list[dict[str, object]],
    reversible: bool,
) -> AppliedChange:
    """Allocate an audit ref and append one immutable application record."""
    entry_id = uuid4()
    short_ref = allocate_short_ref(connection, confirmation.home_id, "change")
    connection.execute(
        """
        INSERT INTO app.change_log (
            id, home_id, short_ref, confirmation_id, actor_member_id,
            actor_role, actor_is_person_at_home, change_type, detail
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            entry_id,
            confirmation.home_id,
            short_ref,
            confirmation.id,
            confirmation.actor_member_id,
            confirmation.actor_role,
            confirmation.actor_is_person_at_home,
            kind,
            Jsonb({"targets": snapshots, "reversible": reversible}),
        ),
    )
    return AppliedChange(entry_id, short_ref, kind)


def _mark_confirmation_applied(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    now: datetime,
) -> None:
    """Transition a locked approved confirmation after all target writes succeed."""
    updated = connection.execute(
        "UPDATE app.pending_confirmations SET status = 'applied', updated_at = %s "
        "WHERE id = %s AND status = 'approved'",
        (now, confirmation.id),
    )
    if updated.rowcount != 1:
        raise ChangeApplicationError("CONFLICT", "The confirmation changed during application")
