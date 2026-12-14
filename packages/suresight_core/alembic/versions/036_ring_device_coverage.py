"""Persist Ring's merged per-camera subscription coverage."""

from pathlib import Path

from alembic import op

revision = "036_ring_device_coverage"
down_revision = "035_camera_event_checks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add a fresh, per-device cache for authoritative Ring coverage."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove per-device Ring coverage cache state."""
    op.execute(
        Path(__file__)
        .with_name("036_ring_device_coverage_downgrade.sql")
        .read_text(encoding="utf-8")
    )
