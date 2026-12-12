"""OpenSpec: Five-step direct-URL template cloning keeps migration URLs isolated."""

from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from psycopg import connect
from psycopg.errors import CheckViolation, UniqueViolation
from psycopg.types.json import Jsonb
from scripts.run_migration_cycle import database_url_for
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from database_settings import DatabaseSettings

_PREVIOUS_REVISION = "027_package_watch_and_solar"
_PREFLIGHT_REVISION = "028_membership_preflight"


def _alembic_config() -> Config:
    """Build Alembic configuration from the repository's migration directory."""
    project_root = Path(__file__).parents[1]
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "packages/suresight_core/alembic"))
    return config


def _current_revision(database_url: str) -> str:
    """Read the migration revision installed in the disposable test database."""
    with connect(database_url) as connection:
        row = connection.execute("SELECT version_num FROM app.alembic_version").fetchone()
    if row is None or not isinstance(row[0], str):
        raise RuntimeError("Postgres did not return the current Alembic revision")
    return row[0]


def test_migration_cycle_url_targets_only_the_dedicated_database() -> None:
    actual = database_url_for(
        "postgresql://migrator:placeholder@localhost/maintenance?sslmode=disable"
    )

    assert actual == ("postgresql://migrator:placeholder@localhost/test_migrations?sslmode=disable")


def test_membership_preflight_reports_all_conflicting_home_and_user_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec household-role-permissions task 3.1: stop on legacy membership conflicts."""
    database_url = DatabaseSettings.load().database_url
    migration_url = make_url(database_url).update_query_dict(
        {"options": "-c role=suresight_migrator"}
    )
    monkeypatch.setenv("DATABASE_URL_DIRECT", migration_url.render_as_string(hide_password=False))
    config = _alembic_config()

    duplicate_home_id, holder_home_id, resident_home_id = (uuid4() for _ in range(3))
    duplicate_member_ids = (uuid4(), uuid4(), uuid4())
    duplicate_home_owner, duplicate_user, holder_home_owner, extra_holder_user = (
        uuid4() for _ in range(4)
    )
    resident_home_owner, first_resident_user, second_resident_user = (uuid4() for _ in range(3))
    home_ids = (duplicate_home_id, holder_home_id, resident_home_id)
    user_ids = (
        duplicate_home_owner,
        duplicate_user,
        holder_home_owner,
        extra_holder_user,
        resident_home_owner,
        first_resident_user,
        second_resident_user,
    )
    current_revision = _current_revision(database_url)
    if current_revision != _PREVIOUS_REVISION:
        command.downgrade(config, _PREVIOUS_REVISION)

    with connect(database_url, autocommit=True) as connection:
        for user_id in user_ids:
            connection.execute("INSERT INTO app.users (id) VALUES (%s)", (user_id,))
        connection.execute(
            """INSERT INTO app.homes (id, holder_user_id, name)
               VALUES (%s, %s, 'duplicate member fixture'),
                      (%s, %s, 'multiple holder fixture'),
                      (%s, %s, 'multiple resident fixture')""",
            (
                duplicate_home_id,
                duplicate_home_owner,
                holder_home_id,
                holder_home_owner,
                resident_home_id,
                resident_home_owner,
            ),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status,
                   channels
               ) VALUES
                   (gen_random_uuid(), %s, %s, 'duplicate-holder', 'Holder',
                    'holder', 'accepted', ARRAY['push', 'email']),
                   (%s, %s, %s, 'duplicate-manager', 'Manager',
                    'manager', 'accepted', ARRAY['push']),
                   (%s, %s, %s, 'duplicate-circle', 'Circle',
                    'circle_member', 'accepted', ARRAY['email']),
                   (%s, %s, %s, 'duplicate-pending', 'Circle pending',
                    'circle_member', 'pending', ARRAY['sms']),
                   (gen_random_uuid(), %s, %s, 'holder-owner', 'Holder',
                    'holder', 'accepted', ARRAY['push', 'email']),
                   (gen_random_uuid(), %s, %s, 'holder-extra', 'Extra holder',
                    'holder', 'accepted', ARRAY['push', 'email']),
                   (gen_random_uuid(), %s, %s, 'resident-holder', 'Holder',
                    'holder', 'accepted', ARRAY['push', 'email']),
                   (gen_random_uuid(), %s, %s, 'resident-one', 'Resident one',
                    'person_at_home', 'accepted', ARRAY['push', 'email']),
                   (gen_random_uuid(), %s, %s, 'resident-two', 'Resident two',
                    'person_at_home', 'accepted', ARRAY['push', 'email'])""",
            (
                duplicate_home_id,
                duplicate_home_owner,
                duplicate_member_ids[0],
                duplicate_home_id,
                duplicate_user,
                duplicate_member_ids[1],
                duplicate_home_id,
                duplicate_user,
                duplicate_member_ids[2],
                duplicate_home_id,
                duplicate_user,
                holder_home_id,
                holder_home_owner,
                holder_home_id,
                extra_holder_user,
                resident_home_id,
                resident_home_owner,
                resident_home_id,
                first_resident_user,
                resident_home_id,
                second_resident_user,
            ),
        )

    try:
        with pytest.raises(DBAPIError) as raised:
            command.upgrade(config, _PREFLIGHT_REVISION)
        report = str(raised.value)
        for identifier in (
            *home_ids,
            *duplicate_member_ids,
            duplicate_user,
            holder_home_owner,
            extra_holder_user,
            first_resident_user,
            second_resident_user,
        ):
            assert str(identifier) in report
        for issue in (
            "duplicate_membership_row",
            "multiple_accepted_holders",
            "multiple_accepted_residents",
            "holder_owner_mismatch",
            "conflicting_member_preferences",
        ):
            assert issue in report
        assert _current_revision(database_url) == _PREVIOUS_REVISION
    finally:
        with connect(database_url, autocommit=True) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = ANY(%s)", (list(home_ids),))
            connection.execute("DELETE FROM app.users WHERE id = ANY(%s)", (list(user_ids),))
        command.upgrade(config, "head")


def test_household_role_migration_converts_resident_flag_and_enforces_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec household-role-permissions task 3.2: convert roles without losing membership IDs."""
    database_url = DatabaseSettings.load().database_url
    migration_url = make_url(database_url).update_query_dict(
        {"options": "-c role=suresight_migrator"}
    )
    monkeypatch.setenv("DATABASE_URL_DIRECT", migration_url.render_as_string(hide_password=False))
    config = _alembic_config()
    if _current_revision(database_url) != _PREVIOUS_REVISION:
        command.downgrade(config, _PREFLIGHT_REVISION)

    home_id, holder_user_id, resident_user_id = uuid4(), uuid4(), uuid4()
    manager_user_ids = (uuid4(), uuid4())
    circle_user_ids = (uuid4(), uuid4())
    other_user_id = uuid4()
    pending_member_ids = (uuid4(), uuid4())
    holder_member_id, resident_member_id = uuid4(), uuid4()
    check_in_id, emergency_id, confirmation_id = uuid4(), uuid4(), uuid4()
    manager_member_ids = (uuid4(), uuid4())
    circle_member_ids = (uuid4(), uuid4())
    user_ids = (
        holder_user_id,
        resident_user_id,
        *manager_user_ids,
        *circle_user_ids,
        other_user_id,
    )
    with connect(database_url) as connection:
        for user_id in user_ids:
            connection.execute("INSERT INTO app.users (id) VALUES (%s)", (user_id,))
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, holder_user_id, "Role conversion fixture"),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status
               ) VALUES
                   (%s, %s, %s, 'holder', 'Holder', 'holder', 'accepted'),
                   (%s, %s, %s, 'resident', 'Resident', 'person_at_home', 'accepted'),
                   (%s, %s, %s, 'manager-one', 'Manager one', 'manager', 'accepted'),
                   (%s, %s, %s, 'manager-two', 'Manager two', 'manager', 'accepted'),
                   (%s, %s, %s, 'circle-one', 'Circle one', 'circle_member', 'accepted'),
                   (%s, %s, %s, 'circle-two', 'Circle two', 'circle_member', 'accepted'),
                   (%s, %s, NULL, 'pending-one', 'Pending one', 'person_at_home', 'pending'),
                   (%s, %s, NULL, 'pending-two', 'Pending two', 'person_at_home', 'pending')""",
            (
                holder_member_id,
                home_id,
                holder_user_id,
                resident_member_id,
                home_id,
                resident_user_id,
                manager_member_ids[0],
                home_id,
                manager_user_ids[0],
                manager_member_ids[1],
                home_id,
                manager_user_ids[1],
                circle_member_ids[0],
                home_id,
                circle_user_ids[0],
                circle_member_ids[1],
                home_id,
                circle_user_ids[1],
                pending_member_ids[0],
                home_id,
                pending_member_ids[1],
                home_id,
            ),
        )
        connection.execute(
            """UPDATE app.members
               SET can_look_in = TRUE, gets = ARRAY['check_ins'], channels = ARRAY['sms']
               WHERE id = %s""",
            (resident_member_id,),
        )
        connection.execute(
            """INSERT INTO app.check_ins (
                   id, home_id, short_ref, kind, scheduled_for, status,
                   confirmed_at, confirmed_via
               ) VALUES (%s, %s, 'answered', 'extra',
                         TIMESTAMPTZ '2026-12-11 12:00:00+00', 'confirmed',
                         TIMESTAMPTZ '2026-12-11 12:05:00+00', 'app')""",
            (check_in_id, home_id),
        )
        connection.execute(
            """INSERT INTO app.emergencies (
                   id, home_id, short_ref, check_in_id, reason, status,
                   claimed_by_member_id, claimed_at
               ) VALUES (%s, %s, 'help', %s, 'check_in_help', 'claimed', %s,
                         TIMESTAMPTZ '2026-12-11 12:06:00+00')""",
            (emergency_id, home_id, check_in_id, resident_member_id),
        )
        connection.execute(
            """INSERT INTO app.pending_confirmations (
                   id, home_id, actor_member_id, actor_user_id, actor_role,
                   actor_can_look_in, elicitation_id, approval_mode, channel,
                   required_approver_ids, approved_by_ids, changes, batch_hash,
                   status, expires_at
               ) VALUES (%s, %s, %s, %s, 'holder', TRUE, %s, 'multi_party', 'app',
                         %s, %s, %s, 'migration-audit-backfill', 'approved',
                         TIMESTAMPTZ '2026-12-11 12:15:00+00')""",
            (
                confirmation_id,
                home_id,
                holder_member_id,
                holder_user_id,
                f"approval-{confirmation_id}",
                [resident_member_id],
                [resident_member_id],
                Jsonb([]),
            ),
        )
        connection.execute(
            """INSERT INTO app.home_consents (
                   home_id, member_id, purpose, accepted_at, channel, consent_text_version
               ) VALUES (%s, %s, 'look_in', TIMESTAMPTZ '2026-12-11 12:00:00+00', 'app',
                         'migration-preflight-v1')""",
            (home_id, resident_member_id),
        )

    try:
        command.upgrade(config, "030_membership_audit_context")
        with connect(database_url) as connection:
            migrated_resident = connection.execute(
                """SELECT id, role, is_person_at_home, invite_status,
                          can_look_in, gets, channels
                   FROM app.members WHERE id = %s""",
                (resident_member_id,),
            ).fetchone()
            assert migrated_resident == (
                resident_member_id,
                "circle_member",
                True,
                "accepted",
                True,
                ["check_ins"],
                ["sms"],
            )
            assert connection.execute(
                """SELECT count(*) FROM app.home_consents
                   WHERE home_id = %s AND member_id = %s AND purpose = 'look_in'""",
                (home_id, resident_member_id),
            ).fetchone() == (1,)
            assert connection.execute(
                """SELECT confirmed_by_member_id, confirmed_by_user_id,
                          confirmed_by_role, confirmed_by_is_person_at_home
                   FROM app.check_ins WHERE id = %s""",
                (check_in_id,),
            ).fetchone() == (None, None, None, None)
            assert connection.execute(
                """SELECT opened_by_member_id, opened_by_user_id, opened_by_role,
                          opened_by_is_person_at_home, claimed_by_member_id,
                          claimed_by_user_id, claimed_by_role, claimed_by_is_person_at_home
                   FROM app.emergencies WHERE id = %s""",
                (emergency_id,),
            ).fetchone() == (
                None,
                None,
                None,
                None,
                resident_member_id,
                None,
                None,
                None,
            )
            assert connection.execute(
                """SELECT member_id, user_id, actor_role, actor_is_person_at_home, action
                   FROM app.confirmation_responses WHERE confirmation_id = %s""",
                (confirmation_id,),
            ).fetchone() == (
                resident_member_id,
                None,
                None,
                None,
                "approved",
            )
            assert connection.execute(
                """SELECT actor_role, actor_is_person_at_home FROM app.home_consents
                   WHERE home_id = %s AND member_id = %s AND purpose = 'look_in'""",
                (home_id, resident_member_id),
            ).fetchone() == (None, None)
            assert connection.execute(
                """SELECT count(*) FROM app.members
                   WHERE home_id = %s AND invite_status = 'accepted'
                     AND role = 'holder' AND user_id = %s""",
                (home_id, holder_user_id),
            ).fetchone() == (1,)
            assert connection.execute(
                """SELECT count(*) FROM app.members
                   WHERE home_id = %s AND is_person_at_home
                     AND invite_status = 'pending' AND user_id IS NULL
                     AND role = 'circle_member'""",
                (home_id,),
            ).fetchone() == (2,)
            assert connection.execute(
                """SELECT role, count(*) FROM app.members
                   WHERE home_id = %s AND invite_status = 'accepted'
                   GROUP BY role ORDER BY role""",
                (home_id,),
            ).fetchall() == [("circle_member", 3), ("holder", 1), ("manager", 2)]

            duplicate_member_id = uuid4()
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """INSERT INTO app.members (
                           id, home_id, user_id, short_ref, display_name, role, invite_status
                       ) VALUES (%s, %s, %s, 'duplicate-user', 'Duplicate user',
                                 'circle_member', 'accepted')""",
                    (duplicate_member_id, home_id, circle_user_ids[0]),
                )

            duplicate_pending_id = uuid4()
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """INSERT INTO app.members (
                           id, home_id, user_id, short_ref, display_name, role, invite_status
                       ) VALUES (%s, %s, %s, 'duplicate-pending-user', 'Duplicate pending',
                                 'circle_member', 'pending')""",
                    (duplicate_pending_id, home_id, circle_user_ids[0]),
                )

            second_resident_id = uuid4()
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """INSERT INTO app.members (
                           id, home_id, user_id, short_ref, display_name, role, invite_status,
                           is_person_at_home
                       ) VALUES (%s, %s, %s, 'second-resident', 'Second resident',
                                 'circle_member', 'accepted', TRUE)""",
                    (second_resident_id, home_id, other_user_id),
                )

            extra_pending_id = uuid4()
            connection.execute(
                """INSERT INTO app.members (
                       id, home_id, short_ref, display_name, role, invite_status,
                       is_person_at_home
                   ) VALUES (%s, %s, 'pending-three', 'Pending three',
                             'circle_member', 'pending', TRUE)""",
                (extra_pending_id, home_id),
            )
            assert connection.execute(
                """SELECT count(*) FROM app.members
                   WHERE home_id = %s AND invite_status = 'pending' AND user_id IS NULL""",
                (home_id,),
            ).fetchone() == (3,)
            with pytest.raises(CheckViolation), connection.transaction():
                mismatch_holder_id = uuid4()
                connection.execute(
                    """INSERT INTO app.members (
                           id, home_id, user_id, short_ref, display_name, role, invite_status
                       ) VALUES (%s, %s, %s, 'wrong-holder', 'Wrong holder',
                                 'holder', 'accepted')""",
                    (mismatch_holder_id, home_id, other_user_id),
                )
    finally:
        with connect(database_url, autocommit=True) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = ANY(%s)", (list(user_ids),))
        command.upgrade(config, "head")
