"""OpenSpec task 3.1: opt-in event checks are additive and disabled by default."""

from pathlib import Path

_MIGRATION_DIR = Path(__file__).parents[1] / "packages/suresight_core/alembic/versions"


def test_event_check_migration_adds_disabled_features_and_scoped_recipients() -> None:
    upgrade = (_MIGRATION_DIR / "035_camera_event_checks.sql").read_text(encoding="utf-8")
    downgrade = (_MIGRATION_DIR / "035_camera_event_checks_downgrade.sql").read_text(
        encoding="utf-8"
    )

    assert "human_event_check_enabled BOOLEAN NOT NULL DEFAULT FALSE" in upgrade
    assert "vehicle_event_check_enabled BOOLEAN NOT NULL DEFAULT FALSE" in upgrade
    assert "app.validate_home_notification_members" in upgrade
    assert "'camera_event_check'" in upgrade
    assert "must be retained before downgrading" in downgrade
