"""Create, claim, and close ranked circle emergencies."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from psycopg import Connection

from suresight_core.db.refs import allocate_short_ref
from suresight_core.emergencies.errors import EmergencyError
from suresight_core.jobs.worker_jobs import enqueue_worker_job

EmergencyReason = Literal["check_in_missed", "check_in_help", "camera_dark_no_answer"]
EmergencyAction = Literal["send", "claim", "close"]


def open_check_in_help_emergency(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    check_in_id: UUID,
    actor_member_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    now: datetime,
) -> UUID:
    """Persist a resident's help request and enqueue its first escalation wave."""
    emergency_id = uuid4()
    short_ref = allocate_short_ref(connection, home_id, "emergency")
    connection.execute(
        """
        INSERT INTO app.emergencies (
            id, home_id, short_ref, check_in_id, reason, status,
            opened_by_member_id, opened_by_user_id, opened_by_role,
            opened_by_is_person_at_home
        ) VALUES (%s, %s, %s, %s, 'check_in_help', 'open', %s, %s, %s, TRUE)
        """,
        (emergency_id, home_id, short_ref, check_in_id, actor_member_id, actor_user_id, actor_role),
    )
    enqueue_worker_job(
        connection,
        kind="emergency_wave",
        home_id=home_id,
        payload={"emergency_id": str(emergency_id)},
        run_at=now,
        idempotency_key=f"emergency-wave:{emergency_id}:1",
    )
    return emergency_id


def escalate_missed_check_in(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    check_in_id: UUID,
    actor_role: str,
    now: datetime,
) -> UUID:
    """Mark an unanswered check-in missed and enqueue its ranked emergency wave."""
    if actor_role != "system_agent":
        raise EmergencyError(
            "FORBIDDEN_ROLE", "Only the system agent can escalate a missed check-in"
        )
    row = connection.execute(
        """
        SELECT status FROM app.check_ins
        WHERE id = %s AND home_id = %s
        FOR UPDATE
        """,
        (check_in_id, home_id),
    ).fetchone()
    if row is None:
        raise EmergencyError("NOT_FOUND", "The check-in does not exist")
    status = row[0]
    if status not in {"scheduled", "prompted", "later_used", "missed"}:
        raise EmergencyError("CONFLICT", "The check-in has already been answered or canceled")
    if status != "missed":
        connection.execute(
            """
            UPDATE app.check_ins SET status = 'missed', updated_at = %s
            WHERE id = %s AND home_id = %s
            """,
            (now, check_in_id, home_id),
        )
    existing = connection.execute(
        """
        SELECT id FROM app.emergencies
        WHERE home_id = %s AND check_in_id = %s AND reason = 'check_in_missed'
        """,
        (home_id, check_in_id),
    ).fetchone()
    if existing is not None:
        if not isinstance(existing[0], UUID):
            raise RuntimeError("Postgres returned an invalid emergency ID")
        return existing[0]
    emergency_id = uuid4()
    short_ref = allocate_short_ref(connection, home_id, "emergency")
    connection.execute(
        """
        INSERT INTO app.emergencies (id, home_id, short_ref, check_in_id, reason, status)
        VALUES (%s, %s, %s, %s, 'check_in_missed', 'open')
        """,
        (emergency_id, home_id, short_ref, check_in_id),
    )
    enqueue_worker_job(
        connection,
        kind="emergency_wave",
        home_id=home_id,
        payload={"emergency_id": str(emergency_id)},
        run_at=now,
        idempotency_key=f"emergency-wave:{emergency_id}:1",
    )
    return emergency_id


def apply_emergency_action(
    connection: Connection[tuple[object, ...]],
    *,
    action: EmergencyAction,
    home_id: UUID,
    emergency_id: UUID | None,
    member_id: UUID | None,
    user_id: UUID | None,
    member_role: str,
    member_is_person_at_home: bool = False,
    reason: EmergencyReason | None,
    now: datetime,
) -> UUID:
    """Apply one role-scoped emergency action and return its durable ID."""
    if action == "send":
        resident_actor = _resident_emergency_sender(
            connection,
            home_id=home_id,
            member_id=member_id,
            user_id=user_id,
            member_role=member_role,
            member_is_person_at_home=member_is_person_at_home,
        )
        if reason is None:
            raise EmergencyError("VALIDATION", "An emergency reason is required")
        emergency_id = uuid4()
        short_ref = allocate_short_ref(connection, home_id, "emergency")
        connection.execute(
            """
            INSERT INTO app.emergencies (
                id, home_id, short_ref, reason, status, opened_by_member_id,
                opened_by_user_id, opened_by_role, opened_by_is_person_at_home
            ) VALUES (%s, %s, %s, %s, 'open', %s, %s, %s, %s)
            """,
            (
                emergency_id,
                home_id,
                short_ref,
                reason,
                resident_actor[0] if resident_actor else None,
                resident_actor[1] if resident_actor else None,
                resident_actor[2] if resident_actor else None,
                True if resident_actor else None,
            ),
        )
        enqueue_worker_job(
            connection,
            kind="emergency_wave",
            home_id=home_id,
            payload={"emergency_id": str(emergency_id)},
            run_at=now,
            idempotency_key=f"emergency-wave:{emergency_id}:1",
        )
        return emergency_id

    if member_role not in {"holder", "manager", "circle_member"} or member_id is None:
        raise EmergencyError("FORBIDDEN_ROLE", "Only a circle member can update an emergency")
    member = connection.execute(
        """
        SELECT user_id, role, is_person_at_home FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR SHARE
        """,
        (member_id, home_id),
    ).fetchone()
    if (
        member is None
        or member[0] != user_id
        or member[1] != member_role
        or member[2] is not member_is_person_at_home
    ):
        raise EmergencyError("FORBIDDEN_ROLE", "The verified circle membership is no longer active")
    if emergency_id is None:
        raise EmergencyError("VALIDATION", "An emergency reference is required")
    if action == "claim":
        row = connection.execute(
            """
            UPDATE app.emergencies SET status = 'claimed', claimed_by_member_id = %s,
                claimed_by_user_id = %s, claimed_by_role = %s,
                claimed_by_is_person_at_home = %s, claimed_at = %s, updated_at = %s
            WHERE id = %s AND home_id = %s AND status = 'open'
            RETURNING id
            """,
            (
                member_id,
                user_id,
                member_role,
                member_is_person_at_home,
                now,
                now,
                emergency_id,
                home_id,
            ),
        ).fetchone()
        if row is None:
            _raise_emergency_state(connection, emergency_id, home_id)
        return emergency_id
    row = connection.execute(
        """
        UPDATE app.emergencies SET status = 'resolved', resolved_by_member_id = %s,
            resolved_by_user_id = %s, resolved_by_role = %s,
            resolved_by_is_person_at_home = %s, resolved_at = %s, updated_at = %s
        WHERE id = %s AND home_id = %s AND status IN ('open', 'claimed')
        RETURNING id
        """,
        (
            member_id,
            user_id,
            member_role,
            member_is_person_at_home,
            now,
            now,
            emergency_id,
            home_id,
        ),
    ).fetchone()
    if row is None:
        _raise_emergency_state(connection, emergency_id, home_id)
    return emergency_id


def _resident_emergency_sender(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    member_id: UUID | None,
    user_id: UUID | None,
    member_role: str,
    member_is_person_at_home: bool,
) -> tuple[UUID, UUID, str] | None:
    if member_role == "system_agent" and member_id is None and user_id is None:
        return None
    if (
        member_role not in {"holder", "manager", "circle_member"}
        or member_id is None
        or user_id is None
        or not member_is_person_at_home
    ):
        raise EmergencyError(
            "FORBIDDEN_ROLE", "Only the system agent or resident can open an emergency"
        )
    actor = connection.execute(
        """SELECT user_id, role, is_person_at_home FROM app.members
           WHERE id = %s AND home_id = %s AND invite_status = 'accepted' FOR SHARE""",
        (member_id, home_id),
    ).fetchone()
    if actor != (user_id, member_role, True):
        raise EmergencyError("FORBIDDEN_ROLE", "The verified resident membership changed")
    return member_id, user_id, member_role


def _raise_emergency_state(
    connection: Connection[tuple[object, ...]], emergency_id: UUID, home_id: UUID
) -> None:
    """Distinguish a missing emergency from an already-claimed or closed one."""
    row = connection.execute(
        "SELECT status FROM app.emergencies WHERE id = %s AND home_id = %s",
        (emergency_id, home_id),
    ).fetchone()
    if row is None:
        raise EmergencyError("NOT_FOUND", "The emergency does not exist")
    raise EmergencyError("CONFLICT", f"The emergency is already {row[0]}")
