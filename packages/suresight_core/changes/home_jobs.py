"""Home jobs for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import uuid4

from psycopg import Connection

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_audit import row_to_mapping, snapshot_row
from suresight_core.changes.change_values import (
    datetime_param,
    string_list_param,
    string_param,
    uuid_from_text,
)
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.target_rows import resolve_device
from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def create_export(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    now: datetime,
    request_id: str | None = None,
) -> list[dict[str, object]]:
    export_id = uuid4()
    row = connection.execute(
        """
        INSERT INTO app.data_exports (
            id, home_id, requested_by_member_id, confirmation_id,
            requested_by_role, requested_by_is_person_at_home
        ) VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING to_jsonb(data_exports)
        """,
        (
            export_id,
            confirmation.home_id,
            confirmation.actor_member_id,
            confirmation.id,
            confirmation.actor_role,
            confirmation.actor_is_person_at_home,
        ),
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
        request_id=request_id if request_id is not None else new_ulid(),
    )
    return [snapshot_row("data_exports", export_id, None, row_to_mapping(row[0]))]


def queue_ring_unlink(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    now: datetime,
    request_id: str | None = None,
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
        request_id=request_id if request_id is not None else new_ulid(),
    )
    return []


def create_watch(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    device_id = resolve_device(connection, confirmation.home_id, string_param(params, "device"))
    at_values = params.get("at")
    every_minutes = params.get("every_minutes")
    if at_values is None and every_minutes is None:
        raise ChangeApplicationError("VALIDATION", "A watch requires local times or a cadence")
    watch_id = uuid4()
    row = connection.execute(
        """
        INSERT INTO app.watches (
            id, home_id, device_id, created_by_member_id, question, expires_at,
            at_times, every_minutes, notify_member_ids, created_by_role,
            created_by_is_person_at_home
        ) VALUES (%s, %s, %s, %s, %s, %s, %s::time[], %s, %s, %s, %s)
        RETURNING to_jsonb(watches)
        """,
        (
            watch_id,
            confirmation.home_id,
            device_id,
            confirmation.actor_member_id,
            params["question"],
            datetime_param(params["until"]),
            cast(list[str] | None, at_values),
            every_minutes,
            [uuid_from_text(item) for item in string_list_param(params, "notify")],
            confirmation.actor_role,
            confirmation.actor_is_person_at_home,
        ),
    ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the watch")
    return [snapshot_row("watches", watch_id, None, row_to_mapping(row[0]))]
