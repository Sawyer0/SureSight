"""Supersede pending caller-only confirmations during a new chat turn."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from psycopg import Connection
from pydantic import BaseModel, ConfigDict

from suresight_core.authz.session_tokens import MemberAccessRole
from suresight_core.changes.confirmation_rows import confirmation_from_row
from suresight_core.changes.confirmations import supersede_pending_confirmation
from suresight_core.jobs.ids import new_ulid


class SupersededResume(BaseModel):
    """Trusted persisted confirmation details for the private agent cancel call."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    confirmation_id: UUID
    action: Literal["cancel"] = "cancel"
    status: Literal["superseded"] = "superseded"
    thread_id: str
    elicitation_id: str
    user_id: UUID
    member_id: UUID
    home_id: UUID
    role: MemberAccessRole
    is_person_at_home: bool
    can_look_in: bool
    channel: Literal["app", "sms", "alexa"]
    request_id: str


def supersede_thread_confirmation(
    connection: Connection[tuple[object, ...]],
    thread_id: str,
    home_id: UUID,
    member_id: UUID,
    now: datetime,
) -> SupersededResume | None:
    """Atomically win no_answer only while the caller-only confirmation is pending."""
    with connection.transaction():
        rows = connection.execute(
            """SELECT confirmation.id, confirmation.home_id, confirmation.actor_member_id,
                      confirmation.actor_user_id, confirmation.actor_role,
                      confirmation.actor_can_look_in, confirmation.actor_is_person_at_home,
                      confirmation.elicitation_id, confirmation.langgraph_thread_id,
                      confirmation.approval_mode, confirmation.channel,
                      confirmation.required_approver_ids, confirmation.approved_by_ids,
                      confirmation.changes, confirmation.batch_hash, confirmation.status,
                      confirmation.expires_at
               FROM app.pending_confirmations AS confirmation
               JOIN app.members AS member ON member.id = confirmation.actor_member_id
               WHERE confirmation.langgraph_thread_id = %s
                 AND confirmation.home_id = %s
                 AND confirmation.actor_member_id = %s
                 AND confirmation.approval_mode = 'caller_only'
                 AND confirmation.status = 'pending'
               FOR UPDATE OF confirmation""",
            (thread_id, home_id, member_id),
        ).fetchall()
        if not rows:
            competing = connection.execute(
                """SELECT status FROM app.pending_confirmations
                   WHERE langgraph_thread_id = %s AND home_id = %s
                     AND actor_member_id = %s AND approval_mode = 'caller_only'
                     AND status IN ('approved', 'applied', 'superseded')
                   ORDER BY updated_at DESC LIMIT 1""",
                (thread_id, home_id, member_id),
            ).fetchone()
            if competing is not None:
                raise HTTPException(
                    status_code=409,
                    detail="A prior approval or message update is being processed; retry chat",
                )
            return None
        if len(rows) != 1:
            raise HTTPException(status_code=409, detail="Chat thread has multiple open approvals")
        confirmation_row = rows[0]
        confirmation = confirmation_from_row(confirmation_row)
        transition = supersede_pending_confirmation(connection, confirmation.id, now)
        if not transition.changed:
            return None
        cancelled = transition.confirmation
        if cancelled.langgraph_thread_id is None:
            raise RuntimeError("Superseded confirmation has no LangGraph thread")
        if cancelled.actor_role not in {"holder", "manager", "circle_member"}:
            raise RuntimeError("Persisted caller-only confirmation has an invalid role")
        role = cancelled.actor_role
        return SupersededResume(
            confirmation_id=cancelled.id,
            action="cancel",
            status="superseded",
            thread_id=cancelled.langgraph_thread_id,
            elicitation_id=cancelled.elicitation_id,
            user_id=cancelled.actor_user_id,
            member_id=cancelled.actor_member_id,
            home_id=cancelled.home_id,
            role=role,
            is_person_at_home=cancelled.actor_is_person_at_home,
            can_look_in=cancelled.actor_can_look_in,
            channel=cancelled.channel,
            request_id=new_ulid(),
        )
