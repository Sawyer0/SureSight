"""Transactional confirmation status changes and durable follow-up jobs."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Literal
from uuid import UUID

from psycopg import Connection

from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def set_confirmation_status(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    status: Literal["declined", "expired", "superseded"],
    now: datetime,
    *,
    declined_by: UUID | None = None,
) -> PendingConfirmation:
    connection.execute(
        """
        UPDATE app.pending_confirmations
        SET status = %s, declined_by_member_id = %s, updated_at = %s
        WHERE id = %s AND status = 'pending'
        """,
        (status, declined_by, now, confirmation.id),
    )
    return replace(confirmation, status=status)


def enqueue_terminal_work(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    *,
    action: Literal["decline", "cancel"],
    now: datetime,
) -> None:
    if confirmation.langgraph_thread_id is not None:
        enqueue_confirmation_resume(connection, confirmation, action=action, now=now)
    if confirmation.status == "expired":
        enqueue_worker_job(
            connection,
            kind="change_expired",
            payload={
                "confirmation_id": str(confirmation.id),
                "member_id": str(confirmation.actor_member_id),
            },
            run_at=now,
            home_id=confirmation.home_id,
            idempotency_key=f"change-expired:{confirmation.id}",
        )


def enqueue_confirmation_resume(
    connection: Connection[tuple[object, ...]],
    confirmation: PendingConfirmation,
    *,
    action: Literal["accept", "decline", "cancel"],
    now: datetime,
) -> None:
    if confirmation.langgraph_thread_id is None:
        raise ValueError("A LangGraph thread is required to enqueue a confirmation resume")
    enqueue_worker_job(
        connection,
        kind="confirmation_resume",
        payload={
            "confirmation_id": str(confirmation.id),
            "thread_id": confirmation.langgraph_thread_id,
            "action": action,
        },
        run_at=now,
        home_id=confirmation.home_id,
        idempotency_key=f"confirmation-resume:{confirmation.id}:{action}",
    )
