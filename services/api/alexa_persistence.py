"""Durable Alexa action persistence and worker scheduling."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, time
from typing import Literal, cast
from uuid import UUID

from psycopg import Connection, connect
from services.api.settings import Settings

from suresight_core.alexa.actions import (
    VoiceChange,
    answer_latest_check_in,
    apply_alexa_voice_change,
)
from suresight_core.alexa.reminders import AlexaRemindersClient
from suresight_core.checkins.consent import check_in_consent_active
from suresight_core.domain.errors import SureSightError
from suresight_core.emergencies.actions import apply_emergency_action
from suresight_core.jobs.worker_jobs import enqueue_worker_job


def answer_action(
    connection: Connection[tuple[object, ...]], account_id: str, answer: str
) -> tuple[UUID, str, UUID]:
    """Persist one resident response and open an emergency for a help answer."""
    with connection.transaction():
        result = answer_latest_check_in(
            connection,
            alexa_account_id=account_id,
            answer=cast(Literal["okay", "help", "later", "away"], answer),
            now=datetime.now(UTC),
        )
        return result


def anything_counts_enabled_action(
    connection: Connection[tuple[object, ...]], account_id: str
) -> bool:
    """Read the linked resident home's explicit open-response preference."""
    row = connection.execute(
        """SELECT home.anything_counts_enabled FROM app.members AS member
           JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.alexa_account_id = %s AND member.is_person_at_home IS TRUE
             AND member.invite_status = 'accepted'""",
        (account_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise ValueError("Alexa account is not linked to an accepted resident preference")
    return row[0]


def help_action(connection: Connection[tuple[object, ...]], account_id: str) -> UUID:
    """Create a ranked circle emergency from an authenticated resident request."""
    with connection.transaction():
        row = connection.execute(
            """SELECT home.id, member.id, member.user_id, member.role
               FROM app.members AS member
               JOIN app.homes AS home ON home.id = member.home_id
             WHERE member.alexa_account_id = %s AND member.is_person_at_home IS TRUE
                 AND member.invite_status = 'accepted'""",
            (account_id,),
        ).fetchone()
        if (
            row is None
            or not isinstance(row[0], UUID)
            or not isinstance(row[1], UUID)
            or not isinstance(row[2], UUID)
            or not isinstance(row[3], str)
        ):
            raise ValueError("Alexa account is not linked to an accepted resident")
        return apply_emergency_action(
            connection,
            action="send",
            home_id=row[0],
            emergency_id=None,
            member_id=row[1],
            user_id=row[2],
            member_role=row[3],
            member_is_person_at_home=True,
            reason="check_in_help",
            now=datetime.now(UTC),
        )


def voice_change_action(
    connection: Connection[tuple[object, ...]], account_id: str, change: str, value: str
) -> tuple[UUID, UUID]:
    """Apply a narrowly allowlisted, spoken resident change transactionally."""
    with connection.transaction():
        return apply_alexa_voice_change(
            connection,
            alexa_account_id=account_id,
            change=cast(VoiceChange, change),
            value=value,
            now=datetime.now(UTC),
        )


def run_database_action(
    settings: Settings,
    action: Callable[..., object],
    *arguments: object,
) -> object:
    """Open a bounded-time PgBouncer-safe connection and run one domain action."""
    with connect(
        settings.database_url,
        autocommit=True,
        prepare_threshold=None,
        connect_timeout=2,
    ) as connection:
        return action(connection, *arguments)


def synchronize_reminder(
    settings: Settings,
    reminders: AlexaRemindersClient,
    account_id: str,
    endpoint: str,
    token: str,
) -> str:
    """Synchronize the one-way reminder only after checking active consent."""
    with connect(
        settings.database_url,
        autocommit=True,
        prepare_threshold=None,
        connect_timeout=2,
    ) as connection:
        row = connection.execute(
            """SELECT home.id, home.checkins_enabled, home.checkin_time_local,
                      home.checkin_days, home.timezone
               FROM app.members AS member JOIN app.homes AS home ON home.id = member.home_id
               WHERE member.alexa_account_id = %s AND member.is_person_at_home IS TRUE
                 AND member.invite_status = 'accepted'""",
            (account_id,),
        ).fetchone()
        if row is None or not isinstance(row[0], UUID):
            raise ValueError("Alexa account is not linked to an accepted resident")
        if row[1] is not True:
            raise ValueError("Check-ins are not enabled")
        if (
            not isinstance(row[2], time)
            or not isinstance(row[3], list)
            or not isinstance(row[4], str)
        ):
            raise ValueError("The home check-in schedule is invalid")
        raw_days = cast(list[object], row[3])
        if any(type(day) is not int for day in raw_days):
            raise ValueError("The home check-in days are invalid")
        if not check_in_consent_active(connection, row[0]):
            raise ValueError("The person at home has not accepted check-in consent")
        return reminders.synchronize_daily_reminder(
            api_endpoint=endpoint,
            access_token=token,
            now=datetime.now(UTC),
            local_time=row[2],
            timezone=row[4],
            days=cast(list[int], raw_days),
        )


def enqueue_camera_check(
    connection: Connection[tuple[object, ...]],
    account_id: str,
    question: str,
    device: str,
    request_id: str,
    alexa_request_id: str,
) -> int:
    """Enqueue one idempotent live look for async delivery after the Alexa response."""
    row = connection.execute(
        """SELECT member.id, member.home_id FROM app.members AS member
           JOIN app.home_consents AS consent ON consent.member_id = member.id
                AND consent.home_id = member.home_id AND consent.purpose = 'look_in'
                AND consent.revoked_at IS NULL
           WHERE member.alexa_account_id = %s AND member.is_person_at_home IS TRUE
             AND member.invite_status = 'accepted'""",
        (account_id,),
    ).fetchone()
    if row is None or not isinstance(row[0], UUID) or not isinstance(row[1], UUID):
        raise SureSightError(
            "CONSENT_PENDING", "The person at home has not accepted look-in consent"
        )
    request_key = hashlib.sha256(alexa_request_id.encode("utf-8")).hexdigest()
    return enqueue_worker_job(
        connection,
        kind="camera_look",
        home_id=row[1],
        payload={
            "member_id": str(row[0]),
            "question": question[:300],
            "device": device[:80],
            "delivery_channel": "alexa",
        },
        run_at=datetime.now(UTC),
        request_id=request_id,
        idempotency_key=f"alexa-camera-check:{request_key}",
    )


def response(text: str) -> dict[str, object]:
    """Build a privacy-safe plain-text Alexa response."""
    return {
        "version": "1.0",
        "response": {
            "outputSpeech": {"type": "PlainText", "text": text},
            "shouldEndSession": True,
        },
    }
