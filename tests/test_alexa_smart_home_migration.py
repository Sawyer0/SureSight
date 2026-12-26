"""OpenSpec requirement: alexa-smart-home-virtual-sensors.

See openspec/changes/alexa-virtual-sensors/specs/alexa-smart-home-virtual-sensors/spec.md.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from psycopg import connect
from psycopg.errors import InsufficientPrivilege
from sqlalchemy.engine import make_url

from database_settings import DatabaseSettings

_BASE_REVISION = "025_slo_evaluations"
_TARGET_REVISION = "026_alexa_smart_home_sensors"
_PACKAGE_REVISION = "027_package_watch_and_solar"
_POST_PACKAGE_REVISIONS = {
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
_HEAD_REVISION = "048_ring_activation_lease"


def _alembic_config() -> Config:
    """Build Alembic configuration from the repository root."""
    project_root = Path(__file__).parents[1]
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "packages/suresight_core/alembic"))
    return config


def _current_revision(database_url: str) -> str:
    """Read the applied application migration revision."""
    with connect(database_url, autocommit=True) as connection:
        row = connection.execute("SELECT version_num FROM app.alembic_version").fetchone()
    if row is None or not isinstance(row[0], str):
        raise RuntimeError("Postgres did not return the current Alembic revision")
    return row[0]


def test_smart_home_migration_upgrade_downgrade_and_token_role_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upgrade creates sensor storage, downgrade removes it, and ro cannot read tokens."""
    database_url = DatabaseSettings.load().database_url
    migration_url = make_url(database_url).update_query_dict(
        {"options": "-c role=suresight_migrator"}
    )
    monkeypatch.setenv("DATABASE_URL_DIRECT", migration_url.render_as_string(hide_password=False))
    config = _alembic_config()
    revision = _current_revision(database_url)
    if revision not in {
        _BASE_REVISION,
        _TARGET_REVISION,
        _PACKAGE_REVISION,
        *_POST_PACKAGE_REVISIONS,
    }:
        raise AssertionError(f"Expected one of the supported revisions, got {revision}")
    if revision != _BASE_REVISION:
        command.downgrade(config, _BASE_REVISION)
        assert _current_revision(database_url) == _BASE_REVISION

    command.upgrade(config, _TARGET_REVISION)
    assert _current_revision(database_url) == _TARGET_REVISION
    with connect(database_url, autocommit=True) as connection:
        defaults = connection.execute(
            """SELECT column_name, column_default FROM information_schema.columns
               WHERE table_schema = 'app' AND table_name = 'homes'
                 AND column_name IN ('virtual_sensor_checkin_enabled', 'anything_counts_enabled')
               ORDER BY column_name"""
        ).fetchall()
        assert defaults == [
            ("anything_counts_enabled", "true"),
            ("virtual_sensor_checkin_enabled", "false"),
        ]
        purpose_constraint = connection.execute(
            """SELECT pg_get_constraintdef(oid) FROM pg_constraint
               WHERE conrelid = 'app.home_consents'::regclass
                 AND conname = 'ck_home_consents_purpose'"""
        ).fetchone()
        assert purpose_constraint == (
            "CHECK ((purpose = ANY (ARRAY['check_ins'::text, 'look_in'::text, "
            "'virtual_sensors'::text])))",
        )
        connection.execute("SET ROLE suresight_ro")
        with pytest.raises(InsufficientPrivilege), connection.transaction():
            connection.execute("SELECT home_id FROM app.alexa_smart_home_links")

    command.upgrade(config, "head")
    assert _current_revision(database_url) == _HEAD_REVISION
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """SELECT to_regclass('app.check_ins'), to_regclass('app.emergencies'),
                      to_regclass('app.sms_inbound_events'),
                      to_regclass('app.phone_verification_challenges')"""
        ).fetchone() == (None, None, None, None)
        assert connection.execute(
            """SELECT count(*) FROM information_schema.columns
               WHERE table_schema = 'app' AND table_name = 'homes'
                 AND column_name IN ('checkins_enabled', 'checkin_days',
                                     'virtual_sensor_checkin_enabled')"""
        ).fetchone() == (0,)
        assert connection.execute(
            """SELECT to_regclass('app.device_battery_samples'),
                      to_regclass('app.device_solar_daily_nets')"""
        ).fetchone() == (
            "app.device_battery_samples",
            "app.device_solar_daily_nets",
        )
        assert connection.execute(
            """SELECT column_name FROM information_schema.columns
               WHERE table_schema = 'app' AND table_name = 'devices'
                 AND column_name IN ('package_watch_enabled_at', 'package_last_confirmed_at')
               ORDER BY column_name"""
        ).fetchall() == [
            ("package_last_confirmed_at",),
            ("package_watch_enabled_at",),
        ]

    command.downgrade(config, _TARGET_REVISION)
    assert _current_revision(database_url) == _TARGET_REVISION
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """SELECT to_regclass('app.device_battery_samples'),
                      to_regclass('app.device_solar_daily_nets')"""
        ).fetchone() == (None, None)
        assert (
            connection.execute(
                """SELECT column_name FROM information_schema.columns
               WHERE table_schema = 'app' AND table_name = 'devices'
                 AND column_name = 'package_watch_enabled_at'"""
            ).fetchone()
            is None
        )

    command.upgrade(config, "head")
    assert _current_revision(database_url) == _HEAD_REVISION
    with connect(database_url, autocommit=True) as connection:
        assert connection.execute(
            """SELECT to_regclass('app.alexa_smart_home_links'),
                      to_regclass('app.alexa_virtual_sensors')"""
        ).fetchone() == ("app.alexa_smart_home_links", "app.alexa_virtual_sensors")
