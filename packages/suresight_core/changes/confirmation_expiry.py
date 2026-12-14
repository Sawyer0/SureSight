"""Expire due confirmations while respecting transaction leases."""

from __future__ import annotations

from datetime import datetime

from psycopg import Connection

from suresight_core.changes.confirmation_policy import require_utc
from suresight_core.changes.confirmation_rows import confirmation_from_row
from suresight_core.changes.confirmation_transitions import (
    enqueue_terminal_work,
    set_confirmation_status,
)
from suresight_core.changes.confirmation_types import PendingConfirmation


def expire_pending_confirmations(
    connection: Connection[tuple[object, ...]],
    now: datetime,
    *,
    limit: int = 100,
) -> tuple[PendingConfirmation, ...]:
    """Expire due confirmations with SKIP LOCKED and enqueue resume/notice jobs."""
    require_utc(now)
    if limit < 1:
        raise ValueError("limit must be at least one")
    with connection.transaction():
        rows = connection.execute(
            """
            SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
                   actor_can_look_in, actor_is_person_at_home, elicitation_id,
                   langgraph_thread_id, approval_mode, channel,
                   required_approver_ids, approved_by_ids, changes,
                   batch_hash, status, expires_at
            FROM app.pending_confirmations
            WHERE status = 'pending' AND expires_at <= %s
            ORDER BY expires_at, id
            FOR UPDATE SKIP LOCKED
            LIMIT %s
            """,
            (now, limit),
        ).fetchall()
        expired_rows: list[PendingConfirmation] = []
        for row in rows:
            confirmation = confirmation_from_row(row)
            expired = set_confirmation_status(connection, confirmation, "expired", now)
            enqueue_terminal_work(connection, expired, action="cancel", now=now)
            expired_rows.append(expired)
    return tuple(expired_rows)
