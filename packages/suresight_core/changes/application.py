"""Atomic target-row application and immutable change-log reversal."""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from suresight_core.changes.confirmations import PendingConfirmation
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.db.refs import allocate_short_ref
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring, encrypt_invitation_token

_RESTORABLE_FIELDS: dict[str, set[str]] = {
    "homes": {
        "checkin_days",
        "checkin_enabled",
        "checkin_time_local",
        "checkin_channel",
        "checkin_wait_minutes",
        "media_sharing_enabled",
        "media_photos_enabled",
        "media_clips_enabled",
        "away_until",
        "away_note",
        "look_in_paused",
        "nightly_sweep_enabled",
        "nightly_sweep_time_local",
        "nightly_sweep_notify_member_ids",
        "storm_check_enabled",
        "storm_check_notify_member_ids",
        "zip_code",
    },
    "members": {
        "gets",
        "escalation_rank",
        "role",
        "invite_status",
        "can_look_in",
        "channels",
        "quiet_hours",
    },
    "devices": {"checks_enabled"},
    "watches": {
        "device_id",
        "created_by_member_id",
        "question",
        "crop_bbox",
        "last_crop_digest",
        "one_time",
        "status",
        "expires_at",
        "last_checked_at",
        "at_times",
        "every_minutes",
        "notify_member_ids",
    },
    "member_invitations": {"member_id", "contact", "token_hash", "status", "expires_at"},
    "data_exports": {
        "requested_by_member_id",
        "confirmation_id",
        "status",
        "object_key",
        "expires_at",
    },
}
_RESTORABLE_TABLES = frozenset(_RESTORABLE_FIELDS)


class ChangeApplicationError(SureSightError):
    """A confirmed change cannot be applied or reversed safely."""

    def __init__(self, code: str, message: str) -> None:
        """Create a stable domain error for a failed target mutation."""
        super().__init__(code, message)


@dataclass(frozen=True, slots=True)
class AppliedChange:
    """Immutable audit reference returned after a batch is applied."""

    id: UUID
    short_ref: str
    change_type: str


def apply_confirmed_changes(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    now: datetime,
    *,
    invitation_keyring: TokenKeyring | None = None,
) -> tuple[AppliedChange, ...]:
    """Apply an approved confirmation once, with its audit rows in one transaction."""
    _require_utc(now)
    with connection.transaction():
        pending_status = _lock_and_validate_approved_batch(connection, confirmation)
        existing = _existing_applied_batch(connection, confirmation, pending_status, now)
        if existing is not None:
            return existing
        applied = _apply_batch_targets(
            connection,
            confirmation,
            now,
            invitation_keyring,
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
    pending_status = _as_str(pending[1])
    if pending_status not in {"approved", "applied"}:
        raise ChangeApplicationError("CONFLICT", "The confirmation is not approved")
    if pending[2] != confirmation.batch_hash:
        raise ChangeApplicationError("CONFLICT", "The confirmation batch hash changed")
    raw_changes = pending[3]
    if not isinstance(raw_changes, list):
        raise ChangeApplicationError("CONFLICT", "The stored confirmation batch is invalid")
    stored_changes = tuple(_as_mapping(change) for change in cast(list[object], raw_changes))
    stored_validated = tuple(
        ValidatedChange(_change_type(change), dict(_change_params(change)))
        for change in stored_changes
    )
    if (
        stored_changes != confirmation.changes
        or canonical_batch_hash(stored_validated) != confirmation.batch_hash
    ):
        raise ChangeApplicationError("CONFLICT", "The confirmation batch does not match its hash")
    return pending_status


def _existing_applied_batch(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    pending_status: str,
    now: datetime,
) -> tuple[AppliedChange, ...] | None:
    """Return an existing complete audit batch or reject partial/missing state."""
    existing = _audit_rows(connection, confirmation.id)
    if existing:
        expected_types = {_change_type(change) for change in confirmation.changes}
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
) -> tuple[AppliedChange, ...]:
    """Apply each confirmed type and append its immutable audit snapshot."""
    applied: list[AppliedChange] = []
    for change in confirmation.changes:
        kind = _change_type(change)
        params = _change_params(change)
        if kind == "undo":
            source_id = resolve_change_ref(
                connection, confirmation.home_id, _str(params, "change_id")
            )
            applied.append(undo_change(connection, confirmation, source_id, now))
            continue
        snapshots, reversible = _apply_one(
            connection,
            confirmation=confirmation,
            kind=kind,
            params=params,
            now=now,
            invitation_keyring=invitation_keyring,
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
            id, home_id, short_ref, confirmation_id, actor_member_id, change_type, detail
        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            entry_id,
            confirmation.home_id,
            short_ref,
            confirmation.id,
            confirmation.actor_member_id,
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


def undo_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    change_id: UUID,
    now: datetime,
) -> AppliedChange:
    """Restore a supported change from its before snapshot and append a reversal."""
    _require_utc(now)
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
    if _as_str(pending[1]) not in {"approved", "applied"}:
        raise ChangeApplicationError("CONFLICT", "The confirmation is not approved")
    if pending[2] != confirmation.batch_hash or not isinstance(pending[3], list):
        raise ChangeApplicationError("CONFLICT", "The stored confirmation batch is invalid")
    raw_changes = cast(list[object], pending[3])
    stored_changes = tuple(_as_mapping(change) for change in raw_changes)
    stored_validated = tuple(
        ValidatedChange(_change_type(change), dict(_change_params(change)))
        for change in stored_changes
    )
    if (
        stored_changes != confirmation.changes
        or canonical_batch_hash(stored_validated) != confirmation.batch_hash
    ):
        raise ChangeApplicationError("CONFLICT", "The confirmation batch does not match its hash")
    approved_refs = {
        _change_params(_as_mapping(change)).get("change_id")
        for change in raw_changes
        if _change_type(_as_mapping(change)) == "undo"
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
    return AppliedChange(_as_uuid(existing[0]), _as_str(existing[1]), "undo")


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
            change_type, detail, reverses_change_id
        ) VALUES (%s, %s, %s, %s, %s, 'undo', %s, %s)
        """,
        (
            reversal_id,
            confirmation.home_id,
            short_ref,
            confirmation.id,
            confirmation.actor_member_id,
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
    source_ref = _as_str(source[3])
    approved_refs = {
        _change_params(_as_mapping(change)).get("change_id")
        for change in raw_changes
        if _change_type(_as_mapping(change)) == "undo"
    }
    if source_ref not in approved_refs:
        raise ChangeApplicationError("CONFLICT", "The approved batch does not name this change")
    if _as_str(source[1]) in {"undo", "export_data", "delete_all_data"}:
        raise ChangeApplicationError("NOT_REVERSIBLE", "This change cannot be undone")
    if source[4] is True:
        raise ChangeApplicationError("CONFLICT", "This change has already been undone")
    detail = _as_mapping(source[2])
    if detail.get("reversible") is not True:
        raise ChangeApplicationError("NOT_REVERSIBLE", "This change cannot be undone")
    return {"detail": detail, "change_type": _as_str(source[1]), "short_ref": source_ref}


def _restore_undo_targets(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    detail_value: object,
    now: datetime,
) -> list[dict[str, object]]:
    """Restore all recorded targets in reverse mutation order."""
    targets = _as_mapping(detail_value).get("targets")
    if not isinstance(targets, list) or not targets:
        raise ChangeApplicationError("CONFLICT", "The change has no reversible target snapshot")
    return [
        _restore_snapshot(connection, home_id, _as_mapping(target), now)
        for target in reversed(cast(list[object], targets))
    ]


def resolve_change_ref(
    connection: Connection[tuple[object, ...]], home_id: UUID, change_ref: str
) -> UUID:
    """Resolve one caller-visible ``ch-*`` reference inside its home."""
    row = connection.execute(
        "SELECT id FROM app.change_log WHERE home_id = %s AND short_ref = %s",
        (home_id, change_ref),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise ChangeApplicationError("NOT_FOUND", "The change reference is not in this home")
    return row[0]


def clear_invitation_delivery_secret(
    connection: Connection[tuple[object, ...]], invitation_id: UUID, now: datetime
) -> bool:
    """Clear one delivered invitation envelope; return false when already clear."""
    _require_utc(now)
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


def _apply_one(
    connection: Connection[tuple[object, ...]],
    *,
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
    invitation_keyring: TokenKeyring | None,
) -> tuple[list[dict[str, object]], bool]:
    member_result = _apply_member_change(
        connection, confirmation, kind, params, now, invitation_keyring
    )
    if member_result is not None:
        return member_result
    home_result = _apply_home_change(connection, confirmation.home_id, kind, params, now)
    if home_result is not None:
        return home_result
    device_result = _apply_device_change(connection, confirmation, kind, params, now)
    if device_result is not None:
        return device_result
    if kind == "export_data":
        return _create_export(connection, confirmation, now), False
    if kind == "delete_all_data":
        return _queue_ring_unlink(connection, confirmation, params, now), False
    raise ChangeApplicationError("VALIDATION", "The change type has no V1 target handler")


def _apply_member_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
    invitation_keyring: TokenKeyring | None,
) -> tuple[list[dict[str, object]], bool] | None:
    if kind == "invite_person_at_home":
        return (
            _create_invitation(
                connection, confirmation, params, "person_at_home", now, invitation_keyring
            ),
            True,
        )
    if kind == "invite_member":
        return (
            _create_invitation(
                connection, confirmation, params, "circle_member", now, invitation_keyring
            ),
            True,
        )
    if kind == "update_member":
        return _update_member(connection, confirmation.home_id, params, now), True
    if kind == "remove_member":
        target_id = _resolve_action_member(connection, confirmation, params, self_only=False)
        return _update_member_fields(
            connection,
            confirmation.home_id,
            target_id,
            "members",
            {"invite_status": "revoked"},
            excluded_roles={"holder"},
            now=now,
        ), True
    if kind == "set_manager":
        member_id = _resolve_member(connection, confirmation.home_id, _str(params, "member_id"))
        is_manager = _boolean(params, "is_manager")
        return _set_manager(connection, confirmation.home_id, member_id, is_manager, now), True
    if kind == "set_escalation_order":
        return _set_escalation_order(connection, confirmation.home_id, params, now), True
    if kind == "set_daily_check_in":
        return _set_daily_check_in(connection, confirmation.home_id, params, now), True
    if kind == "set_look_in_access":
        return _update_member_fields(
            connection,
            confirmation.home_id,
            _resolve_member(connection, confirmation.home_id, _str(params, "member_id")),
            "members",
            {"can_look_in": _boolean(params, "allowed")},
            excluded_roles={"holder", "person_at_home"} if _boolean(params, "allowed") else set(),
            now=now,
        ), True
    if kind == "set_alert_preferences":
        target_id = _resolve_action_member(connection, confirmation, params, self_only=True)
        return _update_member_fields(
            connection,
            confirmation.home_id,
            target_id,
            "members",
            {
                "channels": cast(list[str], params["channels"]),
                "quiet_hours": params["quiet_hours"],
            },
            now=now,
        ), True
    return None


def _resolve_action_member(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    *,
    self_only: bool,
) -> UUID:
    target_id = _resolve_member(connection, confirmation.home_id, _str(params, "member_id"))
    if target_id != confirmation.actor_member_id and (
        self_only or confirmation.actor_role not in {"holder", "manager"}
    ):
        action = "change their own alert preferences" if self_only else "remove themselves"
        raise ChangeApplicationError("FORBIDDEN_ROLE", f"Members can only {action}")
    return target_id


def _apply_home_change(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
) -> tuple[list[dict[str, object]], bool] | None:
    if kind == "set_look_in_pause":
        return _update_home(
            connection, home_id, {"look_in_paused": _boolean(params, "paused")}, now
        ), True
    if kind == "set_media_sharing":
        photos = _boolean(params, "photos")
        clips = _boolean(params, "clips")
        return _update_home(
            connection,
            home_id,
            {
                "media_sharing_enabled": photos or clips,
                "media_photos_enabled": photos,
                "media_clips_enabled": clips,
            },
            now,
        ), True
    if kind == "set_away":
        return _update_home(
            connection,
            home_id,
            {"until": params.get("until"), "note": params.get("note")},
            now,
            include={"until", "note"},
            field_names={"until": "away_until", "note": "away_note"},
        ), True
    if kind == "set_nightly_sweep":
        updates: dict[str, object] = {
            "nightly_sweep_enabled": _boolean(params, "enabled"),
            "nightly_sweep_notify_member_ids": [
                _uuid_from_text(item) for item in _string_list(params, "notify")
            ],
        }
        if "time" in params:
            updates["nightly_sweep_time_local"] = params["time"]
        return _update_home(connection, home_id, updates, now), True
    if kind == "set_storm_check":
        updates = {
            "storm_check_enabled": _boolean(params, "enabled"),
            "storm_check_notify_member_ids": [
                _uuid_from_text(item) for item in _string_list(params, "notify")
            ],
        }
        if "zip" in params:
            updates["zip_code"] = params["zip"]
        return _update_home(connection, home_id, updates, now), True
    return None


def _apply_device_change(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    kind: str,
    params: Mapping[str, object],
    now: datetime,
) -> tuple[list[dict[str, object]], bool] | None:
    if kind == "set_camera_checks":
        device_id = _resolve_device(connection, confirmation.home_id, _str(params, "device_id"))
        return _update_device(
            connection, confirmation.home_id, device_id, _boolean(params, "enabled"), now
        ), True
    if kind == "set_watch":
        return _create_watch(connection, confirmation, params, now), True
    if kind == "undo":
        raise ChangeApplicationError("INVALID_FLOW", "Undo must use undo_change with its source ID")
    return None


def _create_invitation(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    role: str,
    now: datetime,
    keyring: TokenKeyring | None,
) -> list[dict[str, object]]:
    if keyring is None:
        raise ChangeApplicationError(
            "CONFIGURATION", "Invitation delivery requires the configured token keyring"
        )
    member_id = uuid4()
    member_short_ref = allocate_short_ref(connection, confirmation.home_id, "member")
    member_row = connection.execute(
        """
        INSERT INTO app.members (
            id, home_id, short_ref, display_name, role, invite_status, gets,
            escalation_rank, can_look_in
        ) VALUES (%s, %s, %s, %s, %s, 'pending', %s, %s, %s)
        RETURNING to_jsonb(members)
        """,
        (
            member_id,
            confirmation.home_id,
            member_short_ref,
            params["name"],
            role,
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
        request_id=new_ulid(),
    )
    return [
        _snapshot("members", member_id, None, _row_json(member_row[0])),
        _snapshot(
            "member_invitations",
            invitation_id,
            None,
            _redact_invitation_envelope(_row_json(invitation_row[0])),
        ),
    ]


def _update_member(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    fields: dict[str, object] = {}
    if "gets" in params:
        fields["gets"] = cast(list[str], params["gets"])
    if "escalation_rank" in params:
        fields["escalation_rank"] = params["escalation_rank"]
    return _update_member_fields(
        connection,
        home_id,
        _resolve_member(connection, home_id, _str(params, "member_id")),
        "members",
        fields,
        now=now,
    )


def _set_manager(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    is_manager: bool,
    now: datetime,
) -> list[dict[str, object]]:
    row = _select_row(connection, "members", home_id, member_id)
    if row is None:
        raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
    current_role = row.get("role")
    if current_role not in {"manager", "circle_member"}:
        raise ChangeApplicationError("VALIDATION", "Only a circle member can be made a manager")
    return _update_row(
        connection,
        "members",
        home_id,
        member_id,
        {"role": "manager" if is_manager else "circle_member"},
        before=row,
        now=now,
    )


def _set_escalation_order(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    member_ids = [_uuid_from_text(item) for item in _string_list(params, "member_ids")]
    rows = connection.execute(
        """
        SELECT to_jsonb(member) FROM app.members AS member
        WHERE member.home_id = %s AND member.id = ANY(%s)
        ORDER BY member.id FOR UPDATE
        """,
        (home_id, member_ids),
    ).fetchall()
    before_by_id = {_as_str(_as_mapping(row[0])["id"]): _as_mapping(row[0]) for row in rows}
    if set(before_by_id) != {str(member_id) for member_id in member_ids}:
        raise ChangeApplicationError(
            "NOT_FOUND", "Every escalation member must belong to this home"
        )
    snapshots: list[dict[str, object]] = []
    for rank, member_id in enumerate(member_ids, start=1):
        snapshots.extend(
            _update_row(
                connection,
                "members",
                home_id,
                member_id,
                {"escalation_rank": rank},
                before=before_by_id[str(member_id)],
                now=now,
            )
        )
    return snapshots


def _set_daily_check_in(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    enabled = _boolean(params, "enabled")
    current = _select_row(connection, "homes", home_id, home_id)
    if current is None:
        raise ChangeApplicationError("NOT_FOUND", "The home does not exist")
    updates: dict[str, object] = {"checkin_enabled": enabled}
    if "days" in params:
        updates["checkin_days"] = params["days"]
    if "time" in params:
        updates["checkin_time_local"] = params["time"]
    if "channel" in params:
        channel = _str(params, "channel")
        updates["checkin_channel"] = {"tap_text": "text", "tap_push": "push"}.get(channel, channel)
    if "wait_minutes" in params:
        updates["checkin_wait_minutes"] = params["wait_minutes"]
    return _update_row(connection, "homes", home_id, home_id, updates, before=current, now=now)


def _create_export(
    connection: Connection[tuple[object, ...]], confirmation: PendingConfirmation, now: datetime
) -> list[dict[str, object]]:
    export_id = uuid4()
    row = connection.execute(
        """
        INSERT INTO app.data_exports (id, home_id, requested_by_member_id, confirmation_id)
        VALUES (%s, %s, %s, %s)
        RETURNING to_jsonb(data_exports)
        """,
        (export_id, confirmation.home_id, confirmation.actor_member_id, confirmation.id),
    ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the data export request")
    enqueue_worker_job(
        connection,
        kind="data_export",
        home_id=confirmation.home_id,
        idempotency_key=f"confirmation:{confirmation.id}:data_export",
        payload={"export_id": str(export_id)},
        run_at=now,
        request_id=new_ulid(),
    )
    return [_snapshot("data_exports", export_id, None, _row_json(row[0]))]


def _queue_ring_unlink(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    if params.get("confirm_phrase") != "DELETE MY DATA":
        raise ChangeApplicationError("VALIDATION", "The delete confirmation phrase does not match")
    enqueue_worker_job(
        connection,
        kind="ring_account_unlink",
        home_id=confirmation.home_id,
        idempotency_key=f"confirmation:{confirmation.id}:ring_account_unlink",
        payload={"confirmation_id": str(confirmation.id)},
        run_at=now,
        request_id=new_ulid(),
    )
    return []


def _create_watch(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    device_id = _resolve_device(connection, confirmation.home_id, _str(params, "device"))
    at_values = params.get("at")
    every_minutes = params.get("every_minutes")
    if at_values is None and every_minutes is None:
        raise ChangeApplicationError("VALIDATION", "A watch requires local times or a cadence")
    watch_id = uuid4()
    row = connection.execute(
        """
        INSERT INTO app.watches (
            id, home_id, device_id, created_by_member_id, question, expires_at,
            at_times, every_minutes, notify_member_ids
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::time[], %s, %s)
        RETURNING to_jsonb(watches)
        """,
        (
            watch_id,
            confirmation.home_id,
            device_id,
            confirmation.actor_member_id,
            params["question"],
            _datetime(params["until"]),
            cast(list[str] | None, at_values),
            every_minutes,
            [_uuid_from_text(item) for item in _string_list(params, "notify")],
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the watch")
    return [_snapshot("watches", watch_id, None, _row_json(row[0]))]


def _update_home(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    updates: Mapping[str, object],
    now: datetime,
    *,
    include: set[str] | None = None,
    field_names: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    if include is not None:
        updates = {
            field_names[name] if field_names is not None else name: value
            for name, value in updates.items()
            if name in include
        }
    return _update_row(connection, "homes", home_id, home_id, updates, now=now)


def _update_member_fields(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    table: str,
    updates: Mapping[str, object],
    *,
    now: datetime,
    excluded_roles: set[str] | None = None,
) -> list[dict[str, object]]:
    before = _select_row(connection, table, home_id, member_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
    role = before.get("role")
    if excluded_roles and isinstance(role, str) and role in excluded_roles:
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "This member cannot be changed by this action"
        )
    return _update_row(connection, table, home_id, member_id, updates, before=before, now=now)


def _update_device(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    enabled: bool,
    now: datetime,
) -> list[dict[str, object]]:
    return _update_row(
        connection, "devices", home_id, device_id, {"checks_enabled": enabled}, now=now
    )


def _update_row(
    connection: Connection[tuple[object, ...]],
    table: str,
    home_id: UUID,
    row_id: UUID,
    updates: Mapping[str, object],
    *,
    now: datetime,
    before: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    if not updates:
        raise ChangeApplicationError("VALIDATION", "The change contains no target fields")
    if table not in {"homes", "members", "devices"}:
        raise RuntimeError("The target table is not in the update allowlist")
    if before is None:
        before = _select_row(connection, table, home_id, row_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The change target does not exist in this home")
    allowed = {
        "homes": {
            "checkin_days",
            "checkin_enabled",
            "checkin_time_local",
            "checkin_channel",
            "checkin_wait_minutes",
            "media_sharing_enabled",
            "media_photos_enabled",
            "media_clips_enabled",
            "away_until",
            "away_note",
            "look_in_paused",
            "nightly_sweep_enabled",
            "nightly_sweep_time_local",
            "nightly_sweep_notify_member_ids",
            "storm_check_enabled",
            "storm_check_notify_member_ids",
            "zip_code",
        },
        "members": {
            "gets",
            "escalation_rank",
            "role",
            "invite_status",
            "can_look_in",
            "channels",
            "quiet_hours",
        },
        "devices": {"checks_enabled"},
    }[table]
    if not set(updates) <= allowed:
        raise RuntimeError("A target update includes a non-allowlisted column")
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(column)) for column in updates
    )
    scope, scope_params = _target_scope(table, home_id, row_id)
    query = sql.SQL("UPDATE {} SET {}, updated_at = %s {} RETURNING to_jsonb({})").format(
        sql.Identifier("app", table), assignments, scope, sql.Identifier(table)
    )
    update_values = tuple(
        Jsonb(value) if column == "quiet_hours" and value is not None else value
        for column, value in updates.items()
    )
    row = connection.execute(query, (*update_values, now, *scope_params)).fetchone()
    if row is None:
        raise ChangeApplicationError("NOT_FOUND", "The change target does not exist in this home")
    after = _row_json(row[0])
    return [_snapshot(table, row_id, before, after)]


def _select_row(
    connection: Connection[tuple[object, ...]], table: str, home_id: UUID, row_id: UUID
) -> dict[str, object] | None:
    if table not in {
        "homes",
        "members",
        "devices",
        "watches",
        "member_invitations",
        "data_exports",
    }:
        raise RuntimeError("The target table is not in the select allowlist")
    scope, scope_params = _target_scope(table, home_id, row_id)
    query = sql.SQL("SELECT to_jsonb(target) FROM {} AS target {} FOR UPDATE").format(
        sql.Identifier("app", table), scope
    )
    row = connection.execute(query, scope_params).fetchone()
    if row is None:
        return None
    selected = _row_json(row[0])
    if table == "member_invitations":
        return _redact_invitation_envelope(selected)
    return selected


def _resolve_device(
    connection: Connection[tuple[object, ...]], home_id: UUID, reference: str
) -> UUID:
    try:
        candidate = UUID(reference)
    except ValueError:
        candidate = None
    row = connection.execute(
        """
        SELECT id FROM app.devices
        WHERE home_id = %s AND (short_ref = %s OR id = %s)
        FOR UPDATE
        """,
        (home_id, reference, candidate),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise ChangeApplicationError("NOT_FOUND", "The camera is not in this home")
    return row[0]


def _resolve_member(
    connection: Connection[tuple[object, ...]], home_id: UUID, reference: str
) -> UUID:
    row = connection.execute(
        """
        SELECT id FROM app.members
        WHERE home_id = %s AND short_ref = %s
        FOR UPDATE
        """,
        (home_id, reference),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise ChangeApplicationError("NOT_FOUND", "The member reference is not in this home")
    return row[0]


def _restore_snapshot(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    snapshot: Mapping[str, object],
    now: datetime,
) -> dict[str, object]:
    table = _as_str(snapshot.get("target"))
    row_id = _as_uuid(snapshot.get("id"))
    before_value = snapshot.get("before")
    after_value = snapshot.get("after")
    before = None if before_value is None else _as_mapping(before_value)
    after = None if after_value is None else _as_mapping(after_value)
    if before is None and after is None:
        raise ChangeApplicationError("CONFLICT", "The change snapshot is incomplete")
    current = _select_row(connection, table, home_id, row_id)
    if current != after:
        raise ChangeApplicationError("CONFLICT", "The target changed after the original change")
    if before is None:
        return _delete_created_target(connection, table, home_id, row_id, current, now)
    if after is None:
        return _restore_removed_target(connection, table, row_id, before)
    return _restore_existing_target(connection, table, home_id, row_id, before, current, after, now)


def _delete_created_target(
    connection: Connection[tuple[object, ...]],
    table: str,
    home_id: UUID,
    row_id: UUID,
    current: dict[str, object] | None,
    now: datetime,
) -> dict[str, object]:
    if table not in _RESTORABLE_TABLES or current is None:
        raise ChangeApplicationError("CONFLICT", "The created target is no longer present")
    if table == "member_invitations":
        connection.execute(
            """
            UPDATE app.worker_jobs
            SET status = 'skipped', updated_at = %s
            WHERE kind = 'member_invitation' AND status = 'queued'
              AND payload ->> 'invitation_id' = %s
            """,
            (now, str(row_id)),
        )
    scope, scope_params = _target_scope(table, home_id, row_id)
    connection.execute(
        sql.SQL("DELETE FROM {} {}").format(sql.Identifier("app", table), scope),
        scope_params,
    )
    return _snapshot(table, row_id, current, None)


def _restore_removed_target(
    connection: Connection[tuple[object, ...]],
    table: str,
    row_id: UUID,
    before: dict[str, object],
) -> dict[str, object]:
    allowed = _RESTORABLE_FIELDS.get(table)
    if allowed is None:
        raise ChangeApplicationError("NOT_REVERSIBLE", "The target type cannot be restored")
    fields = [field for field in before if field in allowed or field in {"id", "home_id"}]
    if not {"id", "home_id"} <= set(fields):
        raise ChangeApplicationError("CONFLICT", "The removed target snapshot is incomplete")
    columns = sql.SQL(", ").join(sql.Identifier(field) for field in fields)
    placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in fields)
    connection.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("app", table), columns, placeholders
        ),
        tuple(
            Jsonb(before[field])
            if field in {"quiet_hours", "crop_bbox"} and before[field] is not None
            else before[field]
            for field in fields
        ),
    )
    return _snapshot(table, row_id, None, before)


def _restore_existing_target(
    connection: Connection[tuple[object, ...]],
    table: str,
    home_id: UUID,
    row_id: UUID,
    before: dict[str, object],
    current: dict[str, object] | None,
    after: dict[str, object],
    now: datetime,
) -> dict[str, object]:
    if current is None:
        raise ChangeApplicationError("CONFLICT", "The target changed after the original change")
    allowed_fields = _RESTORABLE_FIELDS.get(table)
    if allowed_fields is None:
        raise ChangeApplicationError("NOT_REVERSIBLE", "The target type cannot be restored")
    fields = [
        key
        for key in before
        if key in after
        and key not in {"id", "home_id", "created_at", "updated_at"}
        and before[key] != after[key]
    ]
    if not set(fields) <= allowed_fields:
        raise ChangeApplicationError("NOT_REVERSIBLE", "The target snapshot has unsupported fields")
    if not fields:
        raise ChangeApplicationError("CONFLICT", "The change has no restorable fields")
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(field)) for field in fields
    )
    scope, scope_params = _target_scope(table, home_id, row_id)
    connection.execute(
        sql.SQL("UPDATE {} SET {}, updated_at = %s {}").format(
            sql.Identifier("app", table), assignments, scope
        ),
        (
            *(
                Jsonb(before[field])
                if field in {"quiet_hours", "crop_bbox"} and before[field] is not None
                else before[field]
                for field in fields
            ),
            now,
            *scope_params,
        ),
    )
    restored = _select_row(connection, table, home_id, row_id)
    if restored is None:
        raise RuntimeError("Postgres did not return the restored target")
    return _snapshot(table, row_id, current, restored)


def _target_scope(table: str, home_id: UUID, row_id: UUID) -> tuple[sql.SQL, tuple[object, ...]]:
    if table == "homes":
        return sql.SQL("WHERE id = %s"), (row_id,)
    return sql.SQL("WHERE home_id = %s AND id = %s"), (home_id, row_id)


def _audit_rows(
    connection: Connection[tuple[object, ...]], confirmation_id: UUID
) -> tuple[AppliedChange, ...]:
    rows = connection.execute(
        """
        SELECT id, short_ref, change_type FROM app.change_log
        WHERE confirmation_id = %s ORDER BY created_at, id
        """,
        (confirmation_id,),
    ).fetchall()
    return tuple(AppliedChange(_as_uuid(row[0]), _as_str(row[1]), _as_str(row[2])) for row in rows)


def _snapshot(
    table: str, row_id: UUID, before: dict[str, object] | None, after: dict[str, object] | None
) -> dict[str, object]:
    return {"target": table, "id": str(row_id), "before": before, "after": after}


def _row_json(value: object) -> dict[str, object]:
    return _as_mapping(value)


def _redact_invitation_envelope(row: dict[str, object]) -> dict[str, object]:
    """Keep the delivery ciphertext out of immutable audit snapshots."""
    return {key: value for key, value in row.items() if key != "token_enc"}


def _change_type(change: Mapping[str, object]) -> str:
    value = change.get("type")
    if not isinstance(value, str):
        raise ChangeApplicationError("VALIDATION", "The change type is invalid")
    return value


def _change_params(change: Mapping[str, object]) -> Mapping[str, object]:
    value = change.get("params")
    if not isinstance(value, Mapping):
        raise ChangeApplicationError("VALIDATION", "The change parameters are invalid")
    return cast(Mapping[str, object], value)


def _uuid_from_text(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError as error:
        raise ChangeApplicationError("VALIDATION", "A target identifier is not a UUID") from error


def _str(params: Mapping[str, object], key: str) -> str:
    value = params.get(key)
    if not isinstance(value, str):
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be text")
    return value


def _string_list(params: Mapping[str, object], key: str) -> list[str]:
    value = params.get(key)
    if not isinstance(value, list) or any(
        not isinstance(item, str) for item in cast(list[object], value)
    ):
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be a text array")
    return cast(list[str], value)


def _boolean(params: Mapping[str, object], key: str) -> bool:
    value = params.get(key)
    if type(value) is not bool:
        raise ChangeApplicationError("VALIDATION", f"The {key} parameter must be boolean")
    return value


def _datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise ChangeApplicationError("VALIDATION", "The timestamp parameter is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ChangeApplicationError("VALIDATION", "The timestamp parameter is invalid") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ChangeApplicationError(
            "VALIDATION", "The timestamp parameter must include a timezone"
        )
    return parsed.astimezone(UTC)


def _as_mapping(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeError("Postgres did not return a JSON object")
    return dict(cast(Mapping[str, object], value))


def _as_uuid(value: object) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError as error:
            raise RuntimeError("Postgres returned a malformed UUID") from error
    raise RuntimeError("Postgres did not return a UUID")


def _as_str(value: object) -> str:
    if not isinstance(value, str):
        raise RuntimeError("Postgres did not return text")
    return value


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise ValueError("now must be a timezone-aware UTC timestamp")
