"""Remember only snapshots that were delivered to the account holder."""

from pathlib import Path

from alembic import op

revision = "037_delivered_camera_snapshots"
down_revision = "036_ring_device_coverage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the latest user-delivered snapshot reference to each camera."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove delivered snapshot metadata."""
    op.execute(
        Path(__file__)
        .with_name("037_delivered_camera_snapshots_downgrade.sql")
        .read_text(encoding="utf-8")
    )
