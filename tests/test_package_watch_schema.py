"""OpenSpec: camera-state-routine-triggers package-watch persistence schema."""

from __future__ import annotations

from pathlib import Path


def test_package_watch_schema_has_a_validated_24_hour_enablement_anchor() -> None:
    migration_dir = Path(__file__).parents[1] / "packages/suresight_core/alembic/versions"
    upgrade = (migration_dir / "027_package_watch_and_solar.sql").read_text(encoding="utf-8")
    downgrade = (migration_dir / "027_package_watch_and_solar_downgrade.sql").read_text(
        encoding="utf-8"
    )
    worker = (Path(__file__).parents[1] / "services/worker/package_watch_jobs.py").read_text(
        encoding="utf-8"
    )

    assert "package_watch_enabled_at TIMESTAMPTZ," in upgrade
    assert "CURRENT_TIMESTAMP" not in upgrade
    assert "ck_devices_package_watch_enabled_at" in upgrade
    assert "package_watch_enabled IS FALSE OR package_watch_enabled_at IS NOT NULL" in upgrade
    assert "package_last_confirmed_at" in upgrade
    assert "package_last_look_at TIMESTAMPTZ" in upgrade
    assert "DROP COLUMN package_watch_enabled_at" in downgrade
    assert "DROP COLUMN package_last_look_at" in downgrade
    assert "DROP CONSTRAINT ck_devices_package_watch_enabled_at" in downgrade
    assert "device.package_watch_enabled_at, device.package_last_look_at" in worker
    assert "row[6] is True and not isinstance(row[15], datetime)" in worker
    assert '_optional_datetime(row[15], "package_watch_enabled_at")' in worker
    assert "last_confirmed_at or camera.watch_enabled_at" in worker
    assert "_UNCONFIRMED_LIMIT = timedelta(hours=24)" in worker
