"""Real-Postgres coverage for resident consent and check-in limits."""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from psycopg import connect

from database_settings import DatabaseSettings
from suresight_core.checkins.actions import (
    answer_check_in,
    create_extra_check_in,
)
from suresight_core.checkins.consent import (
    check_in_consent_active,
    record_person_at_home_consent,
)
from suresight_core.checkins.errors import CheckInError
from suresight_core.db.pools import create_runtime_pool
from suresight_core.db.usage_counters import UsageLimitError, consume_daily_usage
from suresight_core.emergencies.actions import apply_emergency_action, escalate_missed_check_in
from suresight_core.emergencies.errors import EmergencyError


def _dsn() -> str:
    return DatabaseSettings.load().database_url


@pytest.fixture
def checkin_members() -> Iterator[tuple[UUID, UUID, UUID, UUID, UUID]]:
    """Create a home, holder, and accepted person-at-home member."""
    user_id, resident_user_id, home_id, holder_id, resident_id = (uuid4() for _ in range(5))
    with connect(_dsn()) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, 'Stage 2')", (user_id,)
        )
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, 'Resident')",
            (resident_user_id,),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'Stage 2 home')",
            (home_id, user_id),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status
            ) VALUES (%s, %s, %s, %s, 'Holder', 'holder', 'accepted')
            """,
            (holder_id, home_id, user_id, f"m-{uuid4().hex[:8]}"),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status
            ) VALUES (%s, %s, %s, %s, 'Resident', 'person_at_home', 'accepted')
            """,
            (resident_id, home_id, resident_user_id, f"m-{uuid4().hex[:8]}"),
        )
    yield home_id, holder_id, resident_id, user_id, resident_user_id
    with connect(_dsn()) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (resident_user_id,))


def test_checkin_requires_opt_in_and_person_at_home_consent(
    checkin_members: tuple[UUID, UUID, UUID, UUID, UUID],
) -> None:
    """Default opt-out and resident consent both gate the check-in workflow."""
    home_id, holder_id, resident_id, holder_user_id, resident_user_id = checkin_members
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    with connect(_dsn()) as connection:
        assert connection.execute(
            "SELECT checkins_enabled FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone() == (False,)
        assert not check_in_consent_active(connection, home_id)
        with pytest.raises(CheckInError, match="has not accepted"):
            create_extra_check_in(
                connection,
                home_id=home_id,
                member_id=holder_id,
                user_id=holder_user_id,
                member_role="holder",
                now=now,
            )
        with pytest.raises(CheckInError, match="Only the person at home"):
            record_person_at_home_consent(
                connection,
                home_id=home_id,
                member_id=resident_id,
                user_id=uuid4(),
                purpose="check_ins",
                accepted=True,
                channel="app",
                consent_text_version="check-ins-v1",
                now=now,
            )
        record_person_at_home_consent(
            connection,
            home_id=home_id,
            member_id=resident_id,
            user_id=resident_user_id,
            purpose="check_ins",
            accepted=True,
            channel="app",
            consent_text_version="check-ins-v1",
            now=now,
        )
        assert check_in_consent_active(connection, home_id)
        assert connection.execute(
            "SELECT checkins_enabled FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone() == (True,)
        assert connection.execute(
            """
            SELECT member_id, accepted_at, channel, consent_text_version
            FROM app.home_consents WHERE home_id = %s AND purpose = 'check_ins'
            """,
            (home_id,),
        ).fetchone() == (resident_id, now, "app", "check-ins-v1")
        check_in_id = create_extra_check_in(
            connection,
            home_id=home_id,
            member_id=holder_id,
            user_id=holder_user_id,
            member_role="holder",
            now=now,
        )
        assert (
            answer_check_in(
                connection,
                home_id=home_id,
                check_in_id=check_in_id,
                member_id=resident_id,
                user_id=resident_user_id,
                member_role="person_at_home",
                channel="alexa",
                answer="later",
                now=now,
            )
            == "LATER_USED"
        )
        with pytest.raises(CheckInError, match="one-time later"):
            answer_check_in(
                connection,
                home_id=home_id,
                check_in_id=check_in_id,
                member_id=resident_id,
                user_id=resident_user_id,
                member_role="person_at_home",
                channel="app",
                answer="later",
                now=now,
            )
        assert (
            answer_check_in(
                connection,
                home_id=home_id,
                check_in_id=check_in_id,
                member_id=resident_id,
                user_id=resident_user_id,
                member_role="person_at_home",
                channel="sms",
                answer="away",
                now=now,
            )
            == "AWAY"
        )
        help_check_in_id = create_extra_check_in(
            connection,
            home_id=home_id,
            member_id=holder_id,
            user_id=holder_user_id,
            member_role="holder",
            now=now,
        )
        assert connection.execute(
            """
            SELECT count FROM app.usage_counters
            WHERE home_id = %s AND member_id = %s AND kind = 'extra_check_in'
            """,
            (home_id, resident_id),
        ).fetchone() == (2,)
        assert (
            answer_check_in(
                connection,
                home_id=home_id,
                check_in_id=help_check_in_id,
                member_id=resident_id,
                user_id=resident_user_id,
                member_role="person_at_home",
                channel="app",
                answer="help",
                now=now,
            )
            == "HELP"
        )
        emergency = connection.execute(
            """
            SELECT id, reason, status FROM app.emergencies
            WHERE home_id = %s AND check_in_id = %s
            """,
            (home_id, help_check_in_id),
        ).fetchone()
        assert emergency is not None and emergency[1:] == ("check_in_help", "open")
        assert connection.execute(
            """
            SELECT kind, payload->>'emergency_id' FROM app.worker_jobs
            WHERE home_id = %s AND idempotency_key = %s
            """,
            (home_id, f"emergency-wave:{emergency[0]}:1"),
        ).fetchone() == ("emergency_wave", str(emergency[0]))
        missed_check_in_id = create_extra_check_in(
            connection,
            home_id=home_id,
            member_id=holder_id,
            user_id=holder_user_id,
            member_role="holder",
            now=now,
        )
        with pytest.raises(EmergencyError, match="Only the system agent"):
            escalate_missed_check_in(
                connection,
                home_id=home_id,
                check_in_id=missed_check_in_id,
                actor_role="holder",
                now=now,
            )
        missed_emergency_id = escalate_missed_check_in(
            connection,
            home_id=home_id,
            check_in_id=missed_check_in_id,
            actor_role="system_agent",
            now=now,
        )
        assert connection.execute(
            "SELECT status FROM app.check_ins WHERE id = %s", (missed_check_in_id,)
        ).fetchone() == ("missed",)
        assert connection.execute(
            "SELECT reason, check_in_id FROM app.emergencies WHERE id = %s",
            (missed_emergency_id,),
        ).fetchone() == ("check_in_missed", missed_check_in_id)
        assert (
            escalate_missed_check_in(
                connection,
                home_id=home_id,
                check_in_id=missed_check_in_id,
                actor_role="system_agent",
                now=now,
            )
            == missed_emergency_id
        )
        with pytest.raises(UsageLimitError, match="daily limit is 3"):
            create_extra_check_in(
                connection,
                home_id=home_id,
                member_id=holder_id,
                user_id=holder_user_id,
                member_role="holder",
                now=now,
            )
        record_person_at_home_consent(
            connection,
            home_id=home_id,
            member_id=resident_id,
            user_id=resident_user_id,
            purpose="check_ins",
            accepted=False,
            channel="app",
            consent_text_version="check-ins-v1",
            now=now,
        )
        assert not check_in_consent_active(connection, home_id)
        assert connection.execute(
            "SELECT checkins_enabled FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone() == (False,)


def test_daily_usage_caps_and_emergency_sender_role(
    checkin_members: tuple[UUID, UUID, UUID, UUID, UUID],
) -> None:
    """Daily caps are bounded and only system-agent sessions open emergencies."""
    home_id, holder_id, _, holder_user_id, _ = checkin_members
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    with connect(_dsn()) as connection:
        for _ in range(3):
            consume_daily_usage(
                connection, home_id, holder_id, "extra_check_in", now, "America/New_York"
            )
        with pytest.raises(UsageLimitError, match="extra_check_in daily limit"):
            consume_daily_usage(
                connection, home_id, holder_id, "extra_check_in", now, "America/New_York"
            )
        for _ in range(2):
            consume_daily_usage(
                connection, home_id, holder_id, "invite_link", now, "America/New_York"
            )
        with pytest.raises(UsageLimitError, match="invite_link daily limit"):
            consume_daily_usage(
                connection, home_id, holder_id, "invite_link", now, "America/New_York"
            )
        with pytest.raises(EmergencyError, match="Only the system agent"):
            apply_emergency_action(
                connection,
                action="send",
                home_id=home_id,
                emergency_id=None,
                member_id=holder_id,
                user_id=holder_user_id,
                member_role="holder",
                reason="check_in_help",
                now=now,
            )
        emergency_id = apply_emergency_action(
            connection,
            action="send",
            home_id=home_id,
            emergency_id=None,
            member_id=None,
            user_id=None,
            member_role="system_agent",
            reason="check_in_help",
            now=now,
        )
        assert connection.execute(
            "SELECT reason, status FROM app.emergencies WHERE id = %s", (emergency_id,)
        ).fetchone() == ("check_in_help", "open")


def test_parallel_daily_usage_never_exceeds_limit(
    checkin_members: tuple[UUID, UUID, UUID, UUID, UUID],
) -> None:
    """Concurrent requests can consume no more than the configured daily cap."""
    home_id, holder_id, _, _, _ = checkin_members
    now = datetime(2026, 12, 9, 15, tzinfo=UTC)
    pool = create_runtime_pool(_dsn(), min_size=8, max_size=8)
    try:

        def consume(_: int) -> int | None:
            with pool.connection() as connection:
                try:
                    return consume_daily_usage(
                        connection,
                        home_id,
                        holder_id,
                        "extra_check_in",
                        now,
                        "America/New_York",
                    )
                except UsageLimitError:
                    return None

        with ThreadPoolExecutor(max_workers=8) as executor:
            counts = list(executor.map(consume, range(8)))
    finally:
        pool.close()
    assert sorted(value for value in counts if value is not None) == [1, 2, 3]
    assert sum(value is None for value in counts) == 5
