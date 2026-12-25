"""Undo targets for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_audit import snapshot_row
from suresight_core.changes.change_values import mapping_value, string_value, uuid_value
from suresight_core.changes.home_changes import reschedule_open_package_alerts
from suresight_core.changes.restorable_targets import RESTORABLE_FIELDS, RESTORABLE_TABLES
from suresight_core.changes.target_rows import select_target_row, target_scope


def restore_snapshot(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    snapshot: Mapping[str, object],
    now: datetime,
) -> dict[str, object]:
    table = string_value(snapshot.get("target"))
    row_id = uuid_value(snapshot.get("id"))
    before_value = snapshot.get("before")
    after_value = snapshot.get("after")
    before = None if before_value is None else mapping_value(before_value)
    after = None if after_value is None else mapping_value(after_value)
    if before is None and after is None:
        raise ChangeApplicationError("CONFLICT", "The change snapshot is incomplete")
    current = select_target_row(connection, table, home_id, row_id)
    if current != after:
        raise ChangeApplicationError("CONFLICT", "The target changed after the original change")
    if before is None:
        return delete_created_target(connection, table, home_id, row_id, current, now)
    if after is None:
        return restore_removed_target(connection, table, row_id, before)
    return restore_existing_target(connection, table, home_id, row_id, before, current, after, now)


def delete_created_target(
    connection: Connection[tuple[object, ...]],
    table: str,
    home_id: UUID,
    row_id: UUID,
    current: dict[str, object] | None,
    now: datetime,
) -> dict[str, object]:
    if table not in RESTORABLE_TABLES or current is None:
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
    scope, scope_params = target_scope(table, home_id, row_id)
    connection.execute(
        sql.SQL("DELETE FROM {} {}").format(sql.Identifier("app", table), scope),
        scope_params,
    )
    return snapshot_row(table, row_id, current, None)


def restore_removed_target(
    connection: Connection[tuple[object, ...]],
    table: str,
    row_id: UUID,
    before: dict[str, object],
) -> dict[str, object]:
    allowed = RESTORABLE_FIELDS.get(table)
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
    return snapshot_row(table, row_id, None, before)


def restore_existing_target(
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
    allowed_fields = RESTORABLE_FIELDS.get(table)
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
    scope, scope_params = target_scope(table, home_id, row_id)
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
    restored = select_target_row(connection, table, home_id, row_id)
    if restored is None:
        raise RuntimeError("Postgres did not return the restored target")
    if table == "homes" and "package_wait_hours" in fields:
        restored_hours = restored.get("package_wait_hours")
        if type(restored_hours) is int:
            reschedule_open_package_alerts(connection, home_id, restored_hours, now)
    return snapshot_row(table, row_id, current, restored)
