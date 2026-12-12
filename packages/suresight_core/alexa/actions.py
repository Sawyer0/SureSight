"""Persist Alexa check-in responses and explicitly approved voice changes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.authz.session_tokens import MemberAccessRole
from suresight_core.changes.application import apply_confirmed_changes
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.contracts import (
    ValidatedChange,
    canonical_batch_hash,
    validate_alexa_voice_change,
)
from suresight_core.checkins.actions import answer_check_in
from suresight_core.checkins.errors import CheckInError
from suresight_core.jobs.ids import new_ulid

VoiceChange = Literal["pause", "away", "check_in_time"]


def answer_latest_check_in(
    connection: Connection[tuple[object, ...]],
    *,
    alexa_account_id: str,
    answer: Literal["okay", "help", "later", "away"],
    now: datetime,
) -> tuple[UUID, str, UUID]:
    """Apply a person-at-home answer to the latest active check-in."""
    member_id, user_id, home_id, role = _resident_identity(connection, alexa_account_id)
    row = connection.execute(
        """SELECT id FROM app.check_ins WHERE home_id = %s
           AND status IN ('scheduled', 'prompted', 'later_used')
           ORDER BY scheduled_for DESC, created_at DESC LIMIT 1 FOR UPDATE""",
        (home_id,),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID):
        raise CheckInError("NOT_FOUND", "There is no check-in waiting for an answer")
    status = answer_check_in(
        connection,
        home_id=home_id,
        check_in_id=row[0],
        member_id=member_id,
        user_id=user_id,
        member_role=role,
        channel="alexa",
        answer=answer,
        now=now,
    )
    return row[0], status, home_id


def apply_alexa_voice_change(
    connection: Connection[tuple[object, ...]],
    *,
    alexa_account_id: str,
    change: VoiceChange,
    value: str,
    now: datetime,
) -> tuple[UUID, UUID]:
    """Record explicit resident approval and apply one low-risk change atomically."""
    member_id, user_id, home_id, role = _resident_identity(connection, alexa_account_id)
    raw_change: dict[str, object]
    if change == "pause":
        if value not in {"pause", "resume"}:
            raise ValueError("pause voice change must be pause or resume")
        raw_change = {"type": "set_look_in_pause", "params": {"paused": value == "pause"}}
    elif change == "away":
        raw_change = {"type": "set_away", "params": {"until": value}}
    else:
        raw_change = {
            "type": "set_daily_check_in",
            "params": _checkin_time_params(connection, home_id, value),
        }

    validated = (validate_alexa_voice_change(role, raw_change, is_person_at_home=True),)
    actor_row = connection.execute(
        """SELECT user_id, role, is_person_at_home, can_look_in FROM app.members
           WHERE id = %s AND home_id = %s
             AND invite_status = 'accepted' FOR UPDATE""",
        (member_id, home_id),
    ).fetchone()
    if (
        actor_row is None
        or not isinstance(actor_row[0], UUID)
        or actor_row[1] != role
        or actor_row[2] is not True
        or type(actor_row[3]) is not bool
    ):
        raise CheckInError("FORBIDDEN_ROLE", "Alexa account is not an accepted resident")
    user_id = actor_row[0]
    can_look_in = actor_row[3]
    changes: tuple[ValidatedChange, ...] = cast(tuple[ValidatedChange, ...], validated)
    digest = canonical_batch_hash(changes)
    confirmation_id = uuid4()
    elicitation_id = new_ulid()
    expires_at = now + timedelta(minutes=15)
    connection.execute(
        """INSERT INTO app.pending_confirmations (
               id, home_id, actor_member_id, actor_user_id, actor_role, actor_can_look_in,
               actor_is_person_at_home,
               elicitation_id, langgraph_thread_id, approval_mode, channel,
               required_approver_ids, approved_by_ids, changes, batch_hash, status, expires_at
           ) VALUES (%s, %s, %s, %s, %s, %s, TRUE, %s, NULL,
                     'caller_only', 'alexa', %s, %s, %s, %s, 'approved', %s)""",
        (
            confirmation_id,
            home_id,
            member_id,
            user_id,
            role,
            can_look_in,
            elicitation_id,
            [member_id],
            [member_id],
            Jsonb([item.as_json() for item in changes]),
            digest,
            expires_at,
        ),
    )
    confirmation = PendingConfirmation(
        id=confirmation_id,
        home_id=home_id,
        actor_member_id=member_id,
        actor_user_id=user_id,
        actor_role=role,
        actor_can_look_in=can_look_in,
        actor_is_person_at_home=True,
        elicitation_id=elicitation_id,
        langgraph_thread_id=None,
        approval_mode="caller_only",
        channel="alexa",
        required_approver_ids=(member_id,),
        approved_by_ids=(member_id,),
        changes=tuple(item.as_json() for item in changes),
        batch_hash=digest,
        status="approved",
        expires_at=expires_at,
    )
    applied = apply_confirmed_changes(connection, confirmation, now)
    if len(applied) != 1:
        raise RuntimeError("Alexa voice change did not apply exactly once")
    return confirmation_id, applied[0].id


def _resident_identity(
    connection: Connection[tuple[object, ...]], alexa_account_id: str
) -> tuple[UUID, UUID, UUID, MemberAccessRole]:
    row = connection.execute(
        """SELECT member.id, member.user_id, member.home_id, member.role,
                  member.is_person_at_home FROM app.members AS member
           WHERE member.alexa_account_id = %s AND member.is_person_at_home IS TRUE
             AND member.invite_status = 'accepted'""",
        (alexa_account_id,),
    ).fetchone()
    if (
        row is None
        or not isinstance(row[0], UUID)
        or not isinstance(row[1], UUID)
        or not isinstance(row[2], UUID)
        or row[3] not in {"holder", "manager", "circle_member"}
        or row[4] is not True
    ):
        raise CheckInError("FORBIDDEN_ROLE", "Alexa account is not linked to an accepted resident")
    return row[0], row[1], row[2], cast(MemberAccessRole, row[3])


def _checkin_time_params(
    connection: Connection[tuple[object, ...]], home_id: UUID, new_time: str
) -> dict[str, object]:
    row = connection.execute(
        """SELECT checkins_enabled, checkin_days, checkin_channel, checkin_wait_minutes
           FROM app.homes WHERE id = %s FOR UPDATE""",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool or not isinstance(row[1], list):
        raise CheckInError("NOT_FOUND", "The home check-in schedule is unavailable")
    if not isinstance(row[2], str) or not isinstance(row[3], int):
        raise RuntimeError("Postgres returned an invalid check-in schedule")
    return {
        "enabled": row[0],
        "days": row[1],
        "channel": row[2],
        "wait_minutes": row[3],
        "time": new_time,
    }
