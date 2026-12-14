"""Account-holder consent records for camera and Alexa features."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.types.json import Jsonb

from suresight_core.domain.errors import SureSightError

ConsentPurpose = Literal["look_in", "virtual_sensors"]
VerifiedConsentChannel = Literal["app", "alexa"]


def record_account_holder_consent(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    member_id: UUID,
    user_id: UUID,
    purpose: ConsentPurpose,
    accepted: bool,
    channel: VerifiedConsentChannel,
    consent_text_version: str,
    now: datetime,
) -> None:
    """Persist or revoke consent from the verified account holder."""
    member = connection.execute(
        """SELECT user_id, role, is_person_at_home FROM app.members
           WHERE id = %s AND home_id = %s AND invite_status = 'accepted'
           FOR UPDATE""",
        (member_id, home_id),
    ).fetchone()
    if member is None or member[0] != user_id or member[1] != "holder":
        raise SureSightError("FORBIDDEN_ROLE", "Only the account holder can set this consent")
    if channel not in {"app", "alexa"}:
        raise SureSightError("FORBIDDEN_ROLE", "This channel cannot record account-holder consent")
    if accepted and (not consent_text_version or len(consent_text_version) > 80):
        raise SureSightError("VALIDATION", "A consent text version is required")
    if accepted:
        connection.execute(
            """INSERT INTO app.home_consents (
                   home_id, member_id, purpose, accepted_at, channel,
                   consent_text_version, revoked_at, actor_role, actor_is_person_at_home
               ) VALUES (%s, %s, %s, %s, %s, %s, NULL, %s, %s)
               ON CONFLICT (home_id, member_id, purpose)
               DO UPDATE SET accepted_at = EXCLUDED.accepted_at, channel = EXCLUDED.channel,
                   consent_text_version = EXCLUDED.consent_text_version, revoked_at = NULL,
                   actor_role = EXCLUDED.actor_role,
                   actor_is_person_at_home = EXCLUDED.actor_is_person_at_home""",
            (
                home_id,
                member_id,
                purpose,
                now,
                channel,
                consent_text_version,
                member[1],
                member[2],
            ),
        )
    else:
        connection.execute(
            """UPDATE app.home_consents
               SET revoked_at = %s, actor_role = %s, actor_is_person_at_home = %s
               WHERE home_id = %s AND member_id = %s AND purpose = %s
                 AND revoked_at IS NULL""",
            (now, member[1], member[2], home_id, member_id, purpose),
        )
    connection.execute(
        """INSERT INTO app.direct_action_audit (
               home_id, actor_member_id, actor_user_id, actor_role,
               actor_is_person_at_home, action_type, detail
           ) VALUES (%s, %s, %s, %s, %s, 'set_account_holder_consent', %s)""",
        (
            home_id,
            member_id,
            user_id,
            member[1],
            member[2],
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


def virtual_sensor_consent_active(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> bool:
    """Return whether the account holder has active virtual-sensor consent."""
    row = connection.execute(
        """SELECT EXISTS (
               SELECT 1 FROM app.home_consents AS consent
               JOIN app.members AS member ON member.id = consent.member_id
               WHERE consent.home_id = %s AND consent.purpose = 'virtual_sensors'
                 AND consent.revoked_at IS NULL AND member.role = 'holder'
                 AND member.invite_status = 'accepted'
           )""",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid virtual-sensor consent state")
    return row[0]


def look_in_consent_active(connection: Connection[tuple[object, ...]], home_id: UUID) -> bool:
    """Return whether the account holder enabled camera access and it is not paused."""
    row = connection.execute(
        """SELECT NOT home.look_in_paused AND EXISTS (
               SELECT 1 FROM app.home_consents AS consent
               JOIN app.members AS member ON member.id = consent.member_id
               WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                 AND consent.revoked_at IS NULL AND member.role = 'holder'
                 AND member.invite_status = 'accepted'
           ) FROM app.homes AS home WHERE home.id = %s""",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid look-in consent state")
    return row[0]
