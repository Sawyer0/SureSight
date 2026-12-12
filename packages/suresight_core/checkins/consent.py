"""Resident consent records for check-ins, camera look-in, and virtual sensors."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.checkins.errors import CheckInError

ConsentPurpose = Literal["check_ins", "look_in", "virtual_sensors"]
VerifiedResidentChannel = Literal["app", "sms", "alexa"]


def record_person_at_home_consent(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    member_id: UUID,
    user_id: UUID,
    purpose: ConsentPurpose,
    accepted: bool,
    channel: VerifiedResidentChannel,
    consent_text_version: str,
    now: datetime,
) -> None:
    """Persist or revoke consent from an accepted resident-flagged member."""
    member = connection.execute(
        """
        SELECT user_id, role, is_person_at_home FROM app.members
        WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
        FOR UPDATE
        """,
        (member_id, home_id),
    ).fetchone()
    if (
        member is None
        or member[0] != user_id
        or member[1] not in {"holder", "manager", "circle_member"}
        or member[2] is not True
    ):
        raise CheckInError("FORBIDDEN_ROLE", "Only the person at home can set this consent")
    if channel not in {"app", "sms", "alexa"}:
        raise CheckInError("FORBIDDEN_ROLE", "This channel cannot record resident consent")
    if accepted:
        if not consent_text_version or len(consent_text_version) > 80:
            raise CheckInError("VALIDATION", "A consent text version is required")
        connection.execute(
            """
            INSERT INTO app.home_consents (
                home_id, member_id, purpose, accepted_at, channel,
                consent_text_version, revoked_at, actor_role, actor_is_person_at_home
            ) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s, %s)
            ON CONFLICT (home_id, member_id, purpose)
            DO UPDATE SET accepted_at = EXCLUDED.accepted_at, channel = EXCLUDED.channel,
                consent_text_version = EXCLUDED.consent_text_version, revoked_at = NULL,
                actor_role = EXCLUDED.actor_role,
                actor_is_person_at_home = EXCLUDED.actor_is_person_at_home
            """,
            (home_id, member_id, purpose, now, channel, consent_text_version, member[1], member[2]),
        )
        if purpose == "check_ins":
            connection.execute(
                "UPDATE app.homes SET checkins_enabled = TRUE, updated_at = %s WHERE id = %s",
                (now, home_id),
            )
    else:
        connection.execute(
            """
            UPDATE app.home_consents
               SET revoked_at = %s, actor_role = %s, actor_is_person_at_home = %s
            WHERE home_id = %s AND member_id = %s AND purpose = %s AND revoked_at IS NULL
            """,
            (now, member[1], member[2], home_id, member_id, purpose),
        )
        if purpose == "check_ins":
            connection.execute(
                "UPDATE app.homes SET checkins_enabled = FALSE, updated_at = %s WHERE id = %s",
                (now, home_id),
            )
    connection.execute(
        """INSERT INTO app.direct_action_audit (
               home_id, actor_member_id, actor_user_id, actor_role,
               actor_is_person_at_home, action_type, detail
           ) VALUES (%s, %s, %s, %s, TRUE, 'set_resident_consent', %s)""",
        (
            home_id,
            member_id,
            user_id,
            member[1],
            Jsonb(
                {
                    "purpose": purpose,
                    "accepted": accepted,
                    "channel": channel,
                    "consent_text_version": consent_text_version,
                }
            ),
        ),
    )


def check_in_consent_active(connection: Connection[tuple[object, ...]], home_id: UUID) -> bool:
    """Return whether the home has both enabled check-ins and resident consent."""
    row = connection.execute(
        """
        SELECT h.checkins_enabled AND EXISTS (
            SELECT 1 FROM app.home_consents consent
            JOIN app.members resident ON resident.id = consent.member_id
            WHERE consent.home_id = h.id AND consent.purpose = 'check_ins'
              AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
              AND resident.invite_status = 'accepted'
        )
        FROM app.homes h WHERE h.id = %s
        """,
        (home_id,),
    ).fetchone()
    if row is None:
        raise CheckInError("NOT_FOUND", "The home does not exist")
    return row[0] is True


def resident_check_in_consent_active(
    connection: Connection[tuple[object, ...]], home_id: UUID, member_id: UUID | None = None
) -> bool:
    """Return whether an accepted resident has active check-in consent."""
    row = connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM app.home_consents consent
            JOIN app.members resident ON resident.id = consent.member_id
            WHERE consent.home_id = %s AND consent.purpose = 'check_ins'
              AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
              AND resident.invite_status = 'accepted'
              AND (%s IS NULL OR resident.id = %s)
        )
        """,
        (home_id, member_id, member_id),
    ).fetchone()
    return row is not None and row[0] is True


def resident_check_in_consent_member(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> UUID:
    """Return the single accepted resident with active check-in consent."""
    rows = connection.execute(
        """
        SELECT consent.member_id FROM app.home_consents consent
        JOIN app.members resident ON resident.id = consent.member_id
        WHERE consent.home_id = %s AND consent.purpose = 'check_ins'
          AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
          AND resident.invite_status = 'accepted'
        FOR SHARE OF resident
        """,
        (home_id,),
    ).fetchall()
    if not rows:
        raise CheckInError(
            "CONSENT_PENDING", "The person at home has not accepted check-in consent"
        )
    if len(rows) != 1 or not isinstance(rows[0][0], UUID):
        raise CheckInError("CONFLICT", "The home has more than one active resident consent")
    return rows[0][0]


def virtual_sensor_consent_active(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> bool:
    """Return whether an accepted person at home has active virtual-sensor consent."""
    row = connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM app.home_consents AS consent
            JOIN app.members AS resident ON resident.id = consent.member_id
            WHERE consent.home_id = %s AND consent.purpose = 'virtual_sensors'
              AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
              AND resident.invite_status = 'accepted'
        )
        """,
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid virtual-sensor consent state")
    return row[0]


def look_in_consent_active(connection: Connection[tuple[object, ...]], home_id: UUID) -> bool:
    """Return whether an accepted resident enabled look-in and it is not paused."""
    row = connection.execute(
        """SELECT NOT home.look_in_paused AND EXISTS (
               SELECT 1 FROM app.home_consents AS consent
               JOIN app.members AS resident ON resident.id = consent.member_id
               WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                 AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
                 AND resident.invite_status = 'accepted'
           ) FROM app.homes AS home WHERE home.id = %s""",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid look-in consent state")
    return row[0]
