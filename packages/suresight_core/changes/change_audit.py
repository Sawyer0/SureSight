"""Change audit for atomic confirmed change application."""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection

from suresight_core.changes.application_errors import AppliedChange
from suresight_core.changes.change_values import mapping_value, string_value, uuid_value


def audit_change_rows(
    connection: Connection[tuple[object, ...]], confirmation_id: UUID
) -> tuple[AppliedChange, ...]:
    rows = connection.execute(
        """
        SELECT id, short_ref, change_type FROM app.change_log
        WHERE confirmation_id = %s ORDER BY created_at, id
        """,
        (confirmation_id,),
    ).fetchall()
    return tuple(
        AppliedChange(uuid_value(row[0]), string_value(row[1]), string_value(row[2]))
        for row in rows
    )


def snapshot_row(
    table: str, row_id: UUID, before: dict[str, object] | None, after: dict[str, object] | None
) -> dict[str, object]:
    return {"target": table, "id": str(row_id), "before": before, "after": after}


def row_to_mapping(value: object) -> dict[str, object]:
    return mapping_value(value)


def redact_invitation_envelope(row: dict[str, object]) -> dict[str, object]:
    """Keep the delivery ciphertext out of immutable audit snapshots."""
    return {key: value for key, value in row.items() if key != "token_enc"}
