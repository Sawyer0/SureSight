"""OpenSpec: package-waiting / Apply package-look resource and quality gates."""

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
    package_refs = (migration_dir / "033_package_crop_references.sql").read_text(encoding="utf-8")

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
    assert "package_baseline_signature BYTEA" in package_refs
    assert "package_present_signature BYTEA" in package_refs
    assert "octet_length(package_present_signature) = 4096" in package_refs
    assert "package_delivery" in worker
    assert "reconcile_package_watch_jobs" not in worker


def test_package_followup_state_caps_each_incident_at_three_pairs() -> None:
    """OpenSpec package-waiting: persist incident identity and a bounded pair count."""
    migration_dir = Path(__file__).parents[1] / "packages/suresight_core/alembic/versions"
    upgrade = (migration_dir / "039_package_followup_caps.sql").read_text(encoding="utf-8")
    downgrade = (migration_dir / "039_package_followup_caps_downgrade.sql").read_text(
        encoding="utf-8"
    )

    assert "package_incident_id UUID" in upgrade
    assert "package_followup_pair_count SMALLINT NOT NULL DEFAULT 0" in upgrade
    assert "package_followup_pair_count BETWEEN 0 AND 3" in upgrade
    assert "WHERE package_present IS TRUE" in upgrade
    assert "DROP COLUMN package_followup_pair_count" in downgrade
    assert "DROP COLUMN package_incident_id" in downgrade
