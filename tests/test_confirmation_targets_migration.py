"""Real-Postgres checks for the additive confirmation-target migration."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from psycopg import connect
from psycopg.errors import CheckViolation, ForeignKeyViolation, UniqueViolation
from sqlalchemy.engine import make_url

from database_settings import DatabaseSettings

_BASE_REVISION = "001_stage1_core"
_INTERMEDIATE_REVISIONS = {
    "002_confirmation_targets",
    "003_checkin_enabled",
    "004_invitation_delivery_secret",
    "006_unclaimed_ring_tokens",
    "007_ring_media_sessions",
    "008_ring_integration_completion",
    "009_checkin_consent",
    "010_delivery_provider_state",
    "011_phone_verification_state",
    "012_worker_job_requeue_audit",
    "013_web_auth_state",
    "014_drop_legacy_checkin_flag",
    "015_sms_inbound_events",
    "016_agent_thread_registry",
    "017_worker_camera_weather",
    "018_census_weather_locations",
    "019_camera_check_delivery",
    "020_camera_consent_read_access",
    "021_battery_watch_per_camera",
    "022_live_camera_sessions",
    "023_live_camera_close_retries",
    "024_worker_job_traceparent",
    "025_slo_evaluations",
    "026_alexa_smart_home_sensors",
    "027_package_watch_and_solar",
    "028_membership_preflight",
    "029_household_role_model",
    "030_membership_audit_context",
    "031_ring_home_activity_event",
    "032_alexa_sensor_transitions",
    "033_package_crop_references",
    "034_camera_observation_health",
    "035_camera_event_checks",
    "036_ring_device_coverage",
    "037_delivered_camera_snapshots",
    "038_single_holder_account_deletion",
    "039_package_followup_caps",
    "040_ring_camera_classification",
    "041_condition_alert_outbox",
    "042_remove_checkin_sms_emergency",
    "043_change_review_preference",
    "044_ring_passwordless_limits",
    "045_ring_passwordless_ip_scope",
    "046_waitlist_signups",
    "047_ring_posted_before_discovery",
    "048_ring_activation_lease",
}
_TARGET_REVISION = "005_confirmation_notice"
_HEAD_REVISION = "048_ring_activation_lease"


def _alembic_config() -> Config:
    """Build Alembic config from the repository root without absolute paths."""
    project_root = Path(__file__).parents[1]
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "packages/suresight_core/alembic"))
    return config


def _current_revision(database_url: str) -> str:
    """Read the currently applied schema revision from real Postgres."""
    with connect(database_url, autocommit=True) as connection:
        row = connection.execute("SELECT version_num FROM app.alembic_version").fetchone()
    if row is None or not isinstance(row[0], str):
        raise RuntimeError("Postgres did not return the current Alembic revision")
    return row[0]


def test_confirmation_targets_upgrade_downgrade_and_constraints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check defaults, checks, same-home scoping, and repeatable Alembic transitions."""
    database_url = DatabaseSettings.load().database_url
    migration_url = make_url(database_url).update_query_dict(
        {"options": "-c role=suresight_migrator"}
    )
    monkeypatch.setenv("DATABASE_URL_DIRECT", migration_url.render_as_string(hide_password=False))
    config = _alembic_config()

    current_revision = _current_revision(database_url)
    if current_revision in _INTERMEDIATE_REVISIONS | {_TARGET_REVISION}:
        command.downgrade(config, _BASE_REVISION)
    elif current_revision != _BASE_REVISION:
        raise AssertionError(
            f"Expected {_BASE_REVISION}, {_TARGET_REVISION}, or a known intermediate revision, "
            f"got {current_revision}"
        )

    backfill_user_id, backfill_home_id, backfill_member_id, backfill_confirmation_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    backfill_now = datetime.now(UTC)
    with connect(database_url, autocommit=True) as connection:
        leftovers = connection.execute(
            """
            SELECT home.id, home.holder_user_id
            FROM app.homes AS home
            WHERE EXISTS (
                SELECT 1 FROM app.members AS member
                WHERE member.home_id = home.id
                  AND (
                      member.short_ref = 'migration-backfill-member'
                      OR member.short_ref = 'backfill-1'
                  )
            ) OR EXISTS (
                SELECT 1 FROM app.pending_confirmations AS confirmation
                WHERE confirmation.home_id = home.id AND confirmation.batch_hash = 'backfill-hash'
            )
            """
        ).fetchall()
        for leftover_home_id, leftover_user_id in leftovers:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (leftover_home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (leftover_user_id,))

        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (backfill_user_id,))
        connection.execute(
            """
            INSERT INTO app.homes (id, holder_user_id, name, media_sharing_enabled)
            VALUES (%s, %s, 'migration-backfill-fixture', TRUE)
            """,
            (backfill_home_id, backfill_user_id),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status, can_look_in
            ) VALUES (
                %s, %s, %s, 'migration-backfill-member', 'Migration backfill probe',
                'manager', 'accepted', TRUE
            )
            """,
            (backfill_member_id, backfill_home_id, backfill_user_id),
        )
        connection.execute(
            """
            INSERT INTO app.pending_confirmations (
                id, home_id, actor_member_id, elicitation_id, approval_mode,
                required_approver_ids, changes, batch_hash, expires_at
            ) VALUES (%s, %s, %s, %s, 'caller_only', %s, '[]', 'backfill-hash', %s)
            """,
            (
                backfill_confirmation_id,
                backfill_home_id,
                backfill_member_id,
                f"elicit-{uuid4()}",
                [backfill_member_id],
                backfill_now + timedelta(minutes=15),
            ),
        )

    command.upgrade(config, _TARGET_REVISION)
    assert _current_revision(database_url) == _TARGET_REVISION
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """
            SELECT actor_user_id, actor_role, actor_can_look_in
            FROM app.pending_confirmations WHERE id = %s
            """,
            (backfill_confirmation_id,),
        ).fetchone() == (backfill_user_id, "manager", True)
        assert connection.execute(
            """
            SELECT media_photos_enabled, media_clips_enabled
            FROM app.homes WHERE id = %s
            """,
            (backfill_home_id,),
        ).fetchone() == (True, True)
        assert connection.execute(
            "SELECT checkin_enabled FROM app.homes WHERE id = %s", (backfill_home_id,)
        ).fetchone() == (True,)
        connection.execute("DELETE FROM app.homes WHERE id = %s", (backfill_home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (backfill_user_id,))

    now = datetime.now(UTC)
    home_id, other_home_id = uuid4(), uuid4()
    user_id, other_user_id = uuid4(), uuid4()
    cascade_home_id, cascade_user_id = uuid4(), uuid4()
    member_id, other_member_id = uuid4(), uuid4()
    cascade_member_id = uuid4()
    device_id, confirmation_id, other_confirmation_id = uuid4(), uuid4(), uuid4()
    third_member_id = uuid4()
    cascade_device_id, cascade_watch_id = uuid4(), uuid4()
    source_change_id, undo_change_id = uuid4(), uuid4()

    with connect(database_url) as connection:
        try:
            connection.execute(
                "INSERT INTO app.users (id) VALUES (%s), (%s), (%s)",
                (user_id, other_user_id, cascade_user_id),
            )
            connection.execute(
                """
                INSERT INTO app.homes (id, holder_user_id, name)
                VALUES (%s, %s, 'primary'), (%s, %s, 'other'), (%s, %s, 'cascade')
                """,
                (home_id, user_id, other_home_id, other_user_id, cascade_home_id, cascade_user_id),
            )
            defaults = connection.execute(
                """
                SELECT checkin_enabled, checkin_days, checkin_channel, media_photos_enabled,
                       media_clips_enabled, nightly_sweep_notify_member_ids,
                       storm_check_notify_member_ids
                FROM app.homes WHERE id = %s
                """,
                (home_id,),
            ).fetchone()
            assert defaults == (True, [1, 2, 3, 4, 5, 6, 7], "alexa", False, False, [], [])
            connection.execute(
                "UPDATE app.homes SET checkin_enabled = FALSE WHERE id = %s", (home_id,)
            )
            assert connection.execute(
                "SELECT checkin_enabled, checkin_days FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone() == (False, [1, 2, 3, 4, 5, 6, 7])

            connection.execute(
                """
                INSERT INTO app.members (id, home_id, short_ref, display_name, role, invite_status)
                VALUES (%s, %s, 'person-1', 'Primary', 'holder', 'accepted'),
                       (%s, %s, 'person-2', 'Other', 'holder', 'accepted'),
                       (%s, %s, 'person-3', 'Third', 'manager', 'accepted'),
                       (%s, %s, 'cascade-1', 'Cascade', 'holder', 'accepted')
                """,
                (
                    member_id,
                    home_id,
                    other_member_id,
                    other_home_id,
                    third_member_id,
                    home_id,
                    cascade_member_id,
                    cascade_home_id,
                ),
            )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.homes SET nightly_sweep_notify_member_ids = %s WHERE id = %s",
                    ([other_member_id], home_id),
                )

            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.homes SET checkin_channel = 'fax' WHERE id = %s",
                    (home_id,),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.homes SET checkin_days = ARRAY[0]::SMALLINT[] WHERE id = %s",
                    (home_id,),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.homes SET checkin_days = ARRAY[]::SMALLINT[] WHERE id = %s",
                    (home_id,),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.homes SET checkin_days = ARRAY[1, 1]::SMALLINT[] WHERE id = %s",
                    (home_id,),
                )

            connection.execute(
                """
                INSERT INTO app.devices (id, home_id, ring_device_id, short_ref, name)
                VALUES (%s, %s, 'ring-1', 'cam-1', 'Front')
                """,
                (device_id, home_id),
            )
            watch_id = uuid4()
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.watches (
                        id, home_id, device_id, created_by_member_id, question, expires_at,
                        every_minutes, notify_member_ids
                    ) VALUES (%s, %s, %s, %s, 'Wrong home', %s, 30, %s)
                    """,
                    (
                        uuid4(),
                        home_id,
                        device_id,
                        member_id,
                        now + timedelta(days=1),
                        [other_member_id],
                    ),
                )
            connection.execute(
                """
                INSERT INTO app.watches (
                    id, home_id, device_id, created_by_member_id, question, expires_at,
                    at_times, notify_member_ids
                ) VALUES (%s, %s, %s, %s, 'Is the porch clear?', %s, %s, %s)
                """,
                (
                    watch_id,
                    home_id,
                    device_id,
                    member_id,
                    now + timedelta(days=1),
                    [time(9)],
                    [member_id],
                ),
            )
            connection.execute(
                "UPDATE app.homes SET nightly_sweep_notify_member_ids = %s WHERE id = %s",
                ([member_id], home_id),
            )
            connection.execute(
                "UPDATE app.homes SET storm_check_notify_member_ids = %s WHERE id = %s",
                ([cascade_member_id], cascade_home_id),
            )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute("DELETE FROM app.members WHERE id = %s", (member_id,))
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.members SET home_id = %s WHERE id = %s",
                    (other_home_id, member_id),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.watches SET at_times = %s, every_minutes = 20 WHERE id = %s",
                    ([time(10)], watch_id),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.watches SET at_times = %s WHERE id = %s",
                    ([], watch_id),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.watches SET at_times = %s WHERE id = %s",
                    ([time(22, 0), time(22, 0)], watch_id),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.watches SET every_minutes = 0 WHERE id = %s",
                    (watch_id,),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.watches SET notify_member_ids = %s WHERE id = %s",
                    ([other_member_id], watch_id),
                )

            connection.execute(
                """
                INSERT INTO app.devices (id, home_id, ring_device_id, short_ref, name)
                VALUES (%s, %s, 'ring-cascade', 'cam-cascade', 'Cascade')
                """,
                (cascade_device_id, cascade_home_id),
            )
            connection.execute(
                """
                INSERT INTO app.watches (
                    id, home_id, device_id, created_by_member_id, question, expires_at,
                    every_minutes, notify_member_ids
                ) VALUES (%s, %s, %s, %s, 'Cascade test', %s, 30, %s)
                """,
                (
                    cascade_watch_id,
                    cascade_home_id,
                    cascade_device_id,
                    cascade_member_id,
                    now + timedelta(days=1),
                    [cascade_member_id],
                ),
            )
            connection.execute("DELETE FROM app.homes WHERE id = %s", (cascade_home_id,))
            assert connection.execute(
                "SELECT count(*) FROM app.members WHERE id = %s", (cascade_member_id,)
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT count(*) FROM app.watches WHERE id = %s", (cascade_watch_id,)
            ).fetchone() == (0,)

            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.pending_confirmations (
                        id, home_id, actor_member_id, elicitation_id, approval_mode,
                        required_approver_ids, changes, batch_hash, expires_at
                    ) VALUES (%s, %s, %s, %s, 'caller_only', %s, '[]', 'missing-snapshot', %s)
                    """,
                    (
                        uuid4(),
                        home_id,
                        member_id,
                        f"elicit-{uuid4()}",
                        [member_id],
                        now + timedelta(minutes=15),
                    ),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.pending_confirmations (
                        id, home_id, actor_member_id, elicitation_id, approval_mode,
                        required_approver_ids, changes, batch_hash, expires_at,
                        actor_user_id, actor_role, actor_can_look_in
                    ) VALUES (%s, %s, %s, %s, 'caller_only', %s, '[]', 'system-agent', %s,
                              %s, 'system_agent', FALSE)
                    """,
                    (
                        uuid4(),
                        home_id,
                        member_id,
                        f"elicit-{uuid4()}",
                        [member_id],
                        now + timedelta(minutes=15),
                        user_id,
                    ),
                )
            connection.execute(
                """
                INSERT INTO app.pending_confirmations (
                    id, home_id, actor_member_id, elicitation_id, approval_mode,
                    required_approver_ids, changes, batch_hash, expires_at, status,
                    actor_user_id, actor_role, actor_can_look_in
                ) VALUES (%s, %s, %s, %s, 'caller_only', %s, '[]', 'test-hash', %s,
                          'approved', %s, 'holder', FALSE)
                """,
                (
                    confirmation_id,
                    home_id,
                    member_id,
                    f"elicit-{uuid4()}",
                    [member_id],
                    now + timedelta(minutes=15),
                    user_id,
                ),
            )
            connection.execute(
                """
                INSERT INTO app.pending_confirmations (
                    id, home_id, actor_member_id, elicitation_id, approval_mode,
                    required_approver_ids, changes, batch_hash, expires_at, status,
                    actor_user_id, actor_role, actor_can_look_in
                ) VALUES (%s, %s, %s, %s, 'caller_only', %s, '[]', 'second-hash', %s,
                          'approved', %s, 'holder', FALSE)
                """,
                (
                    other_confirmation_id,
                    home_id,
                    member_id,
                    f"elicit-{uuid4()}",
                    [member_id],
                    now + timedelta(minutes=15),
                    user_id,
                ),
            )
            invitation_id = uuid4()
            connection.execute(
                """
                INSERT INTO app.member_invitations (
                    id, home_id, member_id, contact, token_hash, expires_at
                )
                VALUES (%s, %s, %s, 'person@example.test', 'hash-one', %s)
                """,
                (invitation_id, home_id, member_id, now + timedelta(days=1)),
            )
            assert connection.execute(
                """
                SELECT status, token_key_version, token_enc
                FROM app.member_invitations WHERE id = %s
                """,
                (invitation_id,),
            ).fetchone() == ("pending", 1, None)
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.member_invitations SET token_enc = %s WHERE id = %s",
                    (b"short", invitation_id),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    "UPDATE app.member_invitations SET token_key_version = 0 WHERE id = %s",
                    (invitation_id,),
                )
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.member_invitations (
                        id, home_id, member_id, contact, token_hash, expires_at
                    ) VALUES (%s, %s, %s, 'another@example.test', 'hash-two', %s)
                    """,
                    (uuid4(), home_id, member_id, now + timedelta(days=1)),
                )
            with pytest.raises(ForeignKeyViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.member_invitations (
                        id, home_id, member_id, contact, token_hash, expires_at
                    ) VALUES (%s, %s, %s, 'wrong-home@example.test', 'hash-three', %s)
                    """,
                    (uuid4(), home_id, other_member_id, now + timedelta(days=1)),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.member_invitations (
                        id, home_id, member_id, contact, token_hash, expires_at
                    ) VALUES (%s, %s, %s, ' ', 'blank-contact', %s)
                    """,
                    (uuid4(), home_id, third_member_id, now + timedelta(days=1)),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.member_invitations (
                        id, home_id, member_id, contact, token_hash, expires_at
                    ) VALUES (%s, %s, %s, 'third@example.test', '', %s)
                    """,
                    (uuid4(), home_id, third_member_id, now + timedelta(days=1)),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.member_invitations (
                        id, home_id, member_id, contact, token_hash, status, expires_at
                    ) VALUES (%s, %s, %s, 'third@example.test', 'invalid-status', 'sent', %s)
                    """,
                    (uuid4(), home_id, third_member_id, now + timedelta(days=1)),
                )
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.member_invitations (
                        id, home_id, member_id, contact, token_hash, expires_at
                    ) VALUES (%s, %s, %s, 'third@example.test', 'hash-one', %s)
                    """,
                    (uuid4(), home_id, third_member_id, now + timedelta(days=1)),
                )

            export_id = uuid4()
            connection.execute(
                """
                INSERT INTO app.data_exports (id, home_id, requested_by_member_id, confirmation_id)
                VALUES (%s, %s, %s, %s)
                """,
                (export_id, home_id, member_id, confirmation_id),
            )
            assert connection.execute(
                "SELECT status FROM app.data_exports WHERE id = %s", (export_id,)
            ).fetchone() == ("pending",)
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.data_exports (
                        id, home_id, requested_by_member_id, confirmation_id
                    ) VALUES (%s, %s, %s, %s)
                    """,
                    (uuid4(), home_id, member_id, confirmation_id),
                )
            with pytest.raises(ForeignKeyViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.data_exports (
                        id, home_id, requested_by_member_id, confirmation_id
                    ) VALUES (%s, %s, %s, %s)
                    """,
                    (uuid4(), home_id, other_member_id, other_confirmation_id),
                )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.data_exports (
                        id, home_id, requested_by_member_id, confirmation_id, status
                    ) VALUES (%s, %s, %s, %s, 'queued')
                    """,
                    (uuid4(), home_id, member_id, other_confirmation_id),
                )

            connection.execute(
                """
                INSERT INTO app.change_log (
                    id, home_id, short_ref, confirmation_id, actor_member_id, change_type
                ) VALUES (%s, %s, 'ch-1', %s, %s, 'set_away')
                """,
                (source_change_id, home_id, confirmation_id, member_id),
            )
            connection.execute(
                """
                INSERT INTO app.change_log (
                    id, home_id, short_ref, confirmation_id, actor_member_id, change_type,
                    reverses_change_id
                ) VALUES (%s, %s, 'ch-2', %s, %s, 'undo', %s)
                """,
                (undo_change_id, home_id, confirmation_id, member_id, source_change_id),
            )
            with pytest.raises(UniqueViolation), connection.transaction():
                connection.execute(
                    """
                        INSERT INTO app.change_log (
                            id, home_id, short_ref, confirmation_id, actor_member_id,
                            change_type, reverses_change_id
                        ) VALUES (%s, %s, 'ch-3', %s, %s, 'undo', %s)
                        """,
                    (uuid4(), home_id, other_confirmation_id, member_id, source_change_id),
                )
            with pytest.raises(ForeignKeyViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.change_log (
                        id, home_id, short_ref, confirmation_id, actor_member_id,
                        change_type, reverses_change_id
                    ) VALUES (%s, %s, 'ch-missing', %s, %s, 'undo', %s)
                    """,
                    (uuid4(), home_id, other_confirmation_id, member_id, uuid4()),
                )

            connection.execute(
                """
                INSERT INTO app.worker_jobs (kind, run_at, request_id)
                VALUES ('member_invitation', %s, %s), ('data_export', %s, %s),
                       ('ring_account_unlink', %s, %s), ('change_expired', %s, %s)
                """,
                (
                    now,
                    "01HZZZZZZZZZZZZZZZZZZZZZZZ",
                    now,
                    "01HZZZZZZZZZZZZZZZZZZZZZZY",
                    now,
                    "01HZZZZZZZZZZZZZZZZZZZZZZX",
                    now,
                    "01HZZZZZZZZZZZZZZZZZZZZZZV",
                ),
            )
            with pytest.raises(CheckViolation), connection.transaction():
                connection.execute(
                    """
                    INSERT INTO app.worker_jobs (kind, run_at, request_id)
                    VALUES ('not-a-job', %s, %s)
                    """,
                    (now, "01HZZZZZZZZZZZZZZZZZZZZZZW"),
                )
        finally:
            connection.rollback()

    command.downgrade(config, _BASE_REVISION)
    assert _current_revision(database_url) == _BASE_REVISION
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema = 'app' AND table_name = 'homes' AND column_name = 'checkin_days'
            """
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT to_regclass('app.member_invitations'), to_regclass('app.data_exports')"
        ).fetchone() == (None, None)
        assert connection.execute(
            """
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema = 'app' AND table_name = 'homes' AND column_name = 'checkin_enabled'
            """
        ).fetchone() == (0,)

    command.upgrade(config, "head")
    assert _current_revision(database_url) == _HEAD_REVISION
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """SELECT pg_get_userbyid(relowner) FROM pg_class
               WHERE oid = 'app.home_consents'::regclass"""
        ).fetchone() == ("suresight_migrator",)
        assert connection.execute(
            """SELECT has_table_privilege('suresight_rw', 'app.home_consents', 'DELETE'),
                      has_table_privilege('suresight_ro', 'app.home_consents', 'SELECT')"""
        ).fetchone() == (True, True)
        assert connection.execute(
            """SELECT count(*) FROM information_schema.columns
               WHERE table_schema = 'app' AND table_name = 'homes'
                 AND column_name = 'checkin_enabled'"""
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT to_regclass('app.worker_job_requeue_audit')"
        ).fetchone() == ("app.worker_job_requeue_audit",)
        assert connection.execute(
            """SELECT pg_get_userbyid(relowner) FROM pg_class
               WHERE oid = 'app.live_camera_sessions'::regclass"""
        ).fetchone() == ("suresight_migrator",)
        assert connection.execute(
            """SELECT has_table_privilege('suresight_rw', 'app.live_camera_sessions', 'UPDATE'),
                      has_table_privilege('suresight_ro', 'app.live_camera_sessions', 'SELECT')"""
        ).fetchone() == (True, False)
        assert connection.execute(
            """SELECT count(*) FROM information_schema.columns
               WHERE table_schema = 'app' AND table_name = 'live_camera_sessions'
                 AND column_name IN ('close_attempts', 'close_retry_at')"""
        ).fetchone() == (2,)

    command.downgrade(config, "019_camera_check_delivery")
    assert _current_revision(database_url) == "019_camera_check_delivery"
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """SELECT has_table_privilege('suresight_rw', 'app.home_consents', 'SELECT'),
                      has_table_privilege('suresight_rw', 'app.home_consents', 'INSERT'),
                      has_table_privilege('suresight_rw', 'app.home_consents', 'UPDATE'),
                      has_table_privilege('suresight_rw', 'app.home_consents', 'DELETE'),
                      has_table_privilege('suresight_ro', 'app.home_consents', 'SELECT')"""
        ).fetchone() == (True, True, True, True, False)

    command.upgrade(config, "head")
