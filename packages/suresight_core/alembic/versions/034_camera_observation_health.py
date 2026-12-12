"""Deduplicate camera quality observations across every inspection path."""

from pathlib import Path

from alembic import op

revision = "034_camera_observation_health"
down_revision = "033_package_crop_references"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create a compact idempotency ledger for camera health evidence."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove only the observation ledger introduced by this revision."""
    op.execute(
        Path(__file__)
        .with_name("034_camera_observation_health_downgrade.sql")
        .read_text(encoding="utf-8")
    )
