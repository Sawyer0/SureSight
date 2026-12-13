"""Persist the replaceable Ring camera classification."""

from pathlib import Path

from alembic import op

revision = "040_ring_camera_classification"
down_revision = "039_package_followup_caps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Store the current capability-based camera classification."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the Ring camera classification column."""
    op.execute(
        Path(__file__)
        .with_name("040_ring_camera_classification_downgrade.sql")
        .read_text(encoding="utf-8")
    )
