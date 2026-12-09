"""Durable check-in consent, starts, and person-at-home responses."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.checkins.consent import (
    VerifiedResidentChannel,
    resident_check_in_consent_active,
    resident_check_in_consent_member,
)
from suresight_core.checkins.errors import CheckInError
from suresight_core.db.refs import allocate_short_ref
from suresight_core.db.usage_counters import consume_daily_usage
from suresight_core.emergencies.actions import open_check_in_help_emergency
from suresight_core.jobs.worker_jobs import enqueue_worker_job

CheckInAnswer = Literal["okay", "help", "later", "away"]


def create_extra_check_in(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    member_id: UUID,
    user_id: UUID,
    member_role: str,
    now: datetime,
) -> UUID:
    """Create one prompted extra check-in after consent and daily-cap checks."""
    if member_role not in {"holder", "manager"}:
        raise CheckInError("FORBIDDEN_ROLE", "This member cannot start a check-in")
    member = connection.execute(
        """
        SELECT user_id, role FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (member_id, home_id),
    ).fetchone()
    if member is None or member[0] != user_id or member[1] != member_role:
        raise CheckInError("FORBIDDEN_ROLE", "The verified membership is no longer active")
    resident_id = resident_check_in_consent_member(connection, home_id)
    home = connection.execute(
        "SELECT timezone, checkins_enabled FROM app.homes WHERE id = %s FOR SHARE",
        (home_id,),
    ).fetchone()
    if home is None or not isinstance(home[0], str) or not isinstance(home[1], bool):
        raise CheckInError("NOT_FOUND", "The home does not exist")
    if not home[1]:
        raise CheckInError("NOT_ALLOWED", "Check-ins are disabled for this home")
    daily_count = consume_daily_usage(
        connection, home_id, resident_id, "extra_check_in", now, home[0]
    )
    check_in_id = uuid4()
    short_ref = allocate_short_ref(connection, home_id, "check_in")
    scheduled_for = now + timedelta(microseconds=daily_count - 1)
    connection.execute(
        """
        INSERT INTO app.check_ins (id, home_id, short_ref, kind, scheduled_for, status)
        VALUES (%s, %s, %s, 'extra', %s, 'scheduled')
        """,
        (check_in_id, home_id, short_ref, scheduled_for),
    )
    enqueue_worker_job(
        connection,
        kind="check_in_due",
        home_id=home_id,
        payload={"check_in_id": str(check_in_id)},
        run_at=now,
        idempotency_key=f"check-in-prompted:{check_in_id}",
    )
    return check_in_id


def answer_check_in(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    check_in_id: UUID,
    member_id: UUID,
    user_id: UUID,
    member_role: str,
    channel: VerifiedResidentChannel,
    answer: CheckInAnswer,
    now: datetime,
) -> str:
    """Apply a verified person-at-home answer once to a prompted check-in."""
    _require_answer_permission(
        connection,
        home_id=home_id,
        member_id=member_id,
        user_id=user_id,
        member_role=member_role,
        channel=channel,
    )
    if not resident_check_in_consent_active(connection, home_id, member_id):
        raise CheckInError(
            "CONSENT_PENDING", "The person at home has not accepted check-in consent"
        )
    _require_checkins_enabled(connection, home_id)
    row = connection.execute(
        """
        SELECT status FROM app.check_ins
        WHERE id = %s AND home_id = %s
        FOR UPDATE
        """,
        (check_in_id, home_id),
    ).fetchone()
    if row is None:
        raise CheckInError("NOT_FOUND", "The check-in does not exist")
    if row[0] == "later_used" and answer == "later":
        raise CheckInError("LATER_USED", "The one-time later response has already been used")
    status = {"okay": "confirmed", "help": "confirmed", "later": "later_used", "away": "away"}[
        answer
    ]
    changed = connection.execute(
        """
        UPDATE app.check_ins SET status = %s, confirmed_at = %s, confirmed_via = %s,
            updated_at = %s
        WHERE id = %s AND home_id = %s AND status IN ('scheduled', 'prompted', 'later_used')
        RETURNING id
        """,
        (status, now, channel, now, check_in_id, home_id),
    ).fetchone()
    if changed is None:
        raise CheckInError("CONFLICT", "The check-in is no longer awaiting an answer")
    if answer == "help":
        open_check_in_help_emergency(
            connection,
            home_id=home_id,
            check_in_id=check_in_id,
            now=now,
        )
        return "HELP"
    return status.upper()


def _require_answer_permission(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    member_id: UUID,
    user_id: UUID,
    member_role: str,
    channel: VerifiedResidentChannel,
) -> None:
    """Require the current signed-in resident and an accepted answer channel."""
    if member_role != "person_at_home":
        raise CheckInError("FORBIDDEN_ROLE", "Only the person at home can answer")
    if channel not in {"app", "sms", "alexa"}:
        raise CheckInError("FORBIDDEN_ROLE", "This channel cannot answer check-ins")
    member = connection.execute(
        """
        SELECT user_id, role FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR UPDATE
        """,
        (member_id, home_id),
    ).fetchone()
    if member is None or member[0] != user_id or member[1] != "person_at_home":
        raise CheckInError("FORBIDDEN_ROLE", "Only the verified person at home can answer")


def _require_checkins_enabled(connection: Connection[tuple[object, ...]], home_id: UUID) -> None:
    """Fail if the home has disabled check-ins after the prompt was scheduled."""
    home = connection.execute(
        "SELECT checkins_enabled FROM app.homes WHERE id = %s FOR SHARE",
        (home_id,),
    ).fetchone()
    if home is None:
        raise CheckInError("NOT_FOUND", "The home does not exist")
    if home[0] is not True:
        raise CheckInError("NOT_ALLOWED", "Check-ins are disabled for this home")
